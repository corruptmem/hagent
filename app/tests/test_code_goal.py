"""The goal state of a turn (TASK-100, ``code/goal.py``): the idle rule."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from hagent_app.code.goal import NUDGE_GAP, GoalFile, GoalState, operator_sha
from hagent_app.repos import brain
from pydantic_ai_harness.planning import InMemoryPlanStore, PlanItem, TaskStatus

OPERATOR = "Keep the rooms warm."


def _now() -> datetime:
    return datetime(2026, 12, 2, tzinfo=UTC)


async def _state(tmp_path: Path) -> GoalState:
    (tmp_path / ".hagent").mkdir(exist_ok=True)
    goal = GoalFile(text="Warm", operator_sha=operator_sha(OPERATOR))
    brain.write_goal(tmp_path, goal.model_dump(mode="json"))
    plan = InMemoryPlanStore()
    await plan.set_items([PlanItem(content="Fit the model", status=TaskStatus.pending)])
    return await GoalState.start(tmp_path, OPERATOR, 1, _now, stall_turns=2, plan=plan)


async def test_a_turn_without_the_goal_loop_is_no_idle_turn(tmp_path: Path) -> None:
    """Lead decision 1: only a turn in which the goal loop ran counts."""
    state = await _state(tmp_path)
    assert await state.end(ok=True) == ("open", False)
    assert state.goal is not None
    assert state.goal.idle_turns == 0


async def test_a_turn_with_the_goal_loop_and_work_is_an_idle_turn(
    tmp_path: Path,
) -> None:
    state = await _state(tmp_path)
    ctx = SimpleNamespace(retry=0, max_retries=3)
    assert await state.verify(ctx) == NUDGE_GAP  # type: ignore[arg-type]
    await state.end(ok=True)
    assert state.goal is not None
    assert state.goal.idle_turns == 1


async def test_a_waiting_milestone_gets_no_nudge_and_no_idle_turn(
    tmp_path: Path,
) -> None:
    state = await _state(tmp_path)
    text = await state.wait_for_milestone("Fit the model", "a week of data")
    assert "waits" in text
    ctx = SimpleNamespace(retry=0, max_retries=3)
    assert await state.verify(ctx) is None  # type: ignore[arg-type]
    await state.end(ok=True)
    assert state.goal is not None
    assert state.goal.idle_turns == 0
    # An empty reason ends the mark.
    await state.wait_for_milestone("Fit the model", "")
    assert state.goal.waits == []
