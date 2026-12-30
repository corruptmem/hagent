"""The tokens and the cost of a session, and its cost limit.

The meter stands around the model, so it sees each call: the ones of a turn, of an
invocation and of the quick check of a room. The price comes from hagent (``price`` in a
row of ``allowed_models``, ``GET /self``). An older app gives none, and then the price
list of Pydantic AI counts.

The numbers are the ones that the provider reports. The budget of hagent stays the
exact one.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from agent_cli.settings import CacheLifetime
from agent_cli.store import Session

MILLION = 1_000_000
# What an entry of the prompt cache for one hour costs, as a multiple of the input.
HOUR_WRITE = 2.0
# Characters of one token, for a call that ended before its numbers came.
CHARACTERS = 4


class CostLimitError(Exception):
    """The session must not start a model call."""


@dataclass(frozen=True, slots=True)
class Price:
    """USD for one million tokens."""

    input: float
    cache_read: float
    cache_write: float
    output: float

    def cost(self, usage: RequestUsage) -> float:
        fresh = usage.input_tokens - usage.cache_read_tokens - usage.cache_write_tokens
        return (
            max(fresh, 0) * self.input
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
            + usage.output_tokens * self.output
        ) / MILLION


def price_of(
    facts: Mapping[str, Any], key: str, cache: CacheLifetime = "off"
) -> Price | None:
    """The price of the model ``key`` in ``GET /self``."""
    rows = facts.get("allowed_models")
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, Mapping) and row.get("key") == key:
            found = row.get("price")
            if not isinstance(found, Mapping):
                return None
            try:
                price = Price(
                    **{
                        k: float(found[k])
                        for k in ("input", "cache_read", "cache_write", "output")
                    }
                )
            except (KeyError, TypeError, ValueError):
                return None
            if cache == "1h" and "anthropic/" in key:
                write = max(price.cache_write, HOUR_WRITE * price.input)
                return replace(price, cache_write=write)
            return price
    return None


@dataclass(slots=True)
class Used:
    """The tokens and the cost of one turn. ``cost_usd`` is ``None`` when a call has no
    known price."""

    input: int = 0
    cached: int = 0
    output: int = 0
    cost_usd: float | None = 0.0

    def add(self, usage: RequestUsage, cost: float | None) -> None:
        self.input += usage.input_tokens
        self.cached += usage.cache_read_tokens
        self.output += usage.output_tokens
        known = self.cost_usd is not None and cost is not None
        self.cost_usd = (self.cost_usd or 0) + (cost or 0) if known else None

    def data(self) -> dict[str, Any]:
        tokens = {"input": self.input, "cached": self.cached, "output": self.output}
        cost = None if self.cost_usd is None else round(self.cost_usd, 9)
        return {"tokens": tokens, "cost_usd": cost}


class Spending:
    """The sums of a session, in its ``session.json``."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def cost_usd(self) -> float:
        return _number(self._session.facts.get("cost_usd"))

    @property
    def limit(self) -> float | None:
        found = self._session.facts.get("max_cost_usd")
        return None if found is None else _number(found)

    def check(self, key: str, *, priced: bool) -> None:
        """Raise ``CostLimitError`` when no new call may start."""
        limit = self.limit
        if limit is None:
            return
        if not priced:
            msg = (
                f"no price is known for {key}, so the cost limit cannot hold. Choose"
                " another model, or start with no --max-cost"
            )
            raise CostLimitError(msg)
        if self.cost_usd >= limit:
            msg = f"the cost limit of this session ({limit:g} USD) is reached"
            raise CostLimitError(msg)

    def add(self, usage: RequestUsage, cost: float | None) -> None:
        facts = self._session.facts
        for name, tokens in (
            ("input_tokens", usage.input_tokens),
            ("output_tokens", usage.output_tokens),
        ):
            facts[name] = int(_number(facts.get(name))) + tokens
        facts["cost_usd"] = self.cost_usd + (cost or 0)

    async def save(self) -> None:
        # Before the next call: a restart must not forget what the session cost.
        await asyncio.to_thread(self._session.save)


def _number(value: Any) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


class MeteredModel(WrapperModel):
    """Counts each call of ``wrapped``, and starts none past the limit."""

    def __init__(
        self,
        wrapped: Model,
        key: str,
        price: Price | None,
        spending: Spending,
        used: Used | None = None,
    ) -> None:
        super().__init__(wrapped)
        self._key = key
        self._price = price
        self._spending = spending
        self._used = used

    def _cost(self, response: ModelResponse) -> float | None:
        if self._price is not None:
            return self._price.cost(response.usage)
        provider, _, model = self._key.partition("/")
        named = replace(response, model_name=model, provider_name=provider)
        try:
            return float(named.cost().total_price)
        except (LookupError, AssertionError, ValueError):
            return None

    def _check(self) -> None:
        empty = ModelResponse(parts=[], usage=RequestUsage(input_tokens=1))
        self._spending.check(self._key, priced=self._cost(empty) is not None)

    async def _count(
        self, messages: list[ModelMessage], response: ModelResponse
    ) -> None:
        usage = response.usage
        if not usage.input_tokens and not usage.output_tokens:
            # The call ended early. The provider still counts what it did.
            usage = RequestUsage(
                input_tokens=_size(messages) // CHARACTERS,
                output_tokens=_size([response]) // CHARACTERS,
            )
            response = replace(response, usage=usage)
        cost = self._cost(response)
        self._spending.add(usage, cost)
        if self._used is not None:
            self._used.add(usage, cost)
        await self._spending.save()

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        self._check()
        response = await super().request(
            messages, model_settings, model_request_parameters
        )
        await self._count(messages, response)
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        self._check()
        async with super().request_stream(
            messages, model_settings, model_request_parameters, run_context
        ) as stream:
            try:
                yield stream
            finally:
                await self._count(messages, stream.get())


def _size(messages: list[ModelMessage] | list[ModelResponse]) -> int:
    return sum(len(str(getattr(p, "content", ""))) for m in messages for p in m.parts)
