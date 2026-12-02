"""The steps of a turn that a compaction removed from its history (TASK-116).

A compaction of the history during a turn replaces the older messages with
one compaction part: the provider compaction (``NativeCompaction``) or the
summary of ``SummarizingCompaction``. ``StepPersistence`` then saves the
compacted history, so the snapshot of the turn no longer holds the start of
the turn. Before this module, the transcript showed only a compaction marker
for these steps. A delegation (``delegate_task``, ``run_workflow``) in them
was hidden, but the meter still showed the calls of its helper agent.

``CompactionSteps`` reads each ``CompactionEndEvent`` of the run. The event
record holds the messages that the compaction summarized
(``CompactionRecord.summarized``). The capability keeps the messages of the
model run of the turn and appends them as one JSON line to the steps file
of the run: ``<run ID>/compacted-steps.jsonl`` in the history folder of the
tree, next to the snapshot. The file goes with its run: the tree prunes it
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

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent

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
        if not isinstance(event, CompactionEndEvent):
            return
        summarized = event.record.summarized
        if not summarized:
            return
        own = [m for m in summarized if m.run_id == ctx.run_id]
        if not own:
            return
        line = ModelMessagesTypeAdapter.dump_json(own)
        if line == self._last:
            return
        self._last = line
        await asyncio.to_thread(append_line, self.run_dir / STEPS_FILE, line)


__all__ = ["STEPS_FILE", "CompactionSteps", "append_line"]
