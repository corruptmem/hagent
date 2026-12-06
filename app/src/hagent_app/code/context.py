"""The context management of a code turn (TASK-121).

The context of a turn is the history, the instructions and the tool
definitions that one model request sends. The **context window** is the
most tokens that the model takes in one request. The app resolves it from
the model (its profile, else the ``genai-prices`` registry) with the
harness function ``resolve_context_window``. When the window does not
resolve, the app uses ``FALLBACK_CONTEXT_WINDOW``.

The **price tier start** of a model is the input size from which a higher
price applies to each token of the request (a long-context price). The
price table of the meter gives it (``PriceTable.tier_start``).

The **context limit** of a model is the lower of two sizes:
``AUTO_COMPACTION_FRACTION`` of its window, and ``PRICE_TIER_MARGIN``
below its price tier start. A model with no price tier has only the first.
The **effective limit** of a turn is the lowest context limit of the models
that can get its history: the chat model and the refusal fallback model
(``context_limit``). The reset (TASK-167) makes no model call, so the model
of the job ``compaction`` gets no history.

The **context ceiling** of a model is the lower of two sizes:
``CEILING_FRACTION`` of its window, and its price tier start. Above it, a
request comes near a failure or pays the higher price. The **effective
ceiling** of a turn is the lowest context ceiling of the same models
(``context_ceiling``). After a reset that left more than
``RESET_SKIP_FRACTION`` of the effective limit, the automatic reset waits
until the context passes the effective ceiling. Without this rule, a reset
runs at each step and rewrites the prompt cache at each step.

The model manages its context. The app gives it these harness parts:

- ``CompactOnRequest``: the tool ``compact_context(focus)``. The model
  calls it at the end of a phase of work. The strategy is
  ``ResetCompaction`` (TASK-167). The tool accepts each request above
  ``ON_REQUEST_COMPACTION_FRACTION`` of the effective limit, and refuses
  a request below it. The reset puts the focus of the request after its
  notice, and a later reset keeps it.
- ``PruneToolResults``: the tool ``prune_tool_result(tool_call_id,
  summary)``. The model replaces a tool result that it just read with its
  own summary.
- ``ClampOversizedMessages``: a standing guard. It cuts one runaway part of
  a response (text or tool call arguments) to its head and tail.
- ``ReportContextUsage``: a reading of the context before each model
  request. ``ContextGauge`` writes the newest reading, with the effective
  limit, to the row of the turn, for the context gauge of the chat. The
  gauge shows 100% where the automatic compaction starts.

The automatic compaction is the guardrail. It starts at the effective
limit: ``ResetCompaction`` (TASK-167), or the provider compaction
(``CompactionThreshold`` and ``NativeCompaction``).

Each edit of the history busts the prompt cache from the edit on, and the
next request pays a cache write. A clamp is accepted, because the other
outcome is a failed request. A reset rewrites the history once, down to a
short tail. Between two resets the history only grows, so each request
extends the cached prefix of the one before it. Before TASK-167,
``ClearToolResults`` cleared a few old results on each compaction, and
each clear busted the cache again.

The goal and its done criteria are in the instructions of the harness
``Goal`` capability (``code/goal.py``). Each request sends the
instructions again, outside the history, so no compaction strategy can
remove them. A pin (``pydantic_ai_harness.compaction.pin``) in the history
would stay for ever, and each turn would add one more.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai_harness.compaction import (
    DEFAULT_CONTEXT_WINDOW,
    ClampOversizedMessages,
    ContextUsageMeasuredEvent,
    resolve_context_window,
)

from hagent_app.providers.chat import MeteredModel

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent
    from pydantic_ai.models import Model

_LOG = logging.getLogger(__name__)

# The context limit of a model is at most this share of its window.
# Operator decision 2026-12-02: the automatic compaction is only the
# guardrail. The model is meant to compact on request (compact_context)
# before this point, at a break in its work, where a size trigger cannot
# see the task.
AUTO_COMPACTION_FRACTION = 0.8
# The context limit stays this many tokens below the price tier start of
# the model. Operator decision 2026-12-02: a request above the tier start
# pays the higher price for each of its tokens (for example from 272,000
# input tokens on gpt-6.1-terra and gpt-6-luna). The margin covers the
# messages that a step adds after the check.
PRICE_TIER_MARGIN = 12_000
# The ceiling stays this many tokens below the price tier start. The
# estimate of a request (the last usage plus the new messages) can be off
# by some thousand tokens, and one token above the tier start makes the
# whole request pay the higher price.
CEILING_TIER_MARGIN = 4_000
# The context ceiling of a model is at most this share of its window
# (TASK-167 review, S5): the automatic reset always runs above it.
CEILING_FRACTION = 0.9
# The target of a compaction that the model asks for (compact_context), as
# a share of the effective limit. Operator decision 2026-12-02: the cheap
# tiers run first, and a summary only when the history is still above the
# target. The model asks at a break in its work, so the history can shrink
# far below the guardrail, and the next phase starts with room. TASK-171:
# 0.2 (was 0.4), so the model can clear a phase of work at about 52,000
# tokens on a limit of 260,000.
ON_REQUEST_COMPACTION_FRACTION = 0.2
# The window when the model and the registry state none: the harness
# default (200,000 tokens). An early compaction costs a reread of some
# earlier work; a window that is too large costs a failed request.
FALLBACK_CONTEXT_WINDOW = DEFAULT_CONTEXT_WINDOW
# The most compactions that the model can ask for in one turn. Only a
# runaway reaches it (the cost budget is the real guardrail).
MAX_REQUESTED_COMPACTIONS = 20
# ClampOversizedMessages: one part of a response above this many tokens is
# a runaway generation. It keeps the head and the tail of the part.
CLAMP_PART_TOKENS = 50_000
CLAMP_KEEP_CHARS = 2_000


def context_window(model: Model) -> tuple[int, bool]:
    """The context window of ``model`` in tokens, and ``True`` when it
    resolved. Else ``FALLBACK_CONTEXT_WINDOW`` and ``False``."""
    window = resolve_context_window(model)
    if window is None:
        return FALLBACK_CONTEXT_WINDOW, False
    return window, True


def price_tier_start(model: Model) -> int | None:
    """The price tier start of ``model``, or ``None``: a model with one
    price for each input size, with no price, or with no meter."""
    inner: Model = model
    while not isinstance(inner, MeteredModel):
        if not isinstance(inner, WrapperModel):
            return None
        inner = inner.wrapped
    return inner.price_table.tier_start(inner.price_provider, inner.wrapped.model_name)


def model_limit(model: Model) -> int:
    """The context limit of ``model`` in tokens."""
    limit = int(context_window(model)[0] * AUTO_COMPACTION_FRACTION)
    tier = price_tier_start(model)
    if tier is not None:
        limit = min(limit, tier - PRICE_TIER_MARGIN)
    return max(limit, 1)


def context_limit(models: Iterable[Model]) -> int:
    """The effective limit of a turn: the lowest context limit of the
    models that can get its history."""
    return min(model_limit(m) for m in models)


def model_ceiling(model: Model) -> int:
    """The context ceiling of ``model`` in tokens. It is never below the
    context limit."""
    ceiling = int(context_window(model)[0] * CEILING_FRACTION)
    tier = price_tier_start(model)
    if tier is not None:
        ceiling = min(ceiling, tier - CEILING_TIER_MARGIN)
    return max(ceiling, model_limit(model))


def context_ceiling(models: Iterable[Model]) -> int:
    """The effective ceiling of a turn: the lowest context ceiling of the
    models that can get its history."""
    return min(model_ceiling(m) for m in models)


def on_request_target(limit: int) -> int:
    """The target in tokens of a compaction that the model asks for, for
    the effective limit ``limit``."""
    return max(int(limit * ON_REQUEST_COMPACTION_FRACTION), 1)


def clamp() -> ClampOversizedMessages[None]:
    """The clamp of one runaway part of a response."""
    return ClampOversizedMessages(
        max_part_tokens=CLAMP_PART_TOKENS,
        keep_head_chars=CLAMP_KEEP_CHARS,
        keep_tail_chars=CLAMP_KEEP_CHARS,
    )


@dataclass(frozen=True, slots=True)
class Reading:
    """One reading of the context: the tokens of the request, the effective
    limit of the turn, and whether the window of the chat model resolved
    (else the limit comes from the fallback window)."""

    used_tokens: int
    limit_tokens: int
    resolved: bool


@dataclass
class ContextGauge(AbstractCapability[None]):
    """Give each reading of ``ReportContextUsage`` to ``save``, measured
    against ``limit`` (the effective limit): 100% is where the automatic
    compaction starts. A failure of ``save`` is logged: the gauge never
    fails a turn."""

    save: Callable[[Reading], Awaitable[None]]
    limit: int

    async def on_event(self, ctx: RunContext[None], *, event: AgentStreamEvent) -> None:
        if not isinstance(event, ContextUsageMeasuredEvent):
            return
        reading = Reading(event.used_tokens, self.limit, event.resolved)
        try:
            await self.save(reading)
        except Exception:
            _LOG.exception("the context reading of a turn was not saved")


def gauge_json(
    used: int | None, limit: int | None, resolved: int | None
) -> dict[str, Any] | None:
    """The ``context`` field of a turn from the columns of its row:
    ``None`` for a turn with no reading."""
    if used is None or not limit:
        return None
    return {
        "used_tokens": int(used),
        "limit_tokens": int(limit),
        "fraction": round(int(used) / int(limit), 4),
        "resolved": bool(resolved),
    }


__all__ = [
    "AUTO_COMPACTION_FRACTION",
    "CEILING_FRACTION",
    "CLAMP_KEEP_CHARS",
    "CLAMP_PART_TOKENS",
    "FALLBACK_CONTEXT_WINDOW",
    "MAX_REQUESTED_COMPACTIONS",
    "ON_REQUEST_COMPACTION_FRACTION",
    "PRICE_TIER_MARGIN",
    "ContextGauge",
    "Reading",
    "clamp",
    "context_ceiling",
    "context_limit",
    "context_window",
    "gauge_json",
    "model_ceiling",
    "model_limit",
    "on_request_target",
    "price_tier_start",
]
