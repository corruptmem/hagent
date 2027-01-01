"""The tokens and the cost of a session, and its cost limit.

The meter stands around the model, so it sees each call: the ones of a turn, of an
invocation and of the quick check of a room. The price comes from hagent (``price`` in a
row of ``allowed_models``, ``GET /self``). An older app does not know this field, and
then the price list of Pydantic AI counts. An app that gives ``null`` knows no price.
Some models cost more above a size of the input. Then ``price`` is the highest price,
and ``price_tiers`` has the price for each size. The sum uses the one of the size of the
call.

The tokens are the ones that the provider reports. So is the cost, when the provider
gives one (OpenRouter). The budget of hagent stays the exact one.

With a cost limit, a call that has no sure cost counts with the most that it can cost,
also while it runs. So the sum can be too high, but not too low. Without a limit, the
sum has the best guess, and the session notes the difference for a later limit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import AsyncGenerator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from http import HTTPStatus
from typing import Any, Literal, cast
from uuid import uuid4

import httpx2
from pydantic_ai import ModelHTTPError, RunContext, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.anthropic import AnthropicModelSettings
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings, merge_model_settings
from pydantic_ai.usage import RequestUsage

from agent_cli.meter import Meter, Used
from agent_cli.models import MIN_THINKING_TOKENS, above_budget
from agent_cli.settings import CacheLifetime
from agent_cli.store import Session, StoreError
from agent_cli.waits import last_write

log = logging.getLogger(__name__)

MILLION = 1_000_000
# What an entry of the prompt cache for one hour costs, as a multiple of the input.
HOUR_WRITE = 2.0
# Characters of one token, for a call that ended before its numbers came.
CHARACTERS = 4
# For the most that a call can cost: the fewest bytes of one token of a text, and the
# output limit that hagent gives to a call with none.
LEAST_BYTES = 2
MOST_OUTPUT = 32_000
# The output limit of a call that costs more than the budget of a whole day with a
# higher one. It has room for an edit of the context and for a short answer.
LEAST_OUTPUT = 2048


# The app says that it knows no price.
UNKNOWN: Literal["unknown"] = "unknown"


class CostLimitError(Exception):
    """The session must not start a model call."""


@dataclass(frozen=True, slots=True)
class Price:
    """USD for one million tokens. With ``tiers``, the own rates are the highest ones.
    Each tier has the size of the input where it starts, the lowest first."""

    input: float
    cache_read: float
    cache_write: float
    output: float
    tiers: tuple[tuple[int, Price], ...] = field(default=(), kw_only=True)

    def cost(self, usage: RequestUsage) -> float:
        """The cost by the size of the call."""
        rates = self
        for start, tier in self.tiers:
            if usage.input_tokens >= start:
                rates = tier
        return rates.most(usage)

    def most(self, usage: RequestUsage) -> float:
        """The cost with the highest rates."""
        fresh = usage.input_tokens - usage.cache_read_tokens - usage.cache_write_tokens
        return (
            max(fresh, 0) * self.input
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
            + usage.output_tokens * self.output
        ) / MILLION


def _rates(found: Mapping[str, Any], *, hour: bool) -> Price:
    price = Price(
        *(float(found[k]) for k in ("input", "cache_read", "cache_write", "output"))
    )
    if hour:
        write = max(price.cache_write, HOUR_WRITE * price.input)
        return replace(price, cache_write=write)
    return price


def price_of(
    facts: Mapping[str, Any], key: str, cache: CacheLifetime = "off"
) -> Price | Literal["unknown"] | None:
    """The price of the model ``key`` in ``GET /self``. ``None``: an older app, which
    does not know the field."""
    listed = facts.get("allowed_models")
    rows = [r for r in listed if isinstance(r, Mapping)] if listed else []
    for row in rows:
        if row.get("key") == key and "price" in row:
            found = row["price"]
            if not isinstance(found, Mapping):
                return UNKNOWN
            hour = cache == "1h" and "anthropic/" in key
            try:
                price = _rates(found, hour=hour)
            except (KeyError, TypeError, ValueError):
                return UNKNOWN
            try:
                tiers = tuple(
                    (int(tier["min_input_tokens"]), _rates(tier, hour=hour))
                    for tier in row.get("price_tiers") or ()
                )
            except (KeyError, TypeError, ValueError):
                return price  # The highest one: the sum is never too low.
            return replace(price, tiers=tiers)
    return UNKNOWN if any("price" in row for row in rows) else None


class Spending:
    """The sums of a session, in its ``session.json``.

    The file also has the calls that run (``pending``) with the most that each one can
    cost. Such a note comes before the call. When a process dies in a call, nobody knows
    its cost, and with a limit, only a higher one lets the session go on. Without a
    limit, ``unsure_usd`` has the cost that such calls can have above the sum."""

    def __init__(self, session: Session) -> None:
        self._session = session
        # The calls of this process that run, with the most that each one can cost.
        self._running: dict[str, float] = {}
        self._ended = asyncio.Event()
        if self.limit is None:
            _accept(session, "unsure_usd")
        self._unknown = len(_pending(session))

    @property
    def cost_usd(self) -> float:
        return _number(self._session.facts.get("cost_usd"))

    @property
    def limit(self) -> float | None:
        found = self._session.facts.get("max_cost_usd")
        return None if found is None else _number(found)

    def _check(self, key: str, *, priced: bool) -> None:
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

    @asynccontextmanager
    async def call(
        self, key: str, bound: float, *, priced: bool
    ) -> AsyncGenerator[None]:
        """Stand around a call that can cost ``bound``. The check of the limit and the
        note of the call are one step, and each way out removes the note. Another call
        that runs counts with its bound. When the limit is only a question of its cost,
        wait for its end. Raise ``CostLimitError`` when the call must not run, or when
        the note is not on the disk: a crash would then hide the cost."""
        while True:
            self._check(key, priced=priced)
            limit = self.limit
            if limit is None or self.cost_usd + sum(self._running.values()) < limit:
                break
            self._ended.clear()
            await self._ended.wait()
        ident = uuid4().hex[:12]
        self._running[ident] = bound
        self._note({**_pending(self._session), ident: bound})
        try:
            if not await asyncio.to_thread(self._session.save) and limit is not None:
                msg = (
                    "the agent cannot write the cost of a call,"
                    " so the limit cannot hold"
                )
                raise CostLimitError(msg)
            yield
        finally:
            del self._running[ident]
            running = _pending(self._session)
            self._note({k: v for k, v in running.items() if k != ident})
            self._ended.set()
            # Before the next call: a restart must not forget what the session cost, and
            # it must not find a call that never started.
            await last_write(self._session.save)

    def _note(self, running: dict[str, float]) -> None:
        self._session.facts["pending"] = running

    def add(self, usage: RequestUsage, cost: float | None) -> None:
        facts = self._session.facts
        for name, tokens in (
            ("input_tokens", usage.input_tokens),
            ("output_tokens", usage.output_tokens),
        ):
            facts[name] = int(_number(facts.get(name))) + tokens
        facts["cost_usd"] = self.cost_usd + (cost or 0)

    def unsure(self, usd: float) -> None:
        """A call can have cost so much more than its sum has."""
        facts = self._session.facts
        facts["unsure_usd"] = _number(facts.get("unsure_usd")) + max(usd, 0)


def _accept(session: Session, name: str) -> None:
    """Add the calls that a dead process left to the sum ``name``."""
    facts = session.facts
    if unknown := _pending(session):
        facts[name] = _number(facts.get(name)) + sum(unknown.values())
        facts["pending"] = {}


def set_limit(session: Session, limit: float) -> None:
    """Save the cost limit of a session. A higher one accepts the calls with an unknown
    cost: they count with the most that they can cost. So does the first one."""
    facts = session.facts
    old = facts.get("max_cost_usd")
    if old is None or limit > _number(old):
        _accept(session, "cost_usd")
    if unsure := _number(facts.pop("unsure_usd", None)):
        facts["cost_usd"] = _number(facts.get("cost_usd")) + unsure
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
    one of the turn, so all calls of a turn share ``max_requests``. With ``meter``, each
    call ends with it."""

    def __init__(  # noqa: PLR0913 - the parts of the meter
        self,
        wrapped: Model,
        key: str,
        price: Price | Literal["unknown"] | None,
        spending: Spending,
        used: Used,
        *,
        max_requests: int,
        hour: bool = False,
        meter: Meter | None = None,
    ) -> None:
        super().__init__(wrapped)
        self._key = key
        self._price = price
        self._spending = spending
        self._used = used
        self._max_requests = max_requests
        self._hour = hour
        self._meter = meter

    def _cost(self, usage: RequestUsage) -> float | None:
        if self._price == UNKNOWN:
            return None
        if self._price is not None:
            return self._price.cost(usage)
        written = usage.cache_write_tokens
        if self._hour and written and "anthropic/" in self._key:
            # The list has the price of the short entries of the prompt cache.
            plain = self._listed(replace(usage, cache_write_tokens=0))
            extra = self._listed(RequestUsage(input_tokens=written))
            if plain is None or extra is None:
                return None
            return plain + (HOUR_WRITE - 1) * extra
        return self._listed(usage)

    def _listed(self, usage: RequestUsage) -> float | None:
        """The cost in the price list of Pydantic AI."""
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
        """The most that a call can cost. Its size is not known yet, so the highest
        price counts."""
        tokens = _request_size(messages, parameters) // LEAST_BYTES
        output = self._output(settings) or MOST_OUTPUT
        usage = RequestUsage(input_tokens=tokens, output_tokens=output)
        # The input can also be a write of the prompt cache, and that costs more.
        written = replace(usage, cache_write_tokens=tokens)
        cost = self._price.most if isinstance(self._price, Price) else self._cost
        return max(cost(usage) or 0, cost(written) or 0)

    @property
    def _priced(self) -> bool:
        return self._cost(RequestUsage(input_tokens=1)) is not None

    @asynccontextmanager
    async def _counted(
        self,
        messages: list[ModelMessage],
        settings: ModelSettings | None,
        parameters: ModelRequestParameters,
    ) -> AsyncGenerator[_Call]:
        """Stand around one call."""
        if self._used.requests >= self._max_requests:
            msg = (
                "The next request would exceed the request_limit of"
                f" {self._max_requests}"
            )
            raise UsageLimitExceeded(msg)
        most = self._most(messages, settings, parameters)
        async with self._spending.call(self._key, most, priced=self._priced):
            self._used.requests += 1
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

    def _count(self, messages: list[ModelMessage], call: _Call, most: float) -> None:
        """Add the call to the sums. ``most`` is the most that it can cost. With a
        limit, it counts for a call that has no sure cost."""
        response, usage = call.response, RequestUsage()
        cost: float | None = 0.0
        sure = False
        reported: RequestUsage | None = None
        if response is not None:
            usage = response.usage
            # A call always has an input. Without its number, the call ended early or
            # the provider does not tell. It still counts what it did.
            known = usage.input_tokens > 0
            reported = usage if known else None
            if not known:
                said = _size([response]) // CHARACTERS
                usage = RequestUsage(
                    input_tokens=_size(messages) // CHARACTERS,
                    output_tokens=max(usage.output_tokens, said),
                )
            charge = _charge(response)
            if charge == 0 and self._priced:
                # For example a call with an own key at the relay. The tokens count,
                # and with the price 0 they cost nothing.
                charge = None
            sure = charge is not None or (call.whole and known)
            cost = self._cost(usage) if charge is None else charge
        if not sure and self._spending.limit is not None:
            cost = max(most, cost or 0)
        elif not sure:
            self._spending.unsure(most - (cost or 0))
        self._spending.add(usage, cost)
        self._used.add(usage, cost)
        self._used.sure = self._used.sure and sure
        self._used.last = reported or RequestUsage()
        if self._meter is not None and response is not None and response.parts:
            self._meter.answered()

    async def _metered(
        self, messages: list[ModelMessage], settings: ModelSettings | None
    ) -> list[ModelMessage]:
        if self._meter is None:
            return messages
        return await self._meter.add(messages, self._cost, self._output(settings) or 0)

    def _output(self, settings: ModelSettings | None) -> int | None:
        """The output limit of a call, or ``None`` when it has none."""
        own = self.wrapped.settings or {}
        return (settings or {}).get("max_tokens") or own.get("max_tokens")

    def _cheaper(
        self, settings: ModelSettings | None, err: ModelHTTPError
    ) -> ModelSettings | None:
        """``settings`` with the smallest useful output, when the call failed because no
        day can pay it. The app reserves the whole output limit."""
        output = self._output(settings)
        if above_budget(err) is None or (output or MOST_OUTPUT) <= LEAST_OUTPUT:
            return None
        log.warning("a call above the budget of a day: once more with less output")
        less = AnthropicModelSettings(max_tokens=LEAST_OUTPUT)
        thinking = cast("AnthropicModelSettings", settings or {}).get(
            "anthropic_thinking"
        )
        if thinking and thinking["type"] == "enabled":
            # It must be below the output limit.
            less["anthropic_thinking"] = {
                "type": "enabled",
                "budget_tokens": MIN_THINKING_TOKENS,
            }
        return merge_model_settings(settings, less)

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        messages = await self._metered(messages, model_settings)
        async with self._counted(
            messages, model_settings, model_request_parameters
        ) as call:
            ask = super().request
            try:
                response = await ask(messages, model_settings, model_request_parameters)
            except ModelHTTPError as err:
                if (less := self._cheaper(model_settings, err)) is None:
                    raise
                response = await ask(messages, less, model_request_parameters)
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
        messages = await self._metered(messages, model_settings)
        async with self._counted(
            messages, model_settings, model_request_parameters
        ) as call:
            ask = partial(
                super().request_stream,
                messages,
                model_request_parameters=model_request_parameters,
                run_context=run_context,
            )
            async with AsyncExitStack() as stack:
                try:
                    stream = await stack.enter_async_context(
                        ask(model_settings=model_settings)
                    )
                except ModelHTTPError as err:
                    if (less := self._cheaper(model_settings, err)) is None:
                        raise
                    stream = await stack.enter_async_context(ask(model_settings=less))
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
