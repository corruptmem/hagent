"""The plan store of a code agent, with an archive of finished plan steps
(TASK-170).

Terms:

- **Plan step**: one item of the plan of the harness ``Planning``
  capability. The goal tools call it a milestone.
- **Finished plan step**: a plan step with the status ``completed`` or
  ``cancelled``.
- **Plan archive**: the brain file ``.hagent/plan-archive.jsonl``. One JSON
  line for each finished plan step that a turn moved out of the plan, with
  the time (``archived_at``) and the turn ID (``turn``).
- **Step key**: the ID and the content of a step. The store and the plan
  route identify an archived step by its step key, not by its ID only. The
  model can give its own step IDs, and short IDs such as ``"1"`` recur in
  later plans. A new step with the ID of an archived step and other content
  is a new step: it does not hide the archived step.
- **Restore entry**: a line ``{"id": ..., "content": ..., "restored":
  true}`` of the plan archive. ``write_plan`` can bring an archived step
  back to the plan with its ID and content. The save then appends a restore
  entry: the step is no longer archived, and its next finish gets a new
  archive entry. A restore entry without ``content`` applies to the newest
  archive entry of its ID.

The harness renders the whole plan in each plan tool result and in each
plan reminder, and it has no option to leave out finished steps. Without an
archive, the finished steps of all earlier turns stay in the plan and in
each of these texts.

At the start of a turn, ``ArchivePlanStore.archive`` moves the finished
steps to a list of new archive entries. The model then sees only the open
steps, and the steps that the current turn finishes. The store does not
archive during a turn: the goal measures milestone progress from the plan
steps of the turn (``goal.milestone_progress``), and the trajectory judge
looks for the work of a step that the turn completed.

``ArchivePlanStore.save`` appends the new archive entries first and then
writes ``plan.json``. A stop of the app between the two writes leaves the
finished steps in ``plan.json`` too. The next turn archives them again, but
a step whose newest archive entry has the same step key and status gets
no new entry. So the archive gets no duplicate entry.

A stop of the app after a ``plan.json`` write and before its restore entry
leaves an archived step open in ``plan.json``. ``load`` finds this step and
queues its restore entry, so a later finish gets a new archive entry.

Choice: the count of archived steps goes in the turn prompt
(``archive_text``), not into the plan as a fake plan step. A fake step would
go into ``plan.json``, into the plan views and into the progress count of
the harness, and the model could change or remove it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic_ai_harness.planning import (
    InMemoryPlanStore,
    PlanItem,
    PlanStore,
    TaskStatus,
)

from hagent_app.repos import brain

FINISHED: frozenset[TaskStatus] = frozenset(
    {TaskStatus.completed, TaskStatus.cancelled}
)


type StepKey = tuple[str, str]


def step_key(entry: Mapping[str, Any]) -> StepKey:
    """The step key (ID and content) of a plan step or an archive entry."""
    return str(entry.get("id", "")), str(entry.get("content", ""))


def archived_entries(
    entries: Iterable[Mapping[str, Any]],
) -> dict[StepKey, Mapping[str, Any]]:
    """The newest archive entry of each archived step, oldest first. A
    restore entry removes the step that it names. A restore entry without
    ``content`` removes the newest archived step with its ID."""
    steps: dict[StepKey, Mapping[str, Any]] = {}
    for entry in entries:
        key = step_key(entry)
        if entry.get("restored") is True:
            if "content" not in entry:
                key = next((k for k in reversed(steps) if k[0] == key[0]), key)
            steps.pop(key, None)
        else:
            # Pop first, so that the order stays oldest first.
            steps.pop(key, None)
            steps[key] = entry
    return steps


def plan_items(data: Sequence[Mapping[str, Any]]) -> list[PlanItem]:
    """The steps of a plan file. A step that is not valid is skipped."""
    items: list[PlanItem] = []
    for entry in data:
        try:
            items.append(PlanItem.model_validate(entry))
        except ValueError:
            continue
    return items


class ArchivePlanStore(InMemoryPlanStore):
    """The harness in-memory plan store, with the plan archive of the agent.

    The store knows, for each step key, the status of its newest archive
    entry, unless a newer restore entry follows it."""

    def __init__(self) -> None:
        super().__init__()
        # The step key and the status of each archived step.
        self._archived: dict[StepKey, str] = {}
        self._new: list[dict[str, Any]] = []
        # Restore entries that a stop of the app lost (see ``load``).
        self._restores: list[dict[str, Any]] = []
        # The steps that ``archive`` moved out in this turn, for the goal.
        self._moved: list[PlanItem] = []
        self._at: str | None = None
        self._turn: int | None = None

    @classmethod
    async def load(cls, tree: Path, agent_id: str) -> ArchivePlanStore:
        """The plan of ``tree``: the steps of ``plan.json``, and the state
        of the plan archive. ``agent_id`` goes in the warning of a failed
        archive read."""
        data, archived = await asyncio.to_thread(
            lambda: (
                brain.read_plan(tree),
                brain.read_plan_archive(tree, agent_id),
            )
        )
        store = cls()
        items = plan_items(data)
        await store.set_items(items)
        store._archived = {
            key: str(entry.get("status", ""))
            for key, entry in archived_entries(archived).items()
        }
        # An archived step that is open in plan.json lost its restore entry
        # in a stop of the app. Queue the entry and forget the step.
        for item in items:
            key = step_key(item.model_dump(mode="json"))
            if item.status not in FINISHED and key in store._archived:
                del store._archived[key]
                store._restores.append(_restore(key))
        return store

    def _entry(self, data: dict[str, Any]) -> dict[str, Any]:
        if self._at is not None:
            data["archived_at"] = self._at
        if self._turn is not None:
            data["turn"] = self._turn
        return data

    async def archive(self, at: str, turn: int) -> int:
        """Move the finished steps out of the plan to new archive entries,
        at the time ``at`` in the turn ``turn``. Return the count of moved
        steps. A step whose newest archive entry has the same status gets no
        new entry: a stop of the app before the plan write left it in the
        plan."""
        self._at, self._turn = at, turn
        items = await self.get_items()
        keep = [i for i in items if i.status not in FINISHED]
        moved = [i for i in items if i.status in FINISHED]
        if not moved:
            return 0
        for item in moved:
            data = item.model_dump(mode="json")
            key = step_key(data)
            if self._archived.get(key) != item.status.value:
                self._new.append(self._entry(data))
                self._archived[key] = item.status.value
        self._moved.extend(moved)
        await self.set_items(keep)
        return len(moved)

    async def archived_count(self) -> int:
        """The count of archived steps that are not in the plan now. A step
        that ``write_plan`` brought back to the plan does not count."""
        live = {(i.id, i.content) for i in await self.get_items()}
        return len(self._archived.keys() - live)

    async def turn_items(self) -> list[PlanItem]:
        """The steps of the plan and the steps that ``archive`` moved out in
        this turn: the plan of the turn as it was before the archive."""
        return [*(i.model_copy() for i in self._moved), *await self.get_items()]

    def unsaved(self) -> bool:
        """True when the store has archive entries that ``save`` did not
        write."""
        return bool(self._new or self._restores)

    async def save(self, tree: Path) -> list[dict[str, Any]]:
        """Write the plan: append the new archive entries, write
        ``plan.json``, then append a restore entry for each archived step
        that is open in the plan again. Return the steps of ``plan.json``,
        as JSON data. The writes run in a thread. Raise ``TreeError`` or
        ``OSError``.

        The order keeps the files consistent after a stop of the app
        between two writes: the next turn archives a finished step again
        with no duplicate, and the next save writes a lost restore entry."""
        items = await self.get_items()
        data = [i.model_dump(mode="json") for i in items]
        new, self._new = self._new, []
        if new:
            await asyncio.to_thread(brain.append_plan_archive, tree, new)
        await asyncio.to_thread(brain.write_plan, tree, data)
        back = [
            (i.id, i.content)
            for i in items
            if (i.id, i.content) in self._archived and i.status not in FINISHED
        ]
        entries, self._restores = (
            [
                *map(self._entry, self._restores),
                *(self._entry(_restore(k)) for k in back),
            ],
            [],
        )
        if entries:
            await asyncio.to_thread(brain.append_plan_archive, tree, entries)
            for key in back:
                del self._archived[key]
        return data


def _restore(key: StepKey) -> dict[str, Any]:
    """The restore entry of the step with the step key ``key``."""
    return {"id": key[0], "content": key[1], "restored": True}


async def plan_data(plan: PlanStore | None) -> list[dict[str, Any]]:
    """The steps of a plan as JSON data, to see if a turn changed it."""
    if plan is None:
        return []
    return [i.model_dump(mode="json") for i in await plan.get_items()]


def archive_text(count: int) -> str:
    """The prompt line on the plan archive, or ``""`` with no archived
    step."""
    if count <= 0:
        return ""
    return (
        f"Plan archive: {count} finished plan steps are in "
        f"`{brain.PLAN_ARCHIVE_FILE}` (older steps: "
        f"`{brain.PLAN_ARCHIVE_ROTATED}`), not in your plan."
    )


async def archive_prompt(plan: ArchivePlanStore | None) -> str:
    """The prompt part on the plan archive: a blank line and
    ``archive_text``, or ``""``."""
    text = "" if plan is None else archive_text(await plan.archived_count())
    return f"\n\n{text}" if text else ""


async def turn_plan(plan: PlanStore) -> list[PlanItem]:
    """The steps of the plan of the turn, with the finished steps that the
    start of the turn archived."""
    if isinstance(plan, ArchivePlanStore):
        return await plan.turn_items()
    return await plan.get_items()


__all__ = [
    "FINISHED",
    "ArchivePlanStore",
    "StepKey",
    "archive_prompt",
    "archive_text",
    "archived_entries",
    "plan_data",
    "plan_items",
    "step_key",
    "turn_plan",
]
