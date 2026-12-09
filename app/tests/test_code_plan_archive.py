"""TASK-170: the plan store with an archive of finished plan steps."""

from __future__ import annotations

import itertools
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hagent_app.code.goal import GoalFile, GoalState, operator_sha
from hagent_app.code.plan_archive import (
    ArchivePlanStore,
    archive_prompt,
    archive_text,
    archived_entries,
    turn_plan,
)
from hagent_app.repos import brain
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.planning import (
    InMemoryPlanStore,
    PlanItem,
    Planning,
    PlanStore,
    TaskStatus,
)
from pydantic_ai_harness.planning._capability import PlanReminderPart

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

AT = "2026-12-01T10:00:00+00:00"
AGENT = "agent-plan"
OPERATOR = "Keep the house warm."


def _plan(finished: int = 40, open_steps: int = 5) -> list[PlanItem]:
    """A plan of ``finished`` finished steps and ``open_steps`` open steps,
    with step texts of a realistic length."""
    items = [
        PlanItem(
            id=f"d{n:07d}",
            content=f"Finished step {n}: fit the heating model for room group "
            f"{n} and check one day of readings",
            status=TaskStatus.completed if n % 8 else TaskStatus.cancelled,
        )
        for n in range(finished)
    ]
    items += [
        PlanItem(
            id=f"o{n:07d}",
            content=f"Open step {n}: check a week of readings against the "
            f"fitted model for room group {n}",
            status=TaskStatus.in_progress if n == 0 else TaskStatus.pending,
        )
        for n in range(open_steps)
    ]
    return items


def _tree(tmp_path: Path, items: Sequence[PlanItem]) -> Path:
    brain.ensure(tmp_path)
    brain.write_plan(tmp_path, [i.model_dump(mode="json") for i in items])
    return tmp_path


async def _turn_store(tree: Path, turn: int = 7) -> ArchivePlanStore:
    store = await ArchivePlanStore.load(tree, AGENT)
    await store.archive(AT, turn)
    return store


async def test_the_start_of_a_turn_archives_the_finished_steps(
    tmp_path: Path,
) -> None:
    tree = _tree(tmp_path, _plan(finished=3, open_steps=2))
    store = await ArchivePlanStore.load(tree, AGENT)
    assert await store.archive(AT, 7) == 3
    assert [i.id for i in await store.get_items()] == ["o0000000", "o0000001"]
    assert await store.archived_count() == 3
    # Nothing is on disk before the save.
    assert brain.read_plan_archive(tree, AGENT) == []
    assert store.unsaved()
    await store.save(tree)
    assert not store.unsaved()
    assert [i["id"] for i in brain.read_plan(tree)] == ["o0000000", "o0000001"]
    entries = brain.read_plan_archive(tree, AGENT)
    assert [(e["id"], e["status"]) for e in entries] == [
        ("d0000000", "cancelled"),
        ("d0000001", "completed"),
        ("d0000002", "completed"),
    ]
    assert all(e["archived_at"] == AT and e["turn"] == 7 for e in entries)
    assert entries[1]["content"].startswith("Finished step 1")
    # The next turn reads the count from the archive.
    again = await _turn_store(tree, turn=8)
    assert await again.archived_count() == 3
    assert not again.unsaved()


async def test_a_stop_between_the_two_writes_makes_no_duplicate(
    tmp_path: Path,
) -> None:
    """The save appends the archive first. When the plan write is lost, the
    next turn archives the same steps again: the archive skips them."""
    tree = _tree(tmp_path, _plan(finished=2, open_steps=1))
    store = await _turn_store(tree)
    brain.append_plan_archive(tree, store._new)
    # plan.json still holds the finished steps.
    assert len(brain.read_plan(tree)) == 3
    again = await _turn_store(tree, turn=8)
    await again.save(tree)
    assert len(brain.read_plan_archive(tree, AGENT)) == 2
    assert len(brain.read_plan(tree)) == 1


async def test_an_open_step_is_restored_into_the_next_turn(tmp_path: Path) -> None:
    """An open step stays in the plan across the archive and the save, and
    a step that the turn reopens is not archived."""
    tree = _tree(tmp_path, _plan(finished=2, open_steps=2))
    store = await _turn_store(tree)
    # The turn completes a step and reopens it: no archive in the turn.
    await store.update_item("o0000001", status=TaskStatus.completed)
    await store.update_item("o0000001", status=TaskStatus.pending)
    await store.save(tree)
    nxt = await _turn_store(tree, turn=8)
    assert [(i.id, i.status) for i in await nxt.get_items()] == [
        ("o0000000", TaskStatus.in_progress),
        ("o0000001", TaskStatus.pending),
    ]


async def test_write_plan_brings_an_archived_step_back(tmp_path: Path) -> None:
    """``write_plan`` with the ID and the content of an archived step brings
    it back: it is open again and no longer counts as archived."""
    tree = _tree(tmp_path, _plan(finished=2, open_steps=1))
    store = await _turn_store(tree)
    await store.save(tree)
    content = brain.read_plan_archive(tree, AGENT)[1]["content"]
    back = PlanItem(id="d0000001", content=content)
    await store.set_items([*await store.get_items(), back])
    assert await store.archived_count() == 1
    await store.save(tree)
    nxt = await _turn_store(tree, turn=8)
    assert [i.id for i in await nxt.get_items()] == ["o0000000", "d0000001"]
    assert brain.read_plan_archive(tree, AGENT)[-1] == {
        "id": "d0000001",
        "content": content,
        "restored": True,
        "archived_at": AT,
        "turn": 7,
    }
    # A second finish of the step is a new archive entry.
    await nxt.update_item("d0000001", status=TaskStatus.completed)
    await nxt.save(tree)
    last = await _turn_store(tree, turn=9)
    await last.save(tree)
    entries = brain.read_plan_archive(tree, AGENT)
    assert [(e["id"], e.get("status"), e["turn"]) for e in entries][-1] == (
        "d0000001",
        "completed",
        9,
    )


async def _write_plan(tree: Path, turn: int, *items: PlanItem) -> ArchivePlanStore:
    """One turn: archive, ``write_plan`` with the open steps and ``items``,
    and the save."""
    store = await _turn_store(tree, turn=turn)
    await store.set_items([*await store.get_items(), *items])
    await store.save(tree)
    return store


async def test_a_reused_step_id_hides_no_archived_step(tmp_path: Path) -> None:
    """The model gives its own step IDs. A new step with the ID of an
    archived step and other content is a new step: no restore entry, and
    the archived step still counts and shows in the route list."""
    tree = _tree(tmp_path, [PlanItem(id="1", content="Old step", status="completed")])
    await _write_plan(tree, 7)
    store = await _write_plan(tree, 8, PlanItem(id="1", content="New unrelated step"))
    assert await store.archived_count() == 1
    entries = brain.read_plan_archive(tree, AGENT)
    assert [e.get("restored") for e in entries] == [None]
    assert list(archived_entries(entries)) == [("1", "Old step")]


async def test_a_reused_step_id_loses_no_finished_step(tmp_path: Path) -> None:
    """A step with the ID of an archived step, other content and the same
    status (here written as completed at once) gets its own archive entry
    at the next turn."""
    tree = _tree(tmp_path, [PlanItem(id="1", content="Old step", status="completed")])
    await _write_plan(tree, 7)
    third = PlanItem(id="1", content="Third step done at once", status="completed")
    await _write_plan(tree, 8, third)
    last = await _turn_store(tree, turn=9)
    await last.save(tree)
    assert brain.read_plan(tree) == []
    assert await last.archived_count() == 2
    assert list(archived_entries(brain.read_plan_archive(tree, AGENT))) == [
        ("1", "Old step"),
        ("1", "Third step done at once"),
    ]


async def test_a_lost_restore_entry_is_written_at_the_next_load(
    tmp_path: Path,
) -> None:
    """A stop of the app after the plan write and before the restore entry
    leaves an archived step open in plan.json. The next load writes the
    restore entry, so a second finish gets a new archive entry."""
    tree = _tree(tmp_path, [PlanItem(id="x", content="Fit", status="completed")])
    await _write_plan(tree, 7)
    # write_plan brought the step back; the restore entry is lost.
    brain.write_plan(tree, [{"id": "x", "content": "Fit", "status": "pending"}])
    store = await _turn_store(tree, turn=8)
    assert store.unsaved()
    await store.update_item("x", status=TaskStatus.completed)
    await store.save(tree)
    nxt = await _turn_store(tree, turn=9)
    await nxt.save(tree)
    entries = brain.read_plan_archive(tree, AGENT)
    assert [(e.get("restored"), e["turn"]) for e in entries] == [
        (None, 7),
        (True, 8),
        (None, 9),
    ]
    # A restore entry of an older format (no content) names the newest
    # archive entry of its ID.
    assert archived_entries([*entries, {"id": "x", "restored": True}]) == {}


def _now() -> datetime:
    from datetime import UTC, datetime  # noqa: PLC0415 - local test clock

    return datetime(2026, 12, 1, 10, tzinfo=UTC)


async def _goal(tree: Path, plan: PlanStore) -> GoalState:
    goal = GoalFile(text="Warm", operator_sha=operator_sha(OPERATOR))
    brain.write_goal(tree, goal.model_dump(mode="json"))
    return await GoalState.start(
        tree, OPERATOR, 7, _now, stall_turns=3, plan=plan, operator_link=None
    )


async def test_the_goal_sees_the_progress_of_the_turn(tmp_path: Path) -> None:
    """The archive does not change milestone progress: a step that was
    completed before the turn is no progress, a step that the turn
    completes is."""
    tree = _tree(tmp_path, _plan(finished=2, open_steps=2))
    store = await _turn_store(tree)
    goal = await _goal(tree, store)
    assert [i.id for i in goal.plan_before][:2] == ["d0000000", "d0000001"]
    assert not await goal.progress()
    await store.update_item("o0000001", status=TaskStatus.completed)
    assert await goal.progress()
    assert [i.id for i in await turn_plan(store)][:2] == ["d0000000", "d0000001"]
    plain = InMemoryPlanStore()
    await plain.set_items(_plan(finished=1, open_steps=1))
    assert len(await turn_plan(plain)) == 2


async def test_the_prompt_line_counts_the_archived_steps(tmp_path: Path) -> None:
    assert archive_text(0) == ""
    assert await archive_prompt(None) == ""
    tree = _tree(tmp_path, _plan(finished=40, open_steps=5))
    store = await _turn_store(tree)
    text = await archive_prompt(store)
    assert text == "\n\n" + archive_text(40)
    assert "40 finished plan steps" in text
    assert brain.PLAN_ARCHIVE_FILE in text


# ------------------------------------------------ the text the model sees


def _model(
    calls: list[ToolCallPart], seen: list[list[ModelMessage]]
) -> Callable[[list[ModelMessage], AgentInfo], ModelResponse]:
    """A model that makes ``calls`` one at a time, then answers. Each
    request goes to ``seen``."""
    left = list(calls)

    def handle(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        seen.append(list(messages))
        if left:
            return ModelResponse(parts=[left.pop(0)])
        return ModelResponse(parts=[TextPart("done")])

    return handle


def _update(task_id: str, status: str = "completed") -> ToolCallPart:
    return ToolCallPart("update_task_status", {"task_id": task_id, "status": status})


async def _sizes(store: PlanStore) -> tuple[int, int]:
    """The size of the plan reminder at the start of a run and of the result
    of one status update, as the harness ``Planning`` capability makes
    them."""
    seen: list[list[ModelMessage]] = []
    agent = Agent(
        FunctionModel(_model([_update("o0000000")], seen)),
        capabilities=[Planning(store=store)],
    )
    run = await agent.run("go")
    parts = [p for m in run.all_messages() for p in m.parts]
    reminder = next(p for p in parts if isinstance(p, PlanReminderPart))
    result = next(p for p in parts if isinstance(p, ToolReturnPart))
    return len(reminder.content), len(result.model_response_str())


async def test_the_reminder_and_a_status_update_are_short(tmp_path: Path) -> None:
    """Acceptance: a plan of 40 finished and 5 open steps. Without the
    archive, the harness shows all 45 steps."""
    plain = InMemoryPlanStore()
    await plain.set_items(_plan())
    before = await _sizes(plain)
    after = await _sizes(await _turn_store(_tree(tmp_path, _plan())))
    assert min(before) > 4000
    assert max(after) < 1500


def _dump(messages: Sequence[ModelMessage]) -> list[object]:
    data = json.loads(ModelMessagesTypeAdapter.dump_json(list(messages)))
    assert isinstance(data, list)
    for message in data:
        # The time of a request is not part of the cached prefix.
        message.pop("timestamp", None)
        for part in message.get("parts", []):
            part.pop("timestamp", None)
    return data


async def test_the_archive_rewrites_no_history(tmp_path: Path) -> None:
    """Cache stability: each model request of two turns starts with the
    exact messages of the request before it. The archive at the start of
    the second turn adds a new, short plan reminder. It changes no earlier
    message."""
    tree = _tree(tmp_path, _plan(finished=40, open_steps=5))
    seen: list[list[ModelMessage]] = []
    first = await ArchivePlanStore.load(tree, AGENT)
    agent = Agent(
        FunctionModel(_model([_update("o0000000"), _update("o0000001")], seen)),
        capabilities=[Planning(store=first)],
    )
    run = await agent.run("turn one")
    await first.save(tree)
    second = await _turn_store(tree, turn=8)
    assert await second.archived_count() == 42
    agent = Agent(
        FunctionModel(_model([_update("o0000002")], seen)),
        capabilities=[Planning(store=second)],
    )
    two = await agent.run("turn two", message_history=run.all_messages())
    assert len(seen) == 5
    for earlier, later in itertools.pairwise(seen):
        assert _dump(later)[: len(earlier)] == _dump(earlier)
    # The second turn shows the plan again, without the finished steps.
    reminders = [
        p.content
        for p in two.new_messages()[0].parts
        if isinstance(p, PlanReminderPart)
    ]
    assert len(reminders) == 1
    assert "Finished step" not in reminders[0]
    assert "Open step 2" in reminders[0]


# ---------------------------------------------- TASK-177: warning, rotation


def _finish(tree: Path, step_id: str) -> None:
    """Mark the step ``step_id`` of ``plan.json`` completed."""
    items = brain.read_plan(tree)
    for item in items:
        if item["id"] == step_id:
            item["status"] = "completed"
    brain.write_plan(tree, items)


def test_a_refused_plan_archive_logs_a_warning_with_the_agent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC1: a plan archive that the rules refuse gives a warning with the
    agent ID, not a silent empty list. A missing file gives no warning."""
    brain.ensure(tmp_path)
    with caplog.at_level(logging.WARNING, logger=brain.__name__):
        assert brain.read_plan_archive(tmp_path, AGENT) == []
    assert caplog.records == []
    (tmp_path / brain.PLAN_ARCHIVE_FILE).symlink_to(tmp_path / "elsewhere.jsonl")
    with caplog.at_level(logging.WARNING, logger=brain.__name__):
        assert brain.read_plan_archive(tmp_path, AGENT) == []
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert AGENT in caplog.text
    assert "symlink" in caplog.text


def test_a_plan_archive_above_the_read_limit_logs_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain.ensure(tmp_path)
    brain.append_plan_archive(tmp_path, [{"id": "1", "content": "x" * 100}])
    monkeypatch.setattr(brain, "MAX_FILE_BYTES", 50)
    with caplog.at_level(logging.WARNING, logger=brain.__name__):
        assert brain.read_plan_archive(tmp_path, AGENT) == []
    assert AGENT in caplog.text
    assert "too_large" in caplog.text


async def test_the_plan_archive_rotates_past_its_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2 and AC3: past the size limit, the next append moves the archive
    to the rotated file and starts a new file. The reads take both files,
    so the count, the duplicate check and the list stay correct. A second
    rotation drops the oldest entries."""
    # One byte: each append to a file that is not empty rotates it.
    monkeypatch.setattr(brain, "PLAN_ARCHIVE_ROTATE_BYTES", 1)
    tree = _tree(tmp_path, _plan(finished=3, open_steps=3))
    await (await _turn_store(tree, turn=7)).save(tree)
    assert not (tree / brain.PLAN_ARCHIVE_ROTATED).exists()

    _finish(tree, "o0000000")
    store = await _turn_store(tree, turn=8)
    await store.save(tree)
    rotated = brain._read_lines(tree, brain.PLAN_ARCHIVE_ROTATED)
    current = brain._read_lines(tree, brain.PLAN_ARCHIVE_FILE)
    assert [e["turn"] for e in rotated] == [7, 7, 7]
    assert [(e["id"], e["turn"]) for e in current] == [("o0000000", 8)]
    entries = brain.read_plan_archive(tree, AGENT)
    assert [e["id"] for e in entries] == [
        "d0000000",
        "d0000001",
        "d0000002",
        "o0000000",
    ]
    assert await (await ArchivePlanStore.load(tree, AGENT)).archived_count() == 4

    # The duplicate check: a stop before the plan write left the finished
    # step in plan.json. The next turn adds no entry.
    _finish(tree, "o0000000")
    items = brain.read_plan(tree)
    items.insert(
        0, {"id": "o0000000", "content": current[0]["content"], "status": "completed"}
    )
    brain.write_plan(tree, items)
    again = await _turn_store(tree, turn=9)
    assert not again.unsaved()

    # A second rotation replaces the rotated file: the entries of turn 7
    # leave the files that the app reads (git history keeps them).
    _finish(tree, "o0000001")
    await (await _turn_store(tree, turn=10)).save(tree)
    entries = brain.read_plan_archive(tree, AGENT)
    assert [(e["id"], e["turn"]) for e in entries] == [
        ("o0000000", 8),
        ("o0000001", 10),
    ]
    assert await (await ArchivePlanStore.load(tree, AGENT)).archived_count() == 2
