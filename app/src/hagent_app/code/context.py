"""The context management of a code turn (TASK-121).

The context of a turn is the history, the instructions and the tool
definitions that one model request sends. The **context window** is the
most tokens that the model takes in one request. The app resolves it from
the model (its profile, else the ``genai-prices`` registry) with the
harness function ``resolve_context_window``. When the window does not
resolve, the app uses ``FALLBACK_CONTEXT_WINDOW``.

The model manages its context. The app gives it these harness parts:

- ``CompactOnRequest``: the tool ``compact_context(focus)``. The model
  calls it at the end of a phase of work. The strategy is
  ``TieredCompaction`` with the target ``ON_REQUEST_COMPACTION_FRACTION``
  of the window: first the cheap tiers, then a summary only when the
  history is still above the target. The focus of the model goes to the
  summary.
- ``PruneToolResults``: the tool ``prune_tool_result(tool_call_id,
  summary)``. The model replaces a tool result that it just read with its
  own summary.
- ``DeduplicateFileReads``: a tier of each ``TieredCompaction``. It blanks
  a full read of a file when a later full read of the same file exists.
- ``ClampOversizedMessages``: a standing guard and the first tier of each
  ``TieredCompaction``. It cuts one runaway part of a response (text or
  tool call arguments) to its head and tail.
- ``ReportContextUsage``: a reading of the context before each model
  request. ``ContextGauge`` writes the newest reading to the row of the
  turn, for the context gauge of the chat.

The automatic compaction is the guardrail. It starts at
``AUTO_COMPACTION_FRACTION`` of the window: ``TieredCompaction``, or the
provider compaction (``CompactAtFraction`` and ``NativeCompaction``).

Each edit of the history busts the prompt cache from the edit on, and the
next request pays a cache write. A clamp is accepted, because the other
outcome is a failed request. ``DeduplicateFileReads`` runs only as a tier
of a compaction, not before each request, so that a second read of a file
does not bust the cache.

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
from pydantic_ai_harness.compaction import (
    DEFAULT_CONTEXT_WINDOW,
    ClampOversizedMessages,
    ContextUsageMeasuredEvent,
    DeduplicateFileReads,
    resolve_context_window,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent, ToolCallPart
    from pydantic_ai.models import Model, ModelRequestContext

_LOG = logging.getLogger(__name__)

# The automatic compaction starts at this share of the context window.
# Operator decision 2026-12-02: it is only the guardrail. The model is meant
# to compact on request (compact_context) before this point, at a break in
# its work, where a size trigger cannot see the task.
AUTO_COMPACTION_FRACTION = 0.8
# The target of a compaction that the model asks for (compact_context).
# Operator decision 2026-12-02: the cheap tiers run first, and a summary
# only when the history is still above this share of the window. The model
# asks at a break in its work, so the history can shrink far below the
# guardrail, and the next phase starts with room.
ON_REQUEST_COMPACTION_FRACTION = 0.4
# The window when the model and the registry state none: the harness
# default (200,000 tokens). An early compaction costs one summary; a window
# that is too large costs a failed request.
FALLBACK_CONTEXT_WINDOW = DEFAULT_CONTEXT_WINDOW
# The most compactions that the model can ask for in one turn. Only a
# runaway reaches it (the cost budget is the real guardrail).
MAX_REQUESTED_COMPACTIONS = 20
# ClampOversizedMessages: one part of a response above this many tokens is
# a runaway generation. It keeps the head and the tail of the part.
CLAMP_PART_TOKENS = 50_000
CLAMP_KEEP_CHARS = 2_000
# The file read tool of the workspace (harness FileSystem).
READ_FILE_TOOL = "read_file"


def context_window(model: Model) -> tuple[int, bool]:
    """The context window of ``model`` in tokens, and ``True`` when it
    resolved. Else ``FALLBACK_CONTEXT_WINDOW`` and ``False``."""
    window = resolve_context_window(model)
    if window is None:
        return FALLBACK_CONTEXT_WINDOW, False
    return window, True


def auto_target(model: Model) -> int:
    """The context size in tokens from which the turn compacts by itself."""
    return int(context_window(model)[0] * AUTO_COMPACTION_FRACTION)


def on_request_target(model: Model) -> int:
    """The target in tokens of a compaction that the model asks for."""
    return int(context_window(model)[0] * ON_REQUEST_COMPACTION_FRACTION)


def file_key(call: ToolCallPart) -> str | None:
    """The file of a full read (``read_file`` with no line range), or
    ``None``. A read of a line range is not superseded by a later read: it
    can show other lines."""
    if call.tool_name != READ_FILE_TOOL:
        return None
    try:
        args = call.args_as_dict()
    except ValueError:
        return None
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return None
    if args.get("offset") not in (None, 1) or args.get("limit") is not None:
        return None
    return path


def clamp() -> ClampOversizedMessages[None]:
    """The clamp of one runaway part of a response."""
    return ClampOversizedMessages(
        max_part_tokens=CLAMP_PART_TOKENS,
        keep_head_chars=CLAMP_KEEP_CHARS,
        keep_tail_chars=CLAMP_KEEP_CHARS,
    )


def deduplicate() -> DeduplicateFileReads[None]:
    """The tier that blanks superseded full reads of a file."""
    return DeduplicateFileReads(file_key=file_key)


@dataclass
class CompactAtFraction(AbstractCapability[None]):
    """Ask for a provider compaction when the context of the request is
    above ``fraction`` of the window of the model that gets the request.
    ``NativeCompaction`` then compacts at the provider. It replaces
    ``TieredCompaction`` for a model that compacts on demand.

    ``tokens`` measures the context (``capabilities._context_tokens``)."""

    tokens: Callable[[ModelRequestContext], int]
    fraction: float = AUTO_COMPACTION_FRACTION

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        window, _ = context_window(request_context.model)
        if self.tokens(request_context) > int(window * self.fraction):
            ctx.request_compaction(reason="threshold")
        return request_context


@dataclass(frozen=True, slots=True)
class Reading:
    """One reading of the context: the tokens of the request, the window
    and whether the window resolved."""

    used_tokens: int
    window_tokens: int
    resolved: bool


@dataclass
class ContextGauge(AbstractCapability[None]):
    """Give each reading of ``ReportContextUsage`` to ``save``. A failure
    of ``save`` is logged: the gauge never fails a turn."""

    save: Callable[[Reading], Awaitable[None]]

    async def on_event(self, ctx: RunContext[None], *, event: AgentStreamEvent) -> None:
        if not isinstance(event, ContextUsageMeasuredEvent):
            return
        reading = Reading(event.used_tokens, event.window_tokens, event.resolved)
        try:
            await self.save(reading)
        except Exception:
            _LOG.exception("the context reading of a turn was not saved")


def gauge_json(
    used: int | None, window: int | None, resolved: int | None
) -> dict[str, Any] | None:
    """The ``context`` field of a turn from the columns of its row:
    ``None`` for a turn with no reading."""
    if used is None or not window:
        return None
    return {
        "used_tokens": int(used),
        "window_tokens": int(window),
        "fraction": round(int(used) / int(window), 4),
        "resolved": bool(resolved),
    }


__all__ = [
    "AUTO_COMPACTION_FRACTION",
    "CLAMP_KEEP_CHARS",
    "CLAMP_PART_TOKENS",
    "FALLBACK_CONTEXT_WINDOW",
    "MAX_REQUESTED_COMPACTIONS",
    "ON_REQUEST_COMPACTION_FRACTION",
    "CompactAtFraction",
    "ContextGauge",
    "Reading",
    "auto_target",
    "clamp",
    "context_window",
    "deduplicate",
    "file_key",
    "gauge_json",
    "on_request_target",
]
