"""Early collapse of tool results inside one agent turn (task-48).

Terms:

- **Collapse**: the runtime replaces a tool result in the provider request
  with its compact form. It does this once for each result.
- **Compact form**: a short text that keeps what the model needs to
  continue: the tool name, the arguments in short, ``ok`` or the error
  code, the size of the full result, the workspace file of the full result
  with a read hint (when there is one), and the summary block of a large
  result (else a bounded head of the result).
- **Keep count**: ``tool_results.keep_full`` of the definition. The newest
  results up to this count stay in full.

The rule: each tool result goes in full to the first model request after
it arrives. A retry prompt of a tool call (a tool message without a result)
counts as one of the newest results but never collapses. The results of
the newest request always stay in full, also
when one step makes more parallel calls than the keep count. When a result
is no longer one of the newest ``keep_full`` results, it collapses for good.

A provider prompt cache reuses only a prefix that has not changed. So the
runtime collapses each result once and never changes it again. With the
default keep count of 1, the message history of request n is a
byte-identical prefix of request n+1, apart from the newest step of request
n. With a larger keep count, each result collapses once too, but the
collapse lands before the newest step.

``ToolResultCollapse`` is a Pydantic AI capability. Its
``before_model_request`` writes the compact forms back to the message
history of the run, as ``ClearToolResults`` does. So the compact form stays
fixed, and ``TieredCompaction`` measures the compacted size. It builds new
message and part objects and never changes a part in place.

The compact form is a pure function of the result text, the call arguments
and the values that the reducer recorded (``ReducedResult``). It uses the
summary marker of the reducer and makes no new random value, so the same
input gives the same bytes.

The turn trace keeps the full results. ``turn_tool_calls`` holds each full
result, and ``CollapseLedger.restore`` puts the full results back into the
messages that the runner records.
"""

from __future__ import annotations

import json
from dataclasses import KW_ONLY, dataclass, field, replace
from typing import TYPE_CHECKING, Any, TypeGuard

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)

from hagent_app.pipeline.turns.tool_results import (
    ReducedResult,
    ResultReducer,
    result_status,
)

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.models import ModelRequestContext

__all__ = [
    "ARGS_CHARS",
    "HEAD_CHARS",
    "CollapseLedger",
    "CollapsedResult",
    "ToolResultCollapse",
    "compact_form",
]

# The maximum length of the arguments in a compact form.
ARGS_CHARS = 300
# The maximum length of the head of a result in a compact form.
HEAD_CHARS = 500


def _plain_return(part: object) -> TypeGuard[ToolReturnPart]:
    """True for the result of a function tool.

    The framework subclasses (tool search, capability loads) carry
    structured content for the framework, so they never collapse.
    """
    return type(part) is ToolReturnPart


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def short_arguments(args: dict[str, Any]) -> str:
    """The arguments as sorted, compact JSON, clipped to ``ARGS_CHARS``."""
    text = json.dumps(
        args, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return _clip(text, ARGS_CHARS)


def compact_form(
    *,
    tool: str,
    arguments: str,
    content: str,
    reduced: ReducedResult | None,
    read_hint: str | None,
) -> str:
    """The compact form of one tool result (module docstring).

    ``reduced`` is what the reducer recorded for a large result, or
    ``None``. ``read_hint`` tells the agent how to read the result file.
    """
    if reduced is not None:
        failed, code = reduced.failed, reduced.error_code
        chars, head = reduced.chars, reduced.head
    else:
        failed, code = result_status(content)
        chars, head = len(content), content
    if failed:
        status = "error " + json.dumps(code) if code is not None else "error"
    else:
        status = "ok"
    path = reduced.path if reduced is not None else None
    header = (
        f"[Earlier tool result, collapsed by the runtime. Tool: {json.dumps(tool)}. "
        f"Arguments: {arguments}. Status: {status}. The full result has "
        f"{chars} characters."
    )
    if path is not None:
        header += f" The full result is in the workspace file {json.dumps(path)}."
        if read_hint:
            header += " " + read_hint
    elif chars > HEAD_CHARS:
        header += " Only the start is kept."
    header += "]"
    if reduced is not None and reduced.summary is not None:
        return header + "\n" + reduced.summary
    return header + "\nStart of the result:\n" + _clip(head, HEAD_CHARS)


@dataclass(frozen=True, slots=True)
class CollapsedResult:
    """The decision for one tool result. ``compact`` equals ``original``
    when the compact form is not shorter: the result then stays as it is."""

    tool: str
    original: str
    compact: str

    @property
    def changed(self) -> bool:
        return self.compact != self.original


@dataclass(slots=True)
class CollapseLedger:
    """The collapse decisions of one turn, by message and part position.

    Positions are stable: the message history of a run only grows, and the
    compaction strategies replace parts but keep their positions.
    """

    decided: dict[tuple[int, int], CollapsedResult] = field(default_factory=dict)

    @property
    def collapsed(self) -> list[CollapsedResult]:
        return [entry for entry in self.decided.values() if entry.changed]

    def restore(self, messages: list[ModelMessage]) -> list[ModelMessage]:
        """A copy of ``messages`` with the full results put back.

        A part that a later compaction replaced (for example with the
        ``ClearToolResults`` placeholder) stays as it is.
        """
        out = list(messages)
        by_message: dict[int, dict[int, CollapsedResult]] = {}
        for (index, part_index), entry in self.decided.items():
            if entry.changed:
                by_message.setdefault(index, {})[part_index] = entry
        for index, entries in by_message.items():
            if index >= len(out):
                continue
            message = out[index]
            if not isinstance(message, ModelRequest):
                continue
            parts = list(message.parts)
            changed = False
            for part_index, entry in entries.items():
                if part_index >= len(parts):
                    continue
                part = parts[part_index]
                if _plain_return(part) and part.content == entry.compact:
                    parts[part_index] = replace(part, content=entry.original)
                    changed = True
            if changed:
                out[index] = replace(message, parts=parts)
        return out


@dataclass
class ToolResultCollapse(AbstractCapability[None]):
    """The capability that collapses tool results early (module docstring).

    ``reducer`` gives the tool names and the reduced large results. Without
    it, the tool names stay as the model sees them.
    """

    _: KW_ONLY
    reducer: ResultReducer | None
    ledger: CollapseLedger
    keep_full: int = 1

    def collapse(self, messages: list[ModelMessage]) -> list[ModelMessage]:
        """The messages with each due result collapsed. The same list if
        nothing changes."""
        # Each tool message of the provider request takes a slot: a result,
        # or a retry prompt of a tool call. A retry prompt never collapses,
        # but it counts toward the newest slots, as for the cache
        # breakpoint (``providers/breakpoints.py``).
        slots: list[tuple[int, int, ToolReturnPart | None]] = []
        for index, message in enumerate(messages):
            if isinstance(message, ModelRequest):
                for part_index, part in enumerate(message.parts):
                    if _plain_return(part):
                        slots.append((index, part_index, part))
                    elif isinstance(part, RetryPromptPart) and part.tool_name:
                        slots.append((index, part_index, None))
        newest = len(messages) - 1
        keep = max(self.keep_full, sum(1 for i, _, _ in slots if i == newest))
        due = [
            (index, part_index, slot)
            for index, part_index, slot in slots[: max(0, len(slots) - keep)]
            if slot is not None and (index, part_index) not in self.ledger.decided
        ]
        if not due:
            return messages
        calls = self._calls(messages)
        updates: dict[int, dict[int, ToolReturnPart]] = {}
        for index, part_index, due_part in due:
            entry = self._decide(due_part, calls.get((index, due_part.tool_call_id)))
            self.ledger.decided[(index, part_index)] = entry
            if entry.changed:
                new_part = replace(due_part, content=entry.compact)
                updates.setdefault(index, {})[part_index] = new_part
        if not updates:
            return messages
        out = list(messages)
        for index, parts in updates.items():
            message = out[index]
            assert isinstance(message, ModelRequest)  # noqa: S101 - from returns
            new_parts = [parts.get(i, p) for i, p in enumerate(message.parts)]
            out[index] = replace(message, parts=new_parts)
        return out

    @staticmethod
    def _calls(
        messages: list[ModelMessage],
    ) -> dict[tuple[int, str], ToolCallPart]:
        """The tool call of each result, by result message and call ID.

        A result answers the latest call with its ID before it.
        """
        latest: dict[str, ToolCallPart] = {}
        out: dict[tuple[int, str], ToolCallPart] = {}
        for index, message in enumerate(messages):
            if isinstance(message, ModelResponse):
                for call_part in message.parts:
                    if isinstance(call_part, ToolCallPart):
                        latest[call_part.tool_call_id] = call_part
            else:
                for part in message.parts:
                    if _plain_return(part) and (call := latest.get(part.tool_call_id)):
                        out[(index, part.tool_call_id)] = call
        return out

    def _decide(
        self, part: ToolReturnPart, call: ToolCallPart | None
    ) -> CollapsedResult:
        reducer = self.reducer
        names = reducer.names if reducer is not None else {}
        tool = names.get(part.tool_name, part.tool_name)
        content = part.content
        if not isinstance(content, str):
            text = json.dumps(content, ensure_ascii=False, default=str)
            return CollapsedResult(tool, text, text)
        reduced = (
            reducer.reduced.get(part.tool_call_id) if reducer is not None else None
        )
        if reduced is not None and reduced.text != content:
            reduced = None
        try:
            args = call.args_as_dict() if call is not None else {}
        except ValueError:
            args = {}
        compact = compact_form(
            tool=tool,
            arguments=short_arguments(args),
            content=content,
            reduced=reduced,
            read_hint=(
                reducer.read_hint(reduced.path)
                if reducer is not None and reduced is not None and reduced.path
                else None
            ),
        )
        if len(compact) >= len(content):
            compact = content
        return CollapsedResult(tool, content, compact)

    async def before_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        """Collapse the due results in the history and in this request."""
        history = ctx.messages
        compacted = self.collapse(history)
        if compacted is history:
            return request_context
        # Write back to the run history, so the compact form stays fixed.
        history[:] = compacted
        return replace(request_context, messages=list(compacted))
