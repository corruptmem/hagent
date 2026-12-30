"""The tokens and the cost of a session, and its cost limit.

The meter stands around the model, so it sees each call: the ones of a turn, of an
invocation and of the quick check of a room. The price comes from hagent (``price`` in a
row of ``allowed_models``, ``GET /self``). An older app gives none, and then the price
list of Pydantic AI counts.

The tokens are the ones that the provider reports. So is the cost, when the provider
gives one (OpenRouter). The budget of hagent stays the exact one.

With a cost limit, a call that has no sure cost counts with the most that it can cost.
So the sum can be too high, but not too low.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from http import HTTPStatus
from typing import Any
from uuid import uuid4

import httpx2
from pydantic_ai import ModelHTTPError, RunContext, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from agent_cli.settings import CacheLifetime
from agent_cli.store import Session, StoreError

MILLION = 1_000_000
# What an entry of the prompt cache for one hour costs, as a multiple of the input.
HOUR_WRITE = 2.0
# Characters of one token, for a call that ended before its numbers came.
CHARACTERS = 4
# For the most that a call can cost: the fewest bytes of one token of a text, and the
# output limit that hagent gives to a call with none.
LEAST_BYTES = 2
MOST_OUTPUT = 32_000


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
    """The calls, the tokens and the cost of one turn. ``cost_usd`` is ``None`` when a
    call has no known price."""

    requests: int = 0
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
    """The sums of a session, in its ``session.json``.

    With a cost limit, the file also has the calls that run (``pending``) with the most
    that each one can cost. Such a note comes before the call. When a process dies in a
    call, nobody knows its cost, and only a higher limit lets the session go on."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._unknown = len(_pending(session))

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
        if self._unknown:
            calls = "1 model call" if self._unknown == 1 else f"{self._unknown} calls"
            msg = (
                f"the cost of {calls} is not known, because the agent stopped in it."
                f" Start again with a --max-cost above {limit:g} USD"
            )
            raise CostLimitError(msg)
        if self.cost_usd >= limit:
            msg = f"the cost limit of this session ({limit:g} USD) is reached"
            raise CostLimitError(msg)

    async def start(self, bound: float) -> str:
        """Note a call that can cost ``bound``. Raise ``CostLimitError`` when the note
        is not on the disk: a crash would then hide the cost."""
        ident = uuid4().hex[:12]
        facts = self._session.facts
        facts["pending"] = {**_pending(self._session), ident: bound}
        if not await asyncio.to_thread(self._session.save):
            self._forget(ident)
            msg = "the agent cannot write the cost of a call, so the limit cannot hold"
            raise CostLimitError(msg)
        return ident

    async def end(self, ident: str | None) -> None:
        # Before the next call: a restart must not forget what the session cost.
        if ident is not None:
            self._forget(ident)
        await asyncio.to_thread(self._session.save)

    def _forget(self, ident: str) -> None:
        running = _pending(self._session)
        self._session.facts["pending"] = {
            k: v for k, v in running.items() if k != ident
        }

    def add(self, usage: RequestUsage, cost: float | None) -> None:
        facts = self._session.facts
        for name, tokens in (
            ("input_tokens", usage.input_tokens),
            ("output_tokens", usage.output_tokens),
        ):
            facts[name] = int(_number(facts.get(name))) + tokens
        facts["cost_usd"] = self.cost_usd + (cost or 0)


def set_limit(session: Session, limit: float) -> None:
    """Save the cost limit of a session. A higher one accepts the calls with an unknown
    cost: they count with the most that they can cost."""
    facts, unknown = session.facts, _pending(session)
    old = facts.get("max_cost_usd")
    if unknown and (old is None or limit > _number(old)):
        facts["cost_usd"] = _number(facts.get("cost_usd")) + sum(unknown.values())
        facts["pending"] = {}
    facts["max_cost_usd"] = limit
    if not session.save():
        msg = "cannot save the cost limit"
        raise StoreError(msg)


def _pending(session: Session) -> dict[str, float]:
    found = session.facts.get("pending")
    return {k: _number(v) for k, v in found.items()} if isinstance(found, dict) else {}


def _number(value: Any) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


@dataclass(slots=True)
class _Call:
    """A model call that runs. ``whole``: it came to its end."""

    response: ModelResponse | None = None
    whole: bool = False


class MeteredModel(WrapperModel):
    """Counts each call of ``wrapped``, and starts none past a limit. ``used`` is the
    one of the turn, so all calls of a turn share ``max_requests``."""

    def __init__(  # noqa: PLR0913 - the parts of the meter
        self,
        wrapped: Model,
        key: str,
        price: Price | None,
        spending: Spending,
        used: Used,
        *,
        max_requests: int,
    ) -> None:
        super().__init__(wrapped)
        self._key = key
        self._price = price
        self._spending = spending
        self._used = used
        self._max_requests = max_requests

    def _cost(self, usage: RequestUsage) -> float | None:
        if self._price is not None:
            return self._price.cost(usage)
        provider, _, model = self._key.partition("/")
        named = ModelResponse(
            parts=[], usage=usage, model_name=model, provider_name=provider
        )
        try:
            return float(named.cost().total_price)
        except (LookupError, AssertionError, ValueError):
            return None

    def _most(
        self,
        messages: list[ModelMessage],
        settings: ModelSettings | None,
        parameters: ModelRequestParameters,
    ) -> float:
        """The most that a call can cost."""
        tokens = _request_size(messages, parameters) // LEAST_BYTES
        own = self.wrapped.settings or {}
        output = (settings or {}).get("max_tokens") or own.get("max_tokens")
        usage = RequestUsage(input_tokens=tokens, output_tokens=output or MOST_OUTPUT)
        # The input can also be a write of the prompt cache, and that costs more.
        written = replace(usage, cache_write_tokens=tokens)
        return max(self._cost(usage) or 0, self._cost(written) or 0)

    @asynccontextmanager
    async def _counted(
        self,
        messages: list[ModelMessage],
        settings: ModelSettings | None,
        parameters: ModelRequestParameters,
    ) -> AsyncGenerator[_Call]:
        """Stand around one call."""
        priced = self._cost(RequestUsage(input_tokens=1)) is not None
        self._spending.check(self._key, priced=priced)
        if self._used.requests >= self._max_requests:
            msg = (
                "The next request would exceed the request_limit of"
                f" {self._max_requests}"
            )
            raise UsageLimitExceeded(msg)
        self._used.requests += 1
        most, ident = None, None
        if self._spending.limit is not None:
            most = self._most(messages, settings, parameters)
            ident = await self._spending.start(most)
        call, free = _Call(), False
        try:
            yield call
        except Exception as err:
            begun = call.response is not None and bool(call.response.parts)
            free = not begun and _refused(err)
            raise
        finally:
            if not free:
                self._count(messages, call, most)
            await self._spending.end(ident)

    def _count(
        self, messages: list[ModelMessage], call: _Call, most: float | None
    ) -> None:
        """Add the call to the sums. ``most`` counts when a limit applies and the call
        has no sure cost."""
        response, usage = call.response, RequestUsage()
        cost: float | None = None
        if response is not None:
            usage = response.usage
            known = bool(usage.input_tokens or usage.output_tokens)
            if not known:
                # The call ended early. The provider still counts what it did.
                usage = RequestUsage(
                    input_tokens=_size(messages) // CHARACTERS,
                    output_tokens=_size([response]) // CHARACTERS,
                )
            cost = _charge(response)
            if cost is None and (most is None or (call.whole and known)):
                cost = self._cost(usage)
        elif most is None:
            return
        if cost is None:
            cost = most
        self._spending.add(usage, cost)
        self._used.add(usage, cost)

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        async with self._counted(
            messages, model_settings, model_request_parameters
        ) as call:
            response = await super().request(
                messages, model_settings, model_request_parameters
            )
            call.response, call.whole = response, True
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        async with self._counted(
            messages, model_settings, model_request_parameters
        ) as call:
            async with super().request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                try:
                    yield stream
                finally:
                    call.response = stream.get()
            call.whole = True


def _refused(err: Exception) -> bool:
    """True when no model did any work for the call."""
    if isinstance(err, ModelHTTPError):
        client_error = HTTPStatus.BAD_REQUEST <= err.status_code < 500  # noqa: PLR2004
        return client_error and err.status_code != HTTPStatus.REQUEST_TIMEOUT
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, httpx2.ConnectError | httpx2.ConnectTimeout):
            return True
        cause = cause.__cause__
    return False


def _charge(response: ModelResponse) -> float | None:
    """What the provider says that the call cost. Only OpenRouter does."""
    return known_charge((response.provider_details or {}).get("cost"))


def known_charge(cost: object) -> float | None:
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        return None
    return float(cost) if math.isfinite(cost) and cost >= 0 else None


def _request_size(
    messages: list[ModelMessage], parameters: ModelRequestParameters
) -> int:
    """The bytes of a call: the messages, the instructions and the tools."""
    tools = (
        f"{t.name}{t.description}{json.dumps(t.parameters_json_schema)}"
        for t in (*parameters.function_tools, *parameters.output_tools)
    )
    return len(ModelMessagesTypeAdapter.dump_json(messages)) + sum(
        len(tool.encode(errors="replace")) for tool in tools
    )


def _size(messages: list[ModelMessage] | list[ModelResponse]) -> int:
    return sum(len(str(getattr(p, "content", ""))) for m in messages for p in m.parts)
