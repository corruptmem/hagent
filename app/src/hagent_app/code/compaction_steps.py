"""The steps of a turn that a compaction removed from its history (TASK-116).

A compaction of the history during a turn replaces the older messages with
one compaction part: the provider compaction (``NativeCompaction``) or the
summary of ``SummarizingCompaction``. ``StepPersistence`` then saves the
compacted history, so the snapshot of the turn no longer holds the start of
the turn. Before this module, the transcript showed only a compaction marker
for these steps. A delegation (``delegate_task``, ``run_workflow``) in them
was hidden, but the meter still showed the calls of its helper agent.

Two paths compact a turn, and each gives the summarized messages:

- The provider compaction sends a ``CompactionEndEvent``. Its record holds
  the summarized messages (``CompactionRecord.summarized``).
  ``CompactionSteps.on_event`` reads it.
- ``TieredCompaction`` changes the history in its own model request hook
  and sends no event. Its summary tier is ``StepsSummarizingCompaction``:
  a ``SummarizingCompaction`` that gives the messages that it summarizes
  to ``CompactionSteps.save``. ``ClearToolResults`` runs before the
  summary tier. So the steps of this path can hold a cleared tool result
  or cleared tool arguments, but each tool call still shows.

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
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CompactionEndEvent, ModelMessagesTypeAdapter
from pydantic_ai_harness.compaction import SummarizingCompaction

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent, ModelMessage
    from pydantic_ai_harness.compaction._summary import WrittenSummary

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


@dataclass
class StepsSummarizingCompaction(SummarizingCompaction[None]):
    """A ``SummarizingCompaction`` that gives the messages that it
    summarizes to ``steps``, after the summary model wrote the summary."""

    steps: CompactionSteps | None = None

    async def _summarize(
        self,
        messages: list[ModelMessage],
        ctx: RunContext[None],
        *,
        previous_summary: str | None = None,
    ) -> WrittenSummary | str:
        written = await super()._summarize(
            messages, ctx, previous_summary=previous_summary
        )
        if self.steps is not None:
            await self.steps.save(ctx, messages)
        return written


__all__ = [
    "STEPS_FILE",
    "CompactionSteps",
    "StepsSummarizingCompaction",
    "append_line",
]
