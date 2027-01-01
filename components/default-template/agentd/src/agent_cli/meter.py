"""The meter: what the model reads at the very end of each of its calls.

It tells the agent what its context and its turn cost::

    <meter>
    turn: 12, started 2026-12-31 10:00:02 UTC
    now: 2026-12-31 10:03:10 UTC
    model: openai/gpt-6-luna
    cost today: 0.1234 of 0.5000 USD
    cost of this turn: 0.0123 USD
    messages: about 43456 tokens
    cost of the messages in each call: about 0.0043 USD from the cache, 0.0435 USD ...
    context window: 1050000 tokens, about 5 % used
    last call: 50000 tokens of input, 48000 of them cached
    warning: more than 40000 tokens of messages. ...
    </meter>

No program makes the context shorter, so the meter warns in steps (``_warning``).

``MeteredModel`` adds it to the call alone, so no history ever has it. The mark of the
prompt cache stands before it. So the part before it is the same in the next call, and
the provider reads that from its cache. A value that nobody knows is ``unknown``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from pydantic_ai.messages import (
    CachePoint,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    UserPromptPart,
)
from pydantic_ai.usage import RequestUsage

from agent_cli.channel import ChannelError
from agent_cli.edit import size_of
from agent_cli.files import media_tokens
from agent_cli.journal import log_cause

log = logging.getLogger(__name__)

# The cost of a usage in USD, or ``None`` with no known price.
type Cost = Callable[[RequestUsage], float | None]

UNKNOWN = "unknown"
# What each agent must know about the block. It comes with the instructions.
RULE = (
    "Each call ends with a block `<meter>`: the time, the cost and the size of your"
    " context. Your program writes it. It is no message of a person and needs no"
    " answer, so do not write about it. `agent-cli context` lists what is in your"
    " context. Nobody else makes your context smaller: do it yourself when the meter"
    " warns you."
)
# The steps of the warnings: the tokens of the messages, and the used part of the
# window in percent. An agent pays for all its messages in each call. Anthropic writes
# them to its cache again after an hour with no call, for 2 times the input price. At
# 3 USD for a million tokens, this is 0.24 USD for 40,000 tokens and 0.60 USD for
# 100,000. The default budget of a day is 0.50 USD.
MANY_TOKENS = 40_000
TOO_MANY_TOKENS = 100_000
FULL = 70
ALMOST_FULL = 85
# One call with no cache costs this part of the budget of a day, in percent.
DEAR = 25
HOW = "How: `agent-cli context --help` and the skill `own-context`"
SOON = f"Make your context smaller when this task ends. {HOW}"
NOW = f"Make your context smaller now, before all other work. {HOW}"
# How long a call waits for the cost of today.
BUDGET_SECONDS = 3.0


def context_window(facts: Mapping[str, Any], key: str, known: int | None) -> int | None:
    """The context window of the model ``key`` in tokens: the one in ``GET /self``,
    else ``known``, the one that Pydantic AI knows."""
    for row in facts.get("allowed_models") or ():
        if row.get("key") == key and isinstance(row.get("context_window"), int):
            return int(row["context_window"])
    return known


def _warning(
    size: int, used: int | None, cost: float | None, daily: object
) -> str | None:
    """The strongest warning about the context, or ``None``."""
    share = 0
    if cost is not None and isinstance(daily, int | float) and daily > 0:
        share = int(cost * 100 / daily)
    if used is not None and used >= ALMOST_FULL:
        return f"the context window is almost full ({used} %). {NOW}"
    if size >= TOO_MANY_TOKENS:
        return f"more than {TOO_MANY_TOKENS} tokens of messages. {NOW}"
    if share >= DEAR:
        about = f"one call without the cache costs {share} % of your budget of a day"
        return f"{about}. {NOW}"
    if used is not None and used >= FULL:
        return f"{used} % of the context window is full. {SOON}"
    if size >= MANY_TOKENS:
        return f"more than {MANY_TOKENS} tokens of messages. {SOON}"
    return None


def _time(at: datetime) -> str:
    return f"{at.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"


def _usd(value: object) -> str:
    known = isinstance(value, int | float) and not isinstance(value, bool)
    return f"{value:.4f}" if known else UNKNOWN


@dataclass(slots=True)
class Used:
    """The calls, the tokens and the cost of one turn. ``cost_usd`` is ``None`` when a
    call has no known price. ``sure`` is false when it has an estimate for a call that
    the provider did not measure. ``last`` is the usage of the last call, or ``None``
    before the first one. It has no tokens when the provider did not tell them."""

    requests: int = 0
    input: int = 0
    cached: int = 0
    output: int = 0
    cost_usd: float | None = 0.0
    sure: bool = True
    last: RequestUsage | None = None
    # How many tokens a call has above the estimate of its messages: the instructions,
    # the tools, the images and the hidden reasoning.
    more: int = 0
    # The same from the last call with no file, and the tokens of the files in ``more``.
    # The size of a file is a guess, so a call with other files cannot use its error.
    more_bare: int = 0
    more_files: int = 0

    @property
    def known_usd(self) -> float | None:
        return self.cost_usd if self.sure else None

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


@dataclass(slots=True)
class Meter:
    """The facts of one run. ``used`` has the calls of the turn so far. ``budget`` asks
    the app for the budget, and ``first`` is the one that the run just read. ``notes``
    has lines that the next call with an answer shows one time. ``mark`` is the mark of
    the prompt cache, and a model with no such mark drops it."""

    turn: str
    started: datetime
    key: str
    window: int | None
    used: Used
    budget: Callable[[], Mapping[str, Any]]
    first: Mapping[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    mark: CachePoint | None = None
    shown: int = 0

    def answered(self) -> None:
        """A model answered a call, so it has the notes of it."""
        del self.notes[: self.shown]
        self.shown = 0

    async def add(
        self, messages: list[ModelMessage], cost: Cost, output: int = 0
    ) -> list[ModelMessage]:
        """``messages`` with the meter at their end. The given ones do not change.
        ``cost`` gives the cost of a usage, and ``output`` is the output limit of the
        call: the window must have room for it."""
        text = await self._text(messages, cost, output)
        part = UserPromptPart([*([self.mark] if self.mark else []), text])
        if messages and isinstance(last := messages[-1], ModelRequest):
            return [*messages[:-1], replace(last, parts=[*last.parts, part])]
        return [*messages, ModelRequest(parts=[part])]

    async def _text(
        self, messages: Sequence[ModelMessage], cost: Cost, output: int
    ) -> str:
        budget = await self._today()
        today, daily = budget.get("spent_today_usd"), budget.get("daily_usd")
        size = size_of(messages)
        used = self._used_part(messages, size, output)
        window = UNKNOWN
        if self.window:
            window = f"{self.window} tokens, about {used} % used"
        usage = RequestUsage(input_tokens=size)
        cached = cost(replace(usage, cache_read_tokens=size))
        plain, written = cost(usage), cost(replace(usage, cache_write_tokens=size))
        whole = None if plain is None or written is None else max(plain, written)
        warning = _warning(size, used, whole, daily)
        files = media_tokens(messages)
        guess = f", {files} of them a rough guess for images and PDFs" if files else ""
        lines = [
            f"turn: {self.turn or UNKNOWN}, started {_time(self.started)}",
            f"now: {_time(datetime.now(UTC))}",
            f"model: {self.key}",
            f"cost today: {_usd(today)} of {_usd(daily)} USD",
            f"cost of this turn: {_usd(self.used.known_usd)} USD",
            f"messages: about {size} tokens{guess}",
            f"cost of the messages in each call: about {_usd(cached)} USD from the"
            f" cache, {_usd(whole)} USD without it",
            f"context window: {window}",
            f"last call: {self._last(messages)}",
            *([f"warning: {warning}"] if warning else []),
            *self.notes,
        ]
        self.shown = len(self.notes)
        return "\n".join(["<meter>", *lines, "</meter>"])

    def _used_part(
        self, messages: Sequence[ModelMessage], size: int, output: int
    ) -> int | None:
        """How much of the window the next call uses, in percent, without the room for
        its output."""
        if not self.window:
            return None
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if isinstance(message, ModelResponse) and message.usage.input_tokens:
                known = message.usage.input_tokens
                before = messages[:index]
                self.used.more = known - size_of(before)
                self.used.more_files = media_tokens(before)
                if not self.used.more_files:
                    self.used.more_bare = self.used.more
                break
        else:
            if media_tokens(messages) != self.used.more_files:
                self.used.more = self.used.more_bare
        room = self.window - output if output < self.window else self.window
        return max(size + self.used.more, 0) * 100 // room

    def _last(self, messages: Sequence[ModelMessage]) -> str:
        """The input of the last call. For the first call of a turn, the saved history
        has it."""
        usage = self.used.last
        if usage is None:
            old = (m.usage for m in reversed(messages) if isinstance(m, ModelResponse))
            usage = next(old, None)
        if usage is None or not usage.input_tokens:
            return UNKNOWN
        return (
            f"{usage.input_tokens} tokens of input,"
            f" {usage.cache_read_tokens} of them cached"
        )

    async def _today(self) -> Mapping[str, Any]:
        """The budget now. Other programs of the agent also spend it, so only the app
        knows it."""
        first, self.first = self.first, None
        if first is not None:
            return first
        try:
            async with asyncio.timeout(BUDGET_SECONDS):
                return await asyncio.to_thread(self.budget)
        except (ChannelError, TimeoutError) as err:
            log.info("the meter has no cost of today: %s", log_cause(err))
            return {}
