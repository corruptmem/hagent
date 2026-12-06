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
compaction. The transcript redacts them when it reads them.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    CompactionEndEvent,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelRequestPart,
)
from pydantic_ai_harness.compaction import (
    ResetCompaction,
    ResetNoticePart,
)
from pydantic_ai_harness.compaction._reset_compaction import is_reset_part
from pydantic_ai_harness.compaction._shared import is_user_part, user_turn_starts

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent, ModelMessage

# The steps file in the folder of a run of the history store.
STEPS_FILE = "compacted-steps.jsonl"
# The mode of the steps file: the app writes, every user reads (as the
# brain folder).
FILE_MODE = 0o644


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
    # The newest line: a compaction that Pydantic AI discarded and made
    # again summarizes the same messages, and the file keeps them once.
    _last: bytes | None = field(default=None, repr=False)

    async def on_event(self, ctx: RunContext[None], *, event: AgentStreamEvent) -> None:
        if isinstance(event, CompactionEndEvent) and event.record.summarized:
            await self.save(ctx, event.record.summarized)

    async def save(self, ctx: RunContext[None], summarized: list[ModelMessage]) -> None:
        """Append the messages of ``summarized`` that the model run of the
        turn made."""
        own = [m for m in summarized if m.run_id == ctx.run_id]
        if not own:
            return
        line = ModelMessagesTypeAdapter.dump_json(own)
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


@dataclass
class StepsResetCompaction(ResetCompaction[None]):
    """The harness ``ResetCompaction`` of a code turn (TASK-167).

    - It gives the messages that it removes to ``steps`` (TASK-116), so
      the transcript still shows the steps of the turn.
    - It keeps each user prompt of the current run (the turn prompt and
      the chat messages that the inbox adds) after the notice. The
      harness option ``keep_user_prompts`` keeps the prompts of every
      earlier turn too: a conversation of a code agent never ends, and
      its turn prompts hold up to 60,000 characters of events, so these
      prompts alone would soon pass the trigger. So the app sets the
      option to ``False`` and keeps only the prompts of the current run.
    """

    steps: CompactionSteps | None = None

    async def compact(
        self, messages: list[ModelMessage], ctx: RunContext[None]
    ) -> list[ModelMessage]:
        compacted = await super().compact(messages, ctx)
        if compacted is messages:
            return messages
        compacted = _keep_run_prompts(messages, compacted, ctx.run_id)
        if self.steps is not None:
            await self.steps.save(ctx, removed_steps(messages, compacted))
        return compacted


def _keep_run_prompts(
    messages: Sequence[ModelMessage],
    compacted: list[ModelMessage],
    run_id: str | None,
) -> list[ModelMessage]:
    """``compacted`` with the user prompts of the run ``run_id`` that it
    lost, in one request after the reset notice."""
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
    at = next(
        (
            i + 1
            for i, m in enumerate(compacted)
            if isinstance(m, ModelRequest)
            and any(isinstance(p, ResetNoticePart) for p in m.parts)
        ),
        None,
    )
    if at is None:
        return compacted
    return [*compacted[:at], ModelRequest(parts=lost, run_id=run_id), *compacted[at:]]


__all__ = [
    "STEPS_FILE",
    "CompactionSteps",
    "StepsResetCompaction",
    "append_line",
    "removed_steps",
]
