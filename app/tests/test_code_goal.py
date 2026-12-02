"""The goal state of a turn (TASK-100, ``code/goal.py``): the idle rule."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from hagent_app.code.goal import (
    KEEP_HISTORY,
    KEEP_VERDICTS,
    MAX_CITE,
    MAX_CRITERIA,
    MAX_CRITERION,
    MAX_DETAIL,
    MAX_EVIDENCE,
    MAX_PATH,
    MAX_REASON,
    MAX_TEXT,
    NUDGE_GAP,
    WAYS_OUT,
    Claim,
    Criterion,
    CriterionInput,
    CriterionVerdict,
    Evidence,
    EvidenceInput,
    GoalEvent,
    GoalFile,
    GoalState,
    Rejection,
    Verdict,
    escalate,
    load,
    operator_sha,
)
from hagent_app.repos import brain
from hagent_app.repos.tree import TreeError
from pydantic import ValidationError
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


async def test_a_new_reason_keeps_the_time_of_the_wait(tmp_path: Path) -> None:
    """Review N2: the prompt shows since when a milestone waits. A new
    reason does not reset it."""
    state = await _state(tmp_path)
    await state.wait_for_milestone("Fit the model", "a week of data")
    state.turn = 4
    await state.wait_for_milestone("Fit the model", "two weeks of data")
    assert state.goal is not None
    wait = state.goal.waits[0]
    assert (wait.turn, wait.reason) == (1, "two weeks of data")
    assert "waits since turn 1" in state.prompt_text()


# ------------------------------------------------------------ planning off


async def test_with_the_plan_tools_off_no_turn_is_idle(tmp_path: Path) -> None:
    """Review S3: with no plan store there are no milestones, so a goal turn
    gets no nudge and adds no idle turn."""
    (tmp_path / ".hagent").mkdir()
    goal = GoalFile(text="Warm", operator_sha=operator_sha(OPERATOR))
    brain.write_goal(tmp_path, goal.model_dump(mode="json"))
    for turn in range(1, 4):
        state = await GoalState.start(tmp_path, OPERATOR, turn, _now, stall_turns=2)
        ctx = SimpleNamespace(retry=0, max_retries=3)
        assert await state.verify(ctx) is None  # type: ignore[arg-type]
        assert await state.end(ok=True) == ("open", False)
        assert "no milestone progress" not in state.prompt_text()
    assert state.goal is not None
    assert (state.goal.status, state.goal.idle_turns) == ("active", 0)


# ------------------------------------------------------------ sizes


CRITERION = CriterionInput(text="Warm rooms", cites="rooms warm")


async def test_a_claim_with_too_much_evidence_is_refused(tmp_path: Path) -> None:
    """Review S2: the claim has caps on its entries and paths."""
    state = await _state(tmp_path)
    assert state.goal is not None
    state.goal.criteria = [Criterion(id="c1", text="Warm", cites="warm")]
    many = [EvidenceInput(criterion="c1", evidence="x")] * (MAX_CRITERIA + 1)
    assert "at most" in await state.claim_goal_done("s", many)
    long = [EvidenceInput(criterion="c1", evidence="x")]
    long[0].paths = ["a" * (MAX_PATH + 1)]
    assert "more than" in await state.claim_goal_done("s", long)
    assert state.goal.claim is None
    with pytest.raises(ValidationError):
        EvidenceInput(criterion="c1", evidence="x", paths=["a" * (MAX_PATH + 1)])


def test_write_goal_refuses_a_file_that_read_goal_would_refuse(
    tmp_path: Path,
) -> None:
    (tmp_path / ".hagent").mkdir()
    with pytest.raises(TreeError):
        brain.write_goal(tmp_path, {"text": "x" * brain.MAX_GOAL_BYTES})
    assert not (tmp_path / brain.GOAL_FILE).exists()


async def test_a_goal_at_each_cap_still_saves_and_loads(tmp_path: Path) -> None:
    """Review S2: a goal with each list and text at its cap stays readable:
    the save drops the oldest history and verdicts when it must."""
    state = await _state(tmp_path)
    criteria = [
        Criterion(id=f"c{n}", text="t" * MAX_CRITERION, cites="c" * MAX_CITE)
        for n in range(1, MAX_CRITERIA + 1)
    ]
    verdict = Verdict(
        at="a",
        turn=1,
        accepted=False,
        summary="s" * MAX_EVIDENCE,
        criteria=[
            CriterionVerdict(id=c.id, met=False, reason="r" * MAX_REASON)
            for c in criteria
        ],
    )
    goal = GoalFile(
        text="g" * MAX_TEXT,
        criteria=criteria,
        operator_sha=operator_sha(OPERATOR),
        first_criteria=criteria,
        rejected=Rejection(at="a", turn=1, criteria=criteria, verdict=verdict),
        claim=Claim(
            at="a",
            turn=1,
            summary="s" * MAX_EVIDENCE,
            evidence=[
                Evidence(
                    criterion=c.id,
                    evidence="e" * MAX_EVIDENCE,
                    paths=["p" * MAX_PATH] * 10,
                )
                for c in criteria
            ],
        ),
        verdicts=[verdict] * KEEP_VERDICTS,
        history=[GoalEvent(at="a", turn=1, event="revised", detail="d" * MAX_DETAIL)]
        * KEEP_HISTORY,
    )
    state.goal = goal
    await state.save()
    assert load(brain.read_goal(tmp_path)) is not None


# ------------------------------------------------------------ unreadable file


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        json.dumps(
            {"status": "escalated", "idle_turns": 6, "requests_at_escalation": 2}
        ),
    ],
)
async def test_an_unreadable_goal_file_keeps_the_escalation(
    tmp_path: Path, content: str
) -> None:
    """Review S2: a goal file that is not readable does not end an
    escalation. A file with no state counts as escalated."""
    (tmp_path / ".hagent").mkdir()
    (tmp_path / brain.GOAL_FILE).write_text(content)

    state = await GoalState.start(tmp_path, OPERATOR, 7, _now, stall_turns=6)
    # No goal, but the escalation state of the file.
    assert state.distil
    assert state.carry is not None
    assert "not readable" in state.prompt_text()
    text = await state.set_goal("Warm", [CRITERION], "new file")
    assert "(escalated)" in text
    goal = state.goal
    assert goal is not None
    assert (goal.status, goal.idle_turns, goal.requests_at_escalation) == (
        "escalated",
        6,
        None,
    )
    assert not state.changed


async def test_an_unreadable_open_goal_keeps_its_idle_turns(tmp_path: Path) -> None:
    (tmp_path / ".hagent").mkdir()
    (tmp_path / brain.GOAL_FILE).write_text(
        json.dumps({"status": "active", "idle_turns": 3})
    )
    state = await GoalState.start(tmp_path, OPERATOR, 7, _now, stall_turns=6)
    await state.set_goal("Warm", [CRITERION], "new file")
    assert state.goal is not None
    assert (state.goal.status, state.goal.idle_turns) == ("active", 3)


# ------------------------------------------------------------ criteria change


async def test_the_criteria_cannot_change_in_the_turn_of_a_rejection(
    tmp_path: Path,
) -> None:
    """Review S1: after a rejection the agent cannot weaken the criteria in
    the same turn. A change of the goal text alone passes."""
    state = await _state(tmp_path)
    await state.set_goal("Warm", [CRITERION], "first")
    state.rejected_now = True
    weak = CriterionInput(text="Some warmth", cites="warm")
    assert "Refused" in await state.set_goal("Warm", [weak], "weaker")
    assert "(active)" in await state.set_goal("Warm rooms", [CRITERION], "reworded")
    state.rejected_now = False
    state.turn = 2
    assert "(active)" in await state.set_goal("Warm", [weak], "weaker")
    assert state.goal is not None
    event = state.goal.history[-1]
    assert event.event == "revised"
    assert "Old criteria: c1: Warm rooms" in event.detail
    assert state.goal.first_criteria[0].text == "Warm rooms"


async def test_a_revision_keeps_the_waits_and_drops_the_claim(tmp_path: Path) -> None:
    """Lead decision: the wait marks of open milestones belong to the plan,
    so a revision keeps them. An open claim was made for the old criteria,
    so a revision drops it and says so in the event."""
    state = await _state(tmp_path)
    await state.set_goal("Warm", [CRITERION], "first")
    await state.wait_for_milestone("Fit the model", "a week of data")
    await state.claim_goal_done(
        "done", [EvidenceInput(criterion="c1", evidence="the note")]
    )
    await state.set_goal("Warm rooms", [CRITERION], "reworded")
    goal = state.goal
    assert goal is not None
    assert [w.milestone for w in goal.waits] == ["Fit the model"]
    assert goal.claim is None
    assert "open claim was dropped" in goal.history[-1].detail


# ------------------------------------------------------------ turn-end states


async def test_the_verifier_reads_no_retry_count(tmp_path: Path) -> None:
    """TASK-118 AC1: the last output retry does not accept the answer. The
    verifier marks it, so that the turn end counts the runaway."""
    state = await _state(tmp_path)
    for retry in (0, 1, 49):
        ctx = SimpleNamespace(retry=retry, max_retries=50)
        assert await state.verify(ctx) == NUDGE_GAP  # type: ignore[arg-type]
        assert not state.exhausted
    ctx = SimpleNamespace(retry=50, max_retries=50)
    assert await state.verify(ctx) == NUDGE_GAP  # type: ignore[arg-type]
    assert state.exhausted
    assert await state.end(ok=False) == (None, False)
    assert state.goal is not None
    assert state.goal.idle_turns == 1
    assert state.goal.history[-1].event == "runaway"


async def test_a_failed_turn_that_is_no_runaway_does_not_count(
    tmp_path: Path,
) -> None:
    """A provider error is no runaway: the turn adds no idle turn. Nor does
    a loop stop after an accepted answer."""
    state = await _state(tmp_path)
    ctx = SimpleNamespace(retry=0, max_retries=50)
    await state.verify(ctx)  # type: ignore[arg-type]
    assert await state.end(ok=False) == (None, False)
    state = await _state(tmp_path)
    await state.wait_for_milestone("Fit the model", "a week of data")
    assert await state.verify(ctx) is None  # type: ignore[arg-type]
    await state.end(ok=False, runaway=True)
    assert state.goal is not None
    assert state.goal.idle_turns == 0


async def test_each_gap_names_the_ways_out(tmp_path: Path) -> None:
    """TASK-118 AC1: each rejection names the tools that end the turn."""
    for tool in ("wait_for_milestone", "claim_goal_done", "report_blocked"):
        assert f"`{tool}`" in WAYS_OUT
    assert WAYS_OUT in NUDGE_GAP
    ctx = SimpleNamespace(retry=0, max_retries=50)
    (tmp_path / "none").mkdir()
    state = await GoalState.start(tmp_path / "none", OPERATOR, 1, _now, stall_turns=2)
    gap = await state.verify(ctx)  # type: ignore[arg-type]
    assert gap is not None
    assert "`set_goal`" in gap
    assert "`report_blocked`" in gap
    state = await _state(tmp_path)
    assert state.goal is not None
    state.goal.status = "escalated"
    # TASK-109: an escalated goal waits for the operator; the verifier
    # accepts the report of the turn.
    assert await state.verify(ctx) is None  # type: ignore[arg-type]


async def test_report_blocked_records_the_blocker(tmp_path: Path) -> None:
    """TASK-118 AC2: the reason is in the goal file and in the escalation
    event, and the verifier accepts the answer of the turn."""
    state = await _state(tmp_path)
    assert "Refused" in await state.report_blocked("  ")
    text = await state.report_blocked("no permission for the boiler")
    assert "recorded" in text
    ctx = SimpleNamespace(retry=0, max_retries=50)
    assert await state.verify(ctx) is None  # type: ignore[arg-type]
    data = brain.read_goal(tmp_path)
    assert data is not None
    goal = load(data)
    assert goal is not None
    assert goal.blocked is not None
    assert (goal.blocked.reason, goal.blocked.turn) == (
        "no permission for the boiler",
        1,
    )
    # TASK-109 lead decision: a blocker escalates the goal at once.
    assert (goal.status, goal.escalation_reason) == (
        "escalated",
        "no permission for the boiler",
    )
    assert goal.history[-1].event == "escalated"
    assert "turn 1: no permission" in state.prompt_text()
    # A revision keeps the blocker; a fresh distil of new instructions drops it.
    await state.set_goal("Warm rooms", [CRITERION], "reworded")
    assert state.goal is not None
    assert state.goal.blocked is not None
    state.operator = OPERATOR + " Also keep the rooms dry."
    state.goal.status = "stale"
    await state.set_goal("Dry", [CRITERION], "new instructions")
    assert state.goal.blocked is None


async def test_report_blocked_without_a_goal_writes_a_placeholder(
    tmp_path: Path,
) -> None:
    """TASK-118 review: a distil turn can report a blocker. With no goal
    file it writes a placeholder; a done goal refuses."""
    (tmp_path / ".hagent").mkdir()
    state = await GoalState.start(tmp_path, OPERATOR, 1, _now, stall_turns=2)
    assert state.distil
    assert "recorded" in await state.report_blocked("stuck")
    assert state.blocked_now
    data = brain.read_goal(tmp_path)
    assert data is not None
    goal = load(data)
    assert goal is not None
    # TASK-109: the blocker escalates the placeholder at once; the end of
    # the escalation asks for a distil again.
    assert (goal.text, goal.status, goal.operator_sha, goal.distil_pending) == (
        "",
        "escalated",
        operator_sha(OPERATOR),
        True,
    )
    assert goal.blocked is not None
    ctx = SimpleNamespace(retry=0, max_retries=50)
    assert await state.verify(ctx) is None  # type: ignore[arg-type]
    assert await state.end(ok=True) == (None, False)
    assert state.goal is not None
    assert state.goal.status == "escalated"
    (tmp_path / "x").mkdir()
    done = await _state(tmp_path / "x")
    assert done.goal is not None
    done.goal.status = "done"
    assert (await done.report_blocked("stuck")).startswith("Refused")


async def test_a_claim_after_a_rejection_is_refused(tmp_path: Path) -> None:
    state = await _state(tmp_path)
    state.rejected_now = True
    text = await state.claim_goal_done(
        "done", [EvidenceInput(criterion="c1", evidence="the note")]
    )
    assert text.startswith("Refused")
    assert state.goal is not None
    assert state.goal.claim is None


def test_escalate_shows_needs_operator() -> None:
    """TASK-109: the one helper of the app that asks the operator."""
    goal = GoalFile(text="Warm", operator_sha=operator_sha(OPERATOR))
    escalate(goal, "stuck", at="t", turn=3)
    assert (goal.status, goal.escalation_reason) == ("escalated", "stuck")
    assert [(e.event, e.detail) for e in goal.history] == [("escalated", "stuck")]


def test_an_old_goal_file_without_a_blocker_loads() -> None:
    data = GoalFile(text="Warm").model_dump(mode="json")
    del data["blocked"]
    goal = load(data)
    assert goal is not None
    assert goal.blocked is None
