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
model run of the turn and stores them as one repository event
(``compaction_steps``, table ``code_repo_events``), in the JSON form of the
snapshot. The transcript builds their parts and puts them before the parts
of the snapshot (``transcript.with_steps``).

The event stores the full messages, as the snapshot did before the
compaction. The transcript redacts them when it reads them.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CompactionEndEvent, ModelMessagesTypeAdapter

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.messages import AgentStreamEvent

# The repository event of the steps of one compaction.
EVENT = "compaction_steps"

type Record = Callable[[list[Any]], Awaitable[None]]


@dataclass
class CompactionSteps(AbstractCapability[None]):
    """Store the steps of the turn that each compaction of the run removed.
    ``record`` stores the messages of one compaction, in JSON form."""

    record: Record

    async def on_event(self, ctx: RunContext[None], *, event: AgentStreamEvent) -> None:
        if not isinstance(event, CompactionEndEvent):
            return
        summarized = event.record.summarized
        if not summarized:
            return
        own = [m for m in summarized if m.run_id == ctx.run_id]
        if own:
            await self.record(json.loads(ModelMessagesTypeAdapter.dump_json(own)))


__all__ = ["EVENT", "CompactionSteps"]
