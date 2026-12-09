"""The steps of a turn that a compaction removed from its history (TASK-116).

A compaction of the history during a turn replaces the older messages: the
provider compaction (``NativeCompaction``) with one compaction part, the
reset (``ResetCompaction``, TASK-167) with a notice. ``StepPersistence``
then saves the compacted history, so the snapshot of the turn no longer
holds the start of the turn. Before this module, the transcript showed
only a compaction marker for these steps. A delegation (``delegate_task``,
``run_workflow``) in them was hidden, but the meter still showed the calls
of its helper agent.

Two paths compact a turn, and each gives the removed messages:

- The provider compaction sends a ``CompactionEndEvent``. Its record holds
  the summarized messages (``CompactionRecord.summarized``).
  ``CompactionSteps.on_event`` reads it.
- ``ResetCompaction`` changes the history in its own model request hook
  (or as the strategy of ``CompactOnRequest``) and sends no event.
  ``StepsResetCompaction`` gives the messages that it removes
  (``removed_steps``) to ``CompactionSteps.save``.

``CompactionSteps.save`` keeps the messages of the model run of the turn
and appends them as one JSON line to the steps file of the run:
``<run ID>/compacted-steps.jsonl`` in the history folder of the tree, next
to the snapshot. The file goes with its run: the tree prunes it
with the run folder, and git keeps it. The transcript builds the parts of
these messages and puts them before the parts of the snapshot
(``transcript.with_steps``).

The file holds the full messages, as the snapshot did before the
compaction, with each secret value replaced before the write
(``code/redaction.py``, TASK-176). The transcript redacts them again when
it reads them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    CompactionEndEvent,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolResultSource,
    ToolReturnPart,
)
from pydantic_ai_harness.compaction import (
    CurrentStatePart,
    ResetCompaction,
    ResetNotice,
    ResetNoticePart,
    default_reset_notice,
)
from pydantic_ai_harness.compaction._reset_compaction import is_reset_part
from pydantic_ai_harness.compaction._shared import (
    estimate_context_tokens,
    estimate_token_count,
    is_user_part,
    user_turn_starts,
)

from hagent_app.code.redaction import SecretRedactor

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Sequence
    from pathlib import Path

    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent, ModelMessage
    from pydantic_ai.models import ModelRequestContext

_LOG = logging.getLogger(__name__)

# The steps file in the folder of a run of the history store.
STEPS_FILE = "compacted-steps.jsonl"
# The mode of the steps file: the app writes, every user reads (as the
# brain folder).
FILE_MODE = 0o644
# The name of the harness tool of ``CompactOnRequest``.
COMPACT_CONTEXT_TOOL = "compact_context"


def append_line(path: Path, line: bytes) -> None:
    """Append ``line`` and a newline to ``path``. A symbolic link at
    ``path`` is refused (``O_NOFOLLOW``)."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
    fd = os.open(path, flags, FILE_MODE)
    try:
        os.write(fd, line + b"\n")
    finally:
        os.close(fd)


@dataclass
class CompactionSteps(AbstractCapability[None]):
    """Append the steps of the turn that each compaction of the run removed
    to the steps file of the run. ``run_dir`` is the folder of the run in
    the history store."""

    run_dir: Path
    # The secret values now (``code/redaction.py``). The steps file holds
    # tool results, and git keeps it, so each value is replaced before the
    # write (TASK-176).
    secrets: Callable[[], Iterable[str]] = tuple
    # The newest line: a compaction that Pydantic AI discarded and made
    # again summarizes the same messages, and the file keeps them once.
    _last: bytes | None = field(default=None, repr=False)
    _redactor: SecretRedactor = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._redactor = SecretRedactor(self.secrets)

    async def on_event(self, ctx: RunContext[None], *, event: AgentStreamEvent) -> None:
        if isinstance(event, CompactionEndEvent) and event.record.summarized:
            await self.save(ctx, event.record.summarized)

    async def save(self, ctx: RunContext[None], summarized: list[ModelMessage]) -> None:
        """Append the messages of ``summarized`` that the model run of the
        turn made."""
        own = [m for m in summarized if m.run_id == ctx.run_id]
        if not own:
            return
        # The redaction works on the parsed messages: a tool call holds its
        # arguments as a JSON text, so the line would escape a secret in it
        # twice.
        data = ModelMessagesTypeAdapter.dump_python(own, mode="json")
        data = self._redactor.value(data)
        line = json.dumps(data, ensure_ascii=False).encode()
        if line == self._last:
            return
        self._last = line
        await asyncio.to_thread(append_line, self.run_dir / STEPS_FILE, line)


def removed_steps(
    messages: Sequence[ModelMessage], compacted: Sequence[ModelMessage]
) -> list[ModelMessage]:
    """The messages of ``messages`` that a compaction to ``compacted`` took
    out of the history. A request that the compaction rebuilt (it keeps
    only the user prompts of a turn) gives its other parts. The user
    prompts and the earlier reset notices are not steps."""
    kept_messages = {id(m) for m in compacted}
    kept_parts = {
        id(part) for m in compacted if isinstance(m, ModelRequest) for part in m.parts
    }
    out: list[ModelMessage] = []
    for message in messages:
        if id(message) in kept_messages:
            continue
        if isinstance(message, ModelRequest):
            parts = [
                part
                for part in message.parts
                if id(part) not in kept_parts
                and not is_user_part(part)
                and not is_reset_part(part)
            ]
            if parts:
                out.append(replace(message, parts=parts))
            continue
        out.append(message)
    return out


# S5 of the TASK-167 review: when the previous reset left more than this
# share of the trigger, the kept shape alone is close to the trigger, and
# a reset at each step would rewrite the prompt cache at each step. The
# automatic reset then waits until the history passes ``ceiling``.
RESET_SKIP_FRACTION = 0.6
# The text that the notice adds (TASK-167, TASK-197): the reset keeps the
# prompt and the chat messages of the current turn, and never the first
# request of an earlier turn. The text gives no position. An automatic reset
# and ``compact_context`` put the prompt before the notice. A cold reset at
# the start of a turn keeps the prompt in the newest messages, after the
# notice (TASK-197 review S1).
TURN_PROMPT_NOTE = (
    " The reset kept the prompt of the current turn and the chat messages of this turn."
)


def turn_notice(facts: ResetNotice) -> str:
    """The text of the reset notice of a code turn: the harness text with
    no claim about the first request of the conversation, and a sentence
    that says that the reset kept the prompt of the current turn."""
    return default_reset_notice(replace(facts, kept_first_request=False)) + (
        TURN_PROMPT_NOTE
    )


def focus_part(
    messages: Sequence[ModelMessage], run_id: str | None = None
) -> CurrentStatePart | None:
    """The newest ``CurrentStatePart`` (the focus of a ``compact_context``
    call) in ``messages``, or ``None``. With ``run_id``, only a part of a
    request of that run counts: a focus belongs to the turn that set it."""
    for message in reversed(messages):
        if not isinstance(message, ModelRequest):
            continue
        if run_id is not None and message.run_id != run_id:
            continue
        for part in reversed(message.parts):
            if isinstance(part, CurrentStatePart):
                return part
    return None


async def carry_focus(ctx: RunContext[None]) -> CurrentStatePart | None:
    """The ``restate`` of a reset with no new focus: the focus of the
    previous reset stays after the new notice. The harness removes the
    parts of an earlier reset, so without this a later reset (automatic
    or on request) loses the focus. Only a focus of the current run stays:
    a later turn does not inherit it."""
    if ctx.run_id is None:
        return None
    part = focus_part(ctx.messages, ctx.run_id)
    if part is None:
        return None
    return CurrentStatePart(content=part.content, source=part.source)


def focus_restate(
    focus: str,
) -> Callable[[RunContext[None]], Awaitable[CurrentStatePart | None]]:
    """The ``restate`` of a reset that ``compact_context(focus)`` asked
    for: the focus text after the notice. The model wrote the text, so its
    source is the tool ``compact_context``, not the operator."""
    source = ToolResultSource(tool_name=COMPACT_CONTEXT_TOOL)

    async def restate(ctx: RunContext[None]) -> CurrentStatePart | None:
        del ctx
        return CurrentStatePart(content=focus, source=source)

    return restate


@dataclass
class ResetState:
    """What the resets of one turn share: ``left`` is the estimated
    context in tokens after the newest reset, and ``logged`` is ``True``
    after the first skip was logged."""

    left: int | None = None
    logged: bool = False


@dataclass
class StepsResetCompaction(ResetCompaction[None]):
    """The harness ``ResetCompaction`` of a code turn (TASK-167).

    - It gives the messages that it removes to ``steps`` (TASK-116), so
      the transcript still shows the steps of the turn.
    - It keeps each user prompt of the current run (the turn prompt and
      the chat messages that the inbox adds) before the notice. The
      harness option ``keep_user_prompts`` keeps the prompts of every
      earlier turn too: a conversation of a code agent never ends, and
      its turn prompts hold up to 60,000 characters of events, so these
      prompts alone would soon pass the trigger. So the app sets the
      option to ``False`` and keeps only the prompts of the current run.
    - It removes the user prompts of the first request of the
      conversation. The harness keeps that request, but in a code agent
      it is the prompt of an old turn. It also removes the tool returns of
      that request: the reset removed their calls (TASK-207,
      ``clean_head``). The order is the same in each
      turn: current prompts, notice, kept messages (TASK-197). The
      notice is a system message. Pydantic AI puts the instructions after
      the leading system messages of the history, so a notice at the
      start would come before the instructions: each reset would then
      change the start of the system prompt and rewrite the cache of the
      instructions. The OpenRouter sticky routing key (a hash of the
      first system message and the first other message) would change
      too. The prompts first keep the instructions directly after the
      tool definitions.
    - The notice request has the run ID of the turn, so the transcript
      shows the reset marker in the turn.
    - ``compact_context(focus)`` (``with_focus``) puts the focus after the
      notice as a ``CurrentStatePart``. A later reset keeps it.
    - The automatic reset (with ``max_tokens``) does not run when the
      previous reset left more than ``RESET_SKIP_FRACTION`` of
      ``max_tokens``, until the history passes ``ceiling``. With no
      ``ceiling`` it always runs.
    """

    steps: CompactionSteps | None = None
    ceiling: int | None = None
    state: ResetState = field(default_factory=ResetState)

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.notice is default_reset_notice:
            self.notice = turn_notice
        if self.restate is None:
            self.restate = carry_focus

    def with_focus(self, focus: str) -> StepsResetCompaction:
        """A copy that puts ``focus`` after the notice (harness
        ``SupportsFocus``, used by ``CompactOnRequest``)."""
        return replace(self, restate=focus_restate(focus))

    async def compact(
        self, messages: list[ModelMessage], ctx: RunContext[None]
    ) -> list[ModelMessage]:
        compacted = await super().compact(messages, ctx)
        if compacted is messages:
            return messages
        compacted = _with_run_head(compacted, ctx.run_id)
        compacted = _keep_run_prompts(messages, compacted, ctx.run_id)
        self.state.left = _left(messages, compacted, self.tokenizer)
        if self.steps is not None:
            await self.steps.save(ctx, removed_steps(messages, compacted))
        return compacted

    async def before_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if self._skip(ctx, request_context):
            return request_context
        return await super().before_model_request(ctx, request_context)

    def _skip(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> bool:
        """``True`` when the automatic reset must not run now: the
        previous reset left most of the trigger, and the history is not
        above ``ceiling``."""
        left = self.state.left
        trigger = self.max_tokens
        if trigger is None or self.ceiling is None or left is None:
            return False
        if left <= trigger * RESET_SKIP_FRACTION:
            return False
        used = estimate_context_tokens(
            list(ctx.messages),
            self.tokenizer,
            model_request_parameters=request_context.model_request_parameters,
        )
        if used <= trigger or used > self.ceiling:
            return False
        if not self.state.logged:
            self.state.logged = True
            _LOG.warning(
                "the previous reset left %d of %d tokens: the next reset waits"
                " until the context passes %d tokens",
                left,
                trigger,
                self.ceiling,
            )
        return True


def _left(
    messages: Sequence[ModelMessage],
    compacted: Sequence[ModelMessage],
    tokenizer: Callable[[str], int] | None,
) -> int:
    """The estimated context in tokens after a reset of ``messages`` to
    ``compacted``: the anchored estimate before the reset, less the text
    that the reset removed (as ``ReportContextUsage`` measures it). The
    instructions and the tool definitions stay in the estimate."""
    before = estimate_context_tokens(messages, tokenizer)
    removed = estimate_token_count(messages, tokenizer) - estimate_token_count(
        compacted, tokenizer
    )
    return max(before - removed, 0)


def _notice_index(messages: Sequence[ModelMessage]) -> int | None:
    return next(
        (
            i
            for i, m in enumerate(messages)
            if isinstance(m, ModelRequest)
            and any(isinstance(p, ResetNoticePart) for p in m.parts)
        ),
        None,
    )


def _reply_id(part: ModelRequestPart) -> str | None:
    """The ID of the tool call that ``part`` answers, or ``None``. The
    rules are those of the harness ``is_provider_valid``."""
    if isinstance(part, ToolReturnPart) or (
        isinstance(part, RetryPromptPart) and part.tool_name is not None
    ):
        return part.tool_call_id
    return None


def clean_head(messages: Sequence[ModelMessage], end: int) -> list[ModelMessage]:
    """``messages`` with no broken tool pairing in the head
    ``messages[:end]`` (TASK-207).

    In the head, a tool return with no open call before it goes, and a
    tool call with no return in ``messages`` goes. A message with no other
    part goes too. The messages from ``end`` stay as they are. Pydantic AI
    removes the same tool returns before each model request, so the model
    gets the same request, and the prompt cache prefix stays the same. For
    a call with no return, Pydantic AI adds a result instead. The head
    holds no response in practice, so this difference has no effect."""
    answered = {
        call_id
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if (call_id := _reply_id(p)) is not None
    }
    open_calls: set[str] = set()
    head: list[ModelMessage] = []
    for message in messages[:end]:
        if isinstance(message, ModelResponse):
            parts = [
                p
                for p in message.parts
                if not isinstance(p, ToolCallPart) or p.tool_call_id in answered
            ]
            open_calls.update(
                p.tool_call_id for p in parts if isinstance(p, ToolCallPart)
            )
            if len(parts) == len(message.parts):
                head.append(message)
            elif parts:
                head.append(replace(message, parts=parts))
            continue
        kept: list[ModelRequestPart] = []
        for part in message.parts:
            call_id = _reply_id(part)
            if call_id is None:
                kept.append(part)
            elif call_id in open_calls:
                open_calls.discard(call_id)
                kept.append(part)
        if len(kept) == len(message.parts):
            head.append(message)
        elif kept:
            head.append(replace(message, parts=kept))
    return [*head, *messages[end:]]


def _with_run_head(
    compacted: list[ModelMessage], run_id: str | None
) -> list[ModelMessage]:
    """``compacted`` with no user prompt and no broken tool pairing before
    the notice, and with the run ID ``run_id`` on the notice request.

    The harness keeps the first request of the conversation that holds a
    user prompt before the notice, with all its parts. Its user prompts
    go: an old prompt is stale, and ``_keep_run_prompts`` adds a prompt of
    the current run again directly before the notice. Its tool returns go
    (``clean_head``): the reset removed their calls. Such a request comes
    from a turn that continued from a snapshot that ended with tool
    returns: Pydantic AI merges the turn prompt into that request. A tool
    return with no call breaks the tool pairing, and ``StepPersistence``
    then saves no complete snapshot (TASK-207). Its other parts (for
    example a system prompt or an instruction change) stay. With no
    ``run_id`` (outside an agent run), only ``clean_head`` applies."""
    at = _notice_index(compacted)
    if at is None:
        return compacted
    if run_id is None:
        return clean_head(compacted, at)
    head: list[ModelMessage] = []
    for message in compacted[:at]:
        if not isinstance(message, ModelRequest):
            head.append(message)
            continue
        parts = [p for p in message.parts if not is_user_part(p)]
        if parts:
            head.append(replace(message, parts=parts))
    notice = compacted[at]
    if notice.run_id is None:
        notice = replace(notice, run_id=run_id)
    return clean_head([*head, notice, *compacted[at + 1 :]], len(head))


def _keep_run_prompts(
    messages: Sequence[ModelMessage],
    compacted: list[ModelMessage],
    run_id: str | None,
) -> list[ModelMessage]:
    """``compacted`` with the user prompts of the run ``run_id`` that it
    lost, in one request directly before the reset notice (TASK-197)."""
    if run_id is None:
        return compacted
    kept = {
        id(part) for m in compacted if isinstance(m, ModelRequest) for part in m.parts
    }
    lost: list[ModelRequestPart] = []
    for index in user_turn_starts(messages):
        message = messages[index]
        if not isinstance(message, ModelRequest) or message.run_id != run_id:
            continue
        lost.extend(
            part
            for part in message.parts
            if is_user_part(part) and id(part) not in kept
        )
    if not lost:
        return compacted
    at = _notice_index(compacted)
    if at is None:
        return compacted
    return [*compacted[:at], ModelRequest(parts=lost, run_id=run_id), *compacted[at:]]


__all__ = [
    "RESET_SKIP_FRACTION",
    "STEPS_FILE",
    "TURN_PROMPT_NOTE",
    "CompactionSteps",
    "ResetState",
    "StepsResetCompaction",
    "append_line",
    "carry_focus",
    "clean_head",
    "focus_part",
    "focus_restate",
    "removed_steps",
    "turn_notice",
]
