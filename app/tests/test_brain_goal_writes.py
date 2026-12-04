"""Goal and plan writes against concurrent brain operations (TASK-148).

The live app logged two failed goal writes: the temporary file of the write
was gone before its rename. Each read of the goal or the plan file, and
each write, removed every temporary file of its pattern, so it also removed
the live temporary file of a write in progress. The tests prove:

- AC2: a read or a second write during a write loses and fails no write,
  and the brain commit never holds a temporary file.
- AC3: a write retries when its temporary file is gone; a failed goal write
  reaches the agent and the operator.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code.goal import (
    WRITE_FAILED_EVENT,
    CriterionInput,
    GoalFile,
    GoalOperator,
    GoalState,
    operator_sha,
)
from hagent_app.code.transcript import refusal_notes
from hagent_app.repos import brain
from pydantic_ai.exceptions import ModelRetry

# The fixture of the file tool tests: pytest finds it by this name.
from test_code_files import (
    Rig,
    rig,  # noqa: F401
)

OPERATOR = "Keep the rooms warm."
_REPLACE = Path.replace


def _now() -> datetime:
    return datetime(2026, 12, 4, tzinfo=UTC)


def _tree(tmp_path: Path) -> Path:
    (tmp_path / brain.BRAIN_DIR).mkdir()
    return tmp_path


def _temps(tree: Path) -> list[str]:
    folder = tree / brain.BRAIN_DIR
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


@pytest.fixture
def before_rename(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[Callable[[], None]]]:
    """Hooks that run once each, in order, between the temporary file write
    and the rename of the next brain writes."""
    hooks: list[Callable[[], None]] = []

    def replace(self: Path, target: Any) -> Path:
        if hooks and self.name.endswith(".tmp"):
            hooks.pop(0)()
        return _REPLACE(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    yield hooks


def test_a_read_during_a_goal_write_keeps_its_temp_file(
    tmp_path: Path, before_rename: list[Callable[[], None]]
) -> None:
    """The live race: the goal API read (``read_goal`` and ``read_plan``)
    runs while the turn writes the goal file. The old read removed the
    temporary file, and the rename failed with FileNotFoundError."""
    tree = _tree(tmp_path)
    seen: list[list[str]] = []

    def read() -> None:
        brain.read_goal(tree)
        brain.read_plan(tree)
        seen.append(_temps(tree))

    before_rename.append(read)
    brain.write_goal(tree, {"text": "Warm"})
    assert len(seen[0]) == 1  # the read left the live temporary file
    assert brain.read_goal(tree) == {"text": "Warm"}
    assert _temps(tree) == []


def test_a_second_writer_waits_for_the_first(
    tmp_path: Path, before_rename: list[Callable[[], None]]
) -> None:
    """A second goal write that starts during a write waits for it. It does
    not remove the live temporary file of the first write."""
    tree = _tree(tmp_path)
    errors: list[BaseException] = []

    def second() -> None:
        try:
            brain.write_goal(tree, {"text": "second"})
        except BaseException as err:
            errors.append(err)

    thread = threading.Thread(target=second)

    def start_second() -> None:
        thread.start()
        # Without the write lock, the second write removes the temporary
        # file of the first one in this time.
        thread.join(0.3)
        assert thread.is_alive()

    before_rename.append(start_second)
    brain.write_goal(tree, {"text": "first"})
    thread.join(5)
    assert not thread.is_alive()
    assert errors == []
    assert brain.read_goal(tree) == {"text": "second"}
    assert _temps(tree) == []


def test_a_write_retries_when_its_temp_file_is_gone(
    tmp_path: Path, before_rename: list[Callable[[], None]]
) -> None:
    tree = _tree(tmp_path)

    def remove() -> None:
        for name in _temps(tree):
            (tree / brain.BRAIN_DIR / name).unlink()

    before_rename.append(remove)
    brain.write_goal(tree, {"text": "Warm"})
    assert brain.read_goal(tree) == {"text": "Warm"}


def test_a_write_fails_after_the_last_try(
    tmp_path: Path, before_rename: list[Callable[[], None]]
) -> None:
    tree = _tree(tmp_path)

    def remove() -> None:
        for name in _temps(tree):
            (tree / brain.BRAIN_DIR / name).unlink()

    before_rename.extend([remove] * brain.WRITE_TRIES)
    with pytest.raises(FileNotFoundError):
        brain.write_goal(tree, {"text": "Warm"})
    assert before_rename == []
    assert brain.read_goal(tree) is None


def test_a_read_keeps_a_stale_temp_file_and_a_write_removes_it(
    tmp_path: Path,
) -> None:
    """A read never removes a temporary file: it cannot know if a write is
    in progress. The next write of the same file removes the rest of a
    stopped write, under the write lock."""
    tree = _tree(tmp_path)
    folder = tree / brain.BRAIN_DIR
    (folder / ".goal-dead.tmp").write_text("{}")
    (folder / ".plan-dead.tmp").write_text("[]")
    brain.read_goal(tree)
    brain.read_plan(tree)
    assert _temps(tree) == [".goal-dead.tmp", ".plan-dead.tmp"]
    brain.write_goal(tree, {"text": "Warm"})
    assert _temps(tree) == [".plan-dead.tmp"]
    brain.write_plan(tree, [])
    assert _temps(tree) == []


def test_the_brain_commit_skips_the_temp_files(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    folder = tree / brain.BRAIN_DIR
    brain.write_goal(tree, {"text": "Warm"})
    (folder / ".goal-live.tmp").write_text("{}")
    (folder / ".plan-live.tmp").write_text("[]")
    (folder / "history").mkdir()
    (folder / "history" / ".goal-x.tmp").write_text("kept")
    found = brain.files(tree)
    assert sorted(found.found) == [brain.GOAL_FILE, ".hagent/history/.goal-x.tmp"]
    assert found.skipped == []
    assert brain.is_temp(".hagent/.goal-1234.tmp")
    assert not brain.is_temp(".hagent/history/.goal-1234.tmp")
    assert not brain.is_temp(brain.GOAL_FILE)


# ---------------------------------------------------------------- the goal


class Link:
    """A fake link to the operator that records the write reports."""

    def __init__(self) -> None:
        self.reports: list[str] = []

    async def _count(self) -> int:
        return 0

    async def _ask(self, _question: str) -> str | None:
        return None

    async def _withdraw(self, _request_id: str) -> None:
        return None

    async def _report(self, error: str) -> None:
        self.reports.append(error)

    def link(self) -> GoalOperator:
        return GoalOperator(self._count, self._ask, self._withdraw, self._report)


def _fail_writes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def write_goal(_tree: Path, _data: Any) -> None:
        calls.append(1)
        msg = "the temporary file is gone"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(brain, "write_goal", write_goal)
    return calls


async def _state(tree: Path, link: Link, operator: str = OPERATOR) -> GoalState:
    return await GoalState.start(
        tree, operator, 1, _now, stall_turns=3, operator_link=link.link()
    )


def _seed(tree: Path) -> None:
    goal = GoalFile(text="Warm", operator_sha=operator_sha(OPERATOR))
    brain.write_goal(tree, goal.model_dump(mode="json"))


async def test_a_failed_reset_write_reaches_the_agent_and_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live case: new operator instructions mark the goal stale at the
    turn start, and that write fails."""
    tree = _tree(tmp_path)
    _seed(tree)
    calls = _fail_writes(monkeypatch)
    link = Link()
    state = await _state(tree, link, "Keep the rooms warm and dry.")
    assert calls
    assert state.goal is not None
    assert state.goal.status == "stale"
    assert state.write_error is not None
    assert "could not write the goal file" in state.prompt_text()
    assert link.reports == [state.write_error]


async def test_a_failed_tool_write_tells_the_agent_and_reports_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _tree(tmp_path)
    _seed(tree)
    link = Link()
    state = await _state(tree, link, "Keep the rooms warm and dry.")
    assert state.write_error is None
    _fail_writes(monkeypatch)
    criteria = [CriterionInput(text="Warm", cites="Keep the rooms warm")]
    text = await state.set_goal("Warm and dry", criteria, "new instructions")
    assert text.startswith("The app could not write the goal file")
    assert "FileNotFoundError" in text
    again = await state.set_goal("Warm and dry", criteria, "try again")
    assert again.startswith("The app could not write the goal file")
    assert len(link.reports) == 1
    with pytest.raises(ModelRetry, match="could not write the goal file"):
        await state.write_file(
            "write_file",
            {"content": json.dumps(state.goal.model_dump(mode="json"))}
            if state.goal is not None
            else {},
        )


async def test_a_good_write_clears_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _tree(tmp_path)
    _seed(tree)
    link = Link()
    state = await _state(tree, link, "Keep the rooms warm and dry.")
    real = brain.write_goal
    _fail_writes(monkeypatch)
    assert not await state.save()
    monkeypatch.setattr(brain, "write_goal", real)
    assert await state.save()
    assert state.write_error is None
    assert "could not write" not in state.prompt_text()


async def test_parallel_goal_tools_write_the_newest_goal(tmp_path: Path) -> None:
    """The goal tools can run in parallel in one model step. The saves of
    a turn are serialised, so the file holds the newest goal."""
    tree = _tree(tmp_path)
    _seed(tree)
    state = await _state(tree, Link(), "Keep the rooms warm and dry.")
    criteria = [CriterionInput(text="Warm", cites="Keep the rooms warm")]
    texts = await asyncio.gather(
        state.set_goal("Warm and dry", criteria, "new instructions"),
        state.save(),
        state.save(),
    )
    assert texts[0].startswith("The goal is set")
    assert state.goal is not None
    assert brain.read_goal(tree) == state.goal.model_dump(mode="json")
    assert _temps(tree) == []


def test_the_transcript_shows_a_failed_goal_write_as_a_note() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE code_repo_events (id INTEGER PRIMARY KEY, agent_id TEXT, "
        "kind TEXT, path TEXT, detail TEXT, created_at TEXT)"
    )
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            "a1",
            WRITE_FAILED_EVENT,
            brain.GOAL_FILE,
            json.dumps({"turn_id": 7, "error": "FileNotFoundError: gone"}),
            "2026-12-04T13:02:47+00:00",
        ),
    )
    [note] = refusal_notes(conn, "a1", 7)
    assert note["name"] == WRITE_FAILED_EVENT
    assert "FileNotFoundError: gone" in note["text"]
    assert refusal_notes(conn, "a1", 8) == []


async def test_the_runner_records_a_failed_goal_write(
    rig: Rig,  # noqa: F811 - the fixture argument
) -> None:
    """The link of the runner records the repository event of the turn, so
    that the transcript of the turn shows the note."""
    agent = await rig.agent()
    link = rig.runner._goal_operator(agent, None, 7)
    assert link.report is not None
    await link.report("FileNotFoundError: gone")
    notes = await rig.h.db.run(lambda c: refusal_notes(c, agent.id, 7))
    assert [n["name"] for n in notes] == [WRITE_FAILED_EVENT]
    assert "FileNotFoundError: gone" in notes[0]["text"]
