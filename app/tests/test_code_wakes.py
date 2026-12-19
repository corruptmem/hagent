"""Tests of the wake reasons and the turns of code agents (TASK-66.8.1).

Design-code-first 11.1, 12 and 13. Most tests drive the wake service
(``code/waker.py``) with a fake turn starter and a fake clock. The tests
of the record path start real workers (``helpers.code``) and skip when
bwrap or git cannot run.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import hagent_app.code.waker as waker_module
import pytest
from hagent_app.agents import store
from hagent_app.agents.definition import REMOVED_TURN_FIELDS, TurnLimits
from hagent_app.agents.models import Agent
from hagent_app.code import wake_store
from hagent_app.code.contract import (
    MAX_FINGERPRINT_PART,
    ResultError,
    exception_fingerprint,
    import_fingerprint,
    invalid_fingerprint,
)
from hagent_app.code.records import CodeRecord
from hagent_app.code.waker import (
    CHURN_FINGERPRINT,
    MAX_GOAL_FOLLOW_UPS,
    MAX_REQUEUES,
    MAX_RESUMES,
    NEXT_CALL_MARGIN_PERCENT,
    PROVIDER_HELD,
    TurnOutcome,
    WakeParts,
    Waker,
    _follow_goal,
    _resume,
    churn_streak,
    failure_of,
    provider_wait,
)
from hagent_app.code.wakes import (
    ISSUE_INTERVAL,
    Failure,
    PastTurn,
    Seen,
    Wake,
    WarningEntry,
    admit,
    attention_key,
    backoff,
)
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.link.protocol import agent_snapshot
from hagent_app.providers import BudgetExceededError, CallSpec, TokenUsage
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.meter import HOLD_CHECK_INTERVAL, Meter
from hagent_app.providers.prices import PriceTable, to_pusd
from hagent_app.repos.service import RepoService
from hagent_app.storage import Database
from helpers.code import CODE_DEFINITION, Rig, make_rig
from helpers.wait import polls

START = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)


class Clock:
    """A settable clock for ``WakeParts.now``."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@dataclass
class Starter:
    """A fake turn starter. It records each turn and returns the first of
    ``planned``, or ``outcome`` when ``planned`` is empty.
    With ``reload`` set, each turn makes one reload point, as a turn that
    calls ``code.reload`` does, and the new worker takes over at once
    (``adopt``)."""

    outcome: TurnOutcome = field(default_factory=TurnOutcome)
    planned: list[TurnOutcome] = field(default_factory=list)
    turns: list[tuple[str, Wake, int]] = field(default_factory=list)
    gate: asyncio.Event | None = None
    reload: Waker | None = None
    adopt: bool = True
    clock: Clock | None = None

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        self.turns.append((agent.id, wake, turn_id))
        if self.reload is not None:
            await self.reload.reload_point(agent.id, "code_reload")
            if self.adopt:
                now = self.clock() if self.clock is not None else START
                await self.reload.adopted(agent.id, now.isoformat())
        if self.gate is not None:
            await self.gate.wait()
        return self.planned.pop(0) if self.planned else self.outcome


@dataclass
class Env:
    db: Database
    waker: Waker
    clock: Clock
    flag: list[bool]
    events: list[ChangeEvent]
    starter: Starter
    base: Path
    repos: RepoService | None = None
    # The next due time of the conversation triggers of each agent: the
    # scheduler gives it to the waker (TASK-160).
    due: dict[str, datetime] = field(default_factory=dict)

    async def agent(self, **changes: Any) -> Agent:
        data = json.loads(json.dumps(CODE_DEFINITION)) | changes

        def create(conn: Any) -> Agent:
            return store.create_agent(conn, store.parse_definition(json.dumps(data)))

        return await self.db.run(create)

    async def fail(
        self,
        agent: Agent,
        fingerprint: str,
        *,
        at: datetime | None = None,
        source: str = "invocation",
    ) -> None:
        when = (at or self.clock.now).isoformat()
        await self.waker.failure(
            agent.id,
            Failure(
                fingerprint=fingerprint,
                kind="error",
                at=when,
                source=source,
                invocation_id=f"inv-{when}",
                case="Traceback: boom",
            ),
        )

    async def turn(self) -> list[tuple[str, Wake, int]]:
        """Run one tick and wait for the turns. Return the new turns."""
        before = len(self.starter.turns)
        await self.waker.tick()
        await self.waker.idle()
        return self.starter.turns[before:]

    async def pending(self, agent: Agent) -> Wake:
        row = await self.db.run(lambda c: wake_store.load(c, agent.id))
        return row.wake


def _make_env(db: Database, base: Path, *, bind: bool = True) -> Env:
    clock = Clock()
    flag = [True]
    hub = ChangeEvents()
    seen: list[ChangeEvent] = []
    hub.subscribe(seen.append)
    due: dict[str, datetime] = {}

    async def next_conversation(agent_id: str) -> datetime | None:
        return due.get(agent_id)

    repos = RepoService(db, base / "agents")
    waker = Waker(
        WakeParts(
            db=db,
            enabled=lambda: flag[0],
            repos=lambda: repos,
            next_conversation=next_conversation,
            events=hub,
            now=clock,
        )
    )
    starter = Starter(clock=clock)
    if bind:
        waker.starter = starter
    return Env(db, waker, clock, flag, seen, starter, base, repos, due)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    built = _make_env(db, tmp_path)
    await built.waker.load()
    yield built
    await built.waker.close()
    await db.close()


def counts(wake: Wake) -> dict[str, int]:
    return {fp: e.count for fp, e in wake.failures.items()}


# ------------------------------------------------------------- the flag


async def test_with_the_flag_off_nothing_merges_and_no_turn_starts(env: Env) -> None:
    """AC1: with code_agents off, no wake reason, no turn, no block."""
    agent = await env.agent()
    env.flag[0] = False
    await env.fail(agent, "exception:ValueError:agent/a.py:handle")
    await env.waker.attention(agent.id, "look", START.isoformat(), "inv-1")
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.chat(agent.id, {"message_id": "m1"})
    await env.waker.trigger(agent.id, {"id": "wake", "due_at": START.isoformat()})
    await env.waker.check_attempts()
    await env.waker.check_dirty()
    assert await env.turn() == []
    assert (await env.pending(agent)).empty()
    rows = await env.db.run(
        lambda c: c.execute(
            "SELECT (SELECT COUNT(*) FROM code_wakes),"
            " (SELECT COUNT(*) FROM code_turns),"
            " (SELECT COUNT(*) FROM code_fingerprints)"
        ).fetchone()
    )
    assert tuple(rows) == (0, 0, 0)
    assert env.waker.blocked(agent.id) == ()
    record = CodeRecord(
        invocation_id="inv-2",
        agent_id=agent.id,
        kind="event",
        mode="live",
        started_at=START.isoformat(),
        ended_at=START.isoformat(),
        wall_ms=1.0,
        status="failed",
        failure="exception",
        fingerprint="exception:KeyError:agent/a.py:handle",
        attention="look",
    )
    await env.waker.record(record)
    assert (await env.pending(agent)).empty()


async def test_a_machine_snapshot_gets_no_blocked_field(env: Env) -> None:
    """AC1: the link snapshot of a machine agent (a pipeline agent before
    TASK-255.3) has no blocked field."""
    agent = await env.agent(kind="machine")
    snapshot = agent_snapshot(
        agent, status="idle", running=0, cost_today_usd=None, last_result=None
    )
    assert "blocked" not in snapshot


# ---------------------------------------------------------- the intake


async def test_no_intake_starts_a_turn_and_only_the_tick_does(env: Env) -> None:
    """AC2: an intake only merges; the turn starts at the tick."""
    agent = await env.agent()
    await env.fail(agent, "exception:ValueError:agent/a.py:handle")
    await env.waker.attention(agent.id, "look", START.isoformat(), "inv-1")
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.idle()
    assert env.starter.turns == []
    [(agent_id, wake, _)] = await env.turn()
    assert agent_id == agent.id
    assert wake.kinds() == ["trigger", "error", "attention"]


async def test_without_a_runner_the_wakes_stay_pending_and_count_nothing(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path, bind=False)
    await env.waker.load()
    try:
        agent = await env.agent()
        for _ in range(3):
            await env.fail(agent, "limit:wall:event")
            await env.waker.tick()
        await env.waker.idle()
        assert counts(await env.pending(agent)) == {"limit:wall:event": 3}
        turns = await db.run(lambda c: wake_store.list_turns(c, agent.id))
        assert turns == []
        state = await env.waker.state(agent.id)
        assert state["runner"] is False
        assert state["reasons"] == ["error"]
    finally:
        await env.waker.close()
        await db.close()


def test_failures_of_the_app_side_and_cancels_add_no_reason() -> None:
    base: dict[str, Any] = {
        "invocation_id": "i",
        "agent_id": "a",
        "kind": "event",
        "mode": "live",
        "started_at": START.isoformat(),
        "ended_at": START.isoformat(),
        "wall_ms": 1.0,
        "status": "failed",
    }
    off = CodeRecord(**base, failure="start", fingerprint="start:sandbox_unavailable")
    cancelled = CodeRecord(**base, failure="cancelled", fingerprint=None)
    error = CodeRecord(
        **base, failure="exception", fingerprint="exception:E:agent/a.py:f"
    )
    invalid = CodeRecord(
        **(base | {"status": "invalid"}),
        failure="invalid_result",
        fingerprint="invalid:missing:result",
        validation_errors=[{"loc": ["result"], "type": "missing"}],
        result={"x": 1},
    )
    assert failure_of(off) is None
    assert failure_of(cancelled) is None
    found = failure_of(error)
    assert found is not None and found.kind == "error"
    checked = failure_of(invalid)
    assert checked is not None and checked.kind == "invalid_result"
    assert checked.result == '{"x": 1}'


# --------------------------------------------------- merge and the limits


def test_the_backoff_grows_by_one_and_a_half_up_to_two_hours() -> None:
    """AC2: 10 min x 1.5 per delivery, at most 2 h."""
    assert backoff(0) == timedelta(0)
    assert backoff(1) == timedelta(minutes=10)
    assert backoff(2) == timedelta(minutes=15)
    assert backoff(3) == timedelta(minutes=22.5)
    assert backoff(7) == timedelta(minutes=10 * 1.5**6)
    assert backoff(8) == timedelta(hours=2)
    assert backoff(1000) == timedelta(hours=2)


async def test_a_repeated_fingerprint_follows_the_backoff(env: Env) -> None:
    """AC2: with a fake clock, the same fingerprint gets its next issues turn
    only after the backoff of its deliveries (10 min, 15 min, 22.5 min, ...,
    at most 2 h)."""
    agent = await env.agent()
    fp = "exception:ValueError:agent/a.py:handle"
    await env.fail(agent, fp)
    assert len(await env.turn()) == 1
    for delivered in range(1, 11):
        wait = backoff(delivered)
        env.clock.advance(seconds=wait.total_seconds() - 1)
        await env.fail(agent, fp)
        assert await env.turn() == [], delivered
        env.clock.advance(seconds=1)
        [(_, wake, _)] = await env.turn()
        assert counts(wake) == {fp: 1}
    row = await _row(env, agent)
    assert row.shown_count == 11


async def test_issues_turns_keep_ten_minutes_apart(env: Env) -> None:
    """AC2 and AC3: a new fingerprint goes into the next issues turn,
    whatever the backoff of the others. Issues turns keep 10 min apart."""
    agent = await env.agent()
    await env.fail(agent, "a")
    [(_, first, _)] = await env.turn()
    assert set(first.failures) == {"a"}
    # A new fingerprint 5 min later waits for the interval only.
    env.clock.advance(minutes=5)
    await env.fail(agent, "b")
    assert await env.turn() == []
    env.clock.advance(minutes=5)
    [(_, second, _)] = await env.turn()
    assert set(second.failures) == {"b"}
    # "a" had one delivery at 0 min, "b" one at 10 min. At 20 min, "a" is due
    # and "b" waits its backoff until 20 min too; "c" is new.
    env.clock.advance(minutes=9)
    await env.fail(agent, "a")
    await env.fail(agent, "b")
    await env.fail(agent, "c")
    assert await env.turn() == []
    env.clock.advance(minutes=1)
    [(_, third, _)] = await env.turn()
    assert set(third.failures) == {"a", "b", "c"}
    # At 30 min: "a" and "b" wait 15 min (2 deliveries); the new "d" does
    # not wait for them.
    env.clock.advance(minutes=10)
    await env.fail(agent, "a")
    await env.fail(agent, "d")
    [(_, fourth, _)] = await env.turn()
    assert set(fourth.failures) == {"d"}
    assert set((await env.pending(agent)).failures) == {"a"}
    # At 35 min "a" is due, but the interval holds it until 40 min.
    env.clock.advance(minutes=5)
    assert await env.turn() == []
    env.clock.advance(minutes=5)
    [(_, fifth, _)] = await env.turn()
    assert set(fifth.failures) == {"a"}


async def test_no_limit_counts_the_turns_of_all_reasons(env: Env) -> None:
    """TASK-80.2: the budgets limit the cost of the turns, not a count."""
    agent = await env.agent()
    for i in range(30):
        await env.waker.trigger(agent.id, {"id": f"r{i}"})
        assert len(await env.turn()) == 1
        env.clock.advance(minutes=1)
    # A chat message starts a turn at once, and takes a decision along.
    await env.waker.trigger(agent.id, {"id": "last"})
    await env.waker.chat(agent.id, {"message_id": "m1"})
    await env.waker.idle()
    _, wake, _ = env.starter.turns[-1]
    assert wake.kinds() == ["trigger", "chat"]


def test_an_old_definition_with_a_removed_turn_limit_still_loads() -> None:
    """AC6: TASK-82.4 removed the turn settings D16-D21. An old definition
    with them loads, and the next save leaves them out."""
    old = {
        "turns_per_day": 5,
        "max_tokens": 10_000,
        "max_minutes": 3,
        "max_tool_calls": 7,
        "error_interval_minutes": 5,
        "error_turns_per_day": 2,
        "fix_attempts": 2,
        "fix_quiet_hours": 12,
        "attention_interval_minutes": 30,
        "attention_turns_per_day": 3,
        "commit_reminder_hours": 8,
    }
    limits = TurnLimits.model_validate(old)
    assert limits.model_dump() == {"commit_reminder_hours": 8, "goal_stall_turns": 6}
    assert not REMOVED_TURN_FIELDS & limits.model_dump().keys()
    data = json.loads(json.dumps(CODE_DEFINITION)) | {"turns": old}
    definition = store.parse_definition(json.dumps(data))
    saved = json.loads(definition.model_dump_json())
    assert saved["turns"] == {"commit_reminder_hours": 8, "goal_stall_turns": 6}


def test_an_old_definition_with_an_operator_goal_still_loads() -> None:
    """AC5: TASK-100 removed ``turns.goal``. An old definition loads, and
    the next save leaves the field out. The agent distils its goal from the
    operator instructions instead."""
    limits = TurnLimits.model_validate({"goal": "Keep the house warm"})
    assert "goal" not in limits.model_dump()
    assert limits.goal_stall_turns == 6


async def test_reasons_during_a_turn_merge_into_the_next_one(env: Env) -> None:
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    assert env.waker.running(agent.id)
    await env.waker.trigger(agent.id, {"id": "r2"})
    await env.waker.trigger(agent.id, {"id": "r3"})
    await env.waker.tick()
    assert len(env.starter.turns) == 1
    env.starter.gate.set()
    await env.waker.idle()
    assert len(env.starter.turns) == 2
    second = env.starter.turns[1][1]
    assert list(second.triggers) == ["r2", "r3"]


def test_admit_keeps_the_failures_pending_when_only_other_reasons_pass() -> None:
    wake = Wake()
    wake.add_failure(Failure("f", "error", START.isoformat()))
    wake.add_trigger({"id": "wake", "due_at": START.isoformat()})
    recent = [PastTurn(START - timedelta(minutes=5), frozenset({"error"}))]
    admission = admit(wake, {}, recent, START)
    assert admission.start
    assert not admission.failures
    turn, rest = wake.split(failures=admission.failures)
    assert turn.kinds() == ["trigger"]
    assert rest.kinds() == ["error"]
    only = Wake(failures=wake.failures)
    waiting = admit(only, {}, recent, START)
    assert not waiting.start
    assert waiting.retry_at == START + timedelta(minutes=5)


def test_admit_takes_only_the_due_fingerprints() -> None:
    """AC3 as a pure function: the backoff of one fingerprint holds back
    only that fingerprint."""
    wake = Wake()
    wake.add_failure(Failure("old", "error", START.isoformat()))
    wake.add_failure(Failure("new", "invalid_result", START.isoformat()))
    wake.add_attention("seen text", START.isoformat(), None)
    wake.add_attention("new text", START.isoformat(), None)
    seen = {
        "old": Seen(3, START - timedelta(minutes=20)),
        attention_key("seen text"): Seen(1, START - timedelta(minutes=10)),
    }
    recent = [PastTurn(START - ISSUE_INTERVAL, frozenset({"error"}))]
    admission = admit(wake, seen, recent, START)
    assert admission.start
    assert admission.failures == frozenset({"new"})
    assert admission.attention == frozenset({"seen text", "new text"})
    turn, rest = wake.split(failures=admission.failures, attention=admission.attention)
    assert set(turn.failures) == {"new"}
    assert set(rest.failures) == {"old"}
    assert not rest.attention
    # Only "old" waits: until 22.5 min after its last delivery.
    waiting = admit(rest, seen, recent, START)
    assert not waiting.start
    assert waiting.retry_at == START + timedelta(minutes=2.5)


def test_a_warnings_only_turn_starts_at_most_once_a_day() -> None:
    """AC4 as a pure function: warnings join any turn, and start a turn of
    their own at most once in 24 hours."""
    wake = Wake()
    wake.add_warning(_warning("log:x:WARNING:a.py:f", START))
    first = admit(wake, {}, [], START)
    assert first.start and first.warnings
    alone = [PastTurn(START - timedelta(hours=23), frozenset({"warning"}))]
    later = admit(wake, {}, alone, START)
    assert not later.start
    assert later.retry_at == START + timedelta(hours=1)
    # They join a turn of another reason, and a running turn.
    wake.add_trigger({"id": "wake", "due_at": START.isoformat()})
    assert admit(wake, {}, alone, START).warnings
    only = Wake(warnings=wake.warnings)
    assert admit(only, {}, alone, START, joining=True).warnings
    # An issues turn holds the interval for a turn of warnings alone too.
    issue = [PastTurn(START - timedelta(minutes=1), frozenset({"error"}))]
    assert not admit(only, {}, issue, START).start


def _warning(fingerprint: str, at: datetime, text: str = "slow") -> WarningEntry:
    return WarningEntry(
        fingerprint=fingerprint,
        kind="log",
        source="agent",
        level="WARNING",
        file="/code/src/agent/a.py",
        function="f",
        text=text,
        count=1,
        first_at=at.isoformat(),
        last_at=at.isoformat(),
    )


# ------------------------------------------------- fix attempts and block


async def _fail_attempts(env: Env, agent: Agent, fp: str, count: int) -> None:
    """Run ``count`` issues turns with a reload, each followed by the same
    failure on the new worker: ``count`` failed fix attempts."""
    env.starter.reload = env.waker
    for _ in range(count):
        await env.fail(agent, fp)
        assert len(await env.turn()) == 1
        env.clock.advance(minutes=1)
        await env.fail(agent, fp)
        env.clock.advance(hours=2)
    env.starter.reload = None


async def test_three_issues_turns_without_a_fix_raise_one_repair_issue(
    env: Env,
) -> None:
    """AC5: after three issues turns that did not fix a fingerprint the app
    raises one HA repair issue (the link field ``blocked``) and keeps
    going: the fingerprint still wakes the agent."""
    agent = await env.agent()
    fp = "exception:ValueError:agent/a.py:handle"
    env.starter.reload = env.waker
    await env.fail(agent, fp)
    assert len(await env.turn()) == 1
    # A failure from an invocation that started before the reload point is
    # no failed attempt.
    await env.fail(agent, fp, at=env.clock.now - timedelta(seconds=1))
    assert (await _row(env, agent)).failed_attempts == 0
    for attempt in (1, 2, 3):
        env.clock.advance(minutes=1)
        await env.fail(agent, fp)
        assert (await _row(env, agent)).failed_attempts == attempt
        if attempt < 3:
            assert env.waker.blocked(agent.id) == ()
            env.clock.advance(hours=2)
            assert len(await env.turn()) == 1
    assert env.waker.blocked(agent.id) == (fp,)
    blocks = [e.action for e in env.events if e.topic == "code_wakes"]
    assert blocks.count("blocked") == 1
    # The agent keeps going: the failure waits, and the next issues turn
    # takes it. A fourth failed attempt raises no second issue.
    assert fp in (await env.pending(agent)).failures
    env.clock.advance(hours=2)
    [(_, wake, _)] = await env.turn()
    assert set(wake.failures) == {fp}
    env.clock.advance(minutes=1)
    await env.fail(agent, fp)
    row = await _row(env, agent)
    assert (row.failed_attempts, row.blocked_count) == (4, 2)
    blocks = [e.action for e in env.events if e.topic == "code_wakes"]
    assert blocks.count("blocked") == 1
    # The link shows the repair issue in the field ``blocked``.
    fresh = await env.db.run(lambda c: store.get_agent(c, agent.id))
    assert fresh is not None
    snapshot = agent_snapshot(
        fresh,
        status="error",
        running=0,
        cost_today_usd=None,
        last_result=None,
        blocked=env.waker.blocked(agent.id),
    )
    assert snapshot["blocked"] == [fp]
    # The operator clears the issue.
    assert await env.waker.unblock(agent.id, fp)
    assert env.waker.blocked(agent.id) == ()
    assert not await env.waker.unblock(agent.id, fp)
    # A failure after the clear does not count the turn that the count
    # already held again.
    env.clock.advance(minutes=1)
    await env.fail(agent, fp)
    assert (await _row(env, agent)).failed_attempts == 0


async def test_a_quiet_day_clears_the_repair_issue(env: Env) -> None:
    """AC5: a fingerprint with no failure for 24 hours starts again, and
    its repair issue clears."""
    agent = await env.agent()
    fp = "limit:wall:event"
    await _fail_attempts(env, agent, fp, 3)
    assert env.waker.blocked(agent.id) == (fp,)
    env.clock.advance(hours=20)
    await env.waker.check_attempts()
    assert env.waker.blocked(agent.id) == (fp,)
    env.clock.advance(hours=3)
    await env.waker.check_attempts()
    assert env.waker.blocked(agent.id) == ()
    assert "unblocked" in [e.action for e in env.events if e.topic == "code_wakes"]
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []


async def test_the_attempt_starts_at_the_reload_point_in_the_turn(env: Env) -> None:
    """A failure after the reload point of a running turn fails the attempt
    at once, before the turn ends. One turn fails at most one attempt."""
    agent = await env.agent()
    fp = "import:ModuleNotFoundError:agent/__init__.py"
    await env.fail(agent, fp)
    env.starter.gate = asyncio.Event()
    await env.waker.tick()
    await asyncio.sleep(0)
    assert env.waker.running(agent.id)
    # The turn calls code.reload: the reload point, then the import fails.
    await env.waker.reload_point(agent.id, "code_reload")
    env.clock.advance(seconds=1)
    await env.fail(agent, fp, source="reload")
    assert (await _row(env, agent)).failed_attempts == 1
    # A second reload in the same turn fails no second attempt.
    await env.waker.reload_point(agent.id, "code_reload")
    env.clock.advance(seconds=1)
    await env.fail(agent, fp, source="reload")
    row = await _row(env, agent)
    assert (row.failed_attempts, row.blocked_at) == (1, None)
    env.starter.gate.set()
    await env.waker.idle()
    # The failures during the turn wait for the backoff; the next turn
    # makes no reload point.
    env.starter.gate = None
    env.clock.advance(minutes=10)
    assert len(await env.turn()) == 1
    second, first = await env.db.run(lambda c: wake_store.list_turns(c, agent.id))
    assert (first["reloaded"], second["reloaded"]) == (True, False)
    # Two more turns reload, and the import fails again: the third failed
    # attempt raises the repair issue.
    env.starter.reload = env.waker
    for _ in range(2):
        env.clock.advance(hours=2)
        await env.fail(agent, fp)
        assert len(await env.turn()) == 1
        env.clock.advance(seconds=1)
        await env.fail(agent, fp, source="reload")
    assert env.waker.blocked(agent.id) == (fp,)


async def test_a_reload_point_outside_a_turn_starts_no_attempt(env: Env) -> None:
    agent = await env.agent()
    await env.fail(agent, "limit:wall:event")
    await env.waker.reload_point(agent.id, "code_reload")
    await env.waker.adopted(agent.id, env.clock.now.isoformat())
    env.clock.advance(seconds=1)
    await env.fail(agent, "limit:wall:event")
    # No attempt started, so no row exists.
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []


async def test_issues_turns_without_a_code_change_raise_the_repair_issue(
    env: Env,
) -> None:
    """AC5 (review S2): an issues turn that does not change the code starts
    no fix attempt, but it did not fix the fingerprint either. Each issues
    turn after which the fingerprint fails again counts once, with the fake
    clock. The third raises the one repair issue."""
    agent = await env.agent()
    fp = "limit:wall:event"
    await env.fail(agent, fp)
    for turn in (1, 2, 3):
        assert len(await env.turn()) == 1
        # Many failures after one turn count once.
        for _ in range(3):
            env.clock.advance(minutes=5)
            await env.fail(agent, fp)
        row = await _row(env, agent)
        assert (row.failed_attempts, row.attempt_at, row.shown_count) == (
            turn,
            None,
            turn,
        )
        assert env.waker.blocked(agent.id) == ((fp,) if turn == 3 else ())
        env.clock.advance(hours=2)
    blocks = [e.action for e in env.events if e.topic == "code_wakes"]
    assert blocks.count("blocked") == 1
    # The agent keeps going: the next issues turn takes the fingerprint.
    [(_, wake, _)] = await env.turn()
    assert set(wake.failures) == {fp}


async def test_a_quiet_day_between_issues_turns_resets_the_count(env: Env) -> None:
    """AC5: the count of issues turns without a fix starts again after 24
    hours with no failure."""
    agent = await env.agent()
    fp = "limit:wall:event"
    for _ in range(2):
        await env.fail(agent, fp)
        assert len(await env.turn()) == 1
        env.clock.advance(minutes=5)
        await env.fail(agent, fp)
        env.clock.advance(hours=2)
    assert (await _row(env, agent)).failed_attempts == 2
    await env.turn()
    env.clock.advance(hours=25)
    await env.fail(agent, fp)
    assert env.waker.blocked(agent.id) == ()
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []


# --------------------------------------------- fingerprint churn (TASK-202)


async def _churn_turns(env: Env, agent: Agent, sets: list[list[str]]) -> list[bool]:
    """Run one issues turn for each set of failure fingerprints, each
    two hours apart. Return, for each turn, whether the churn repair issue
    is raised after its start."""
    raised: list[bool] = []
    for names in sets:
        for name in names:
            await env.fail(agent, name)
        [(_, wake, _)] = await env.turn()
        assert set(wake.failures) == set(names)
        raised.append(CHURN_FINGERPRINT in env.waker.blocked(agent.id))
        env.clock.advance(hours=2)
    return raised


def _churn_name(n: int) -> str:
    return f"exception:ValueError:agent/a.py:handle_{n}"


async def test_a_fingerprint_that_changes_on_each_reload_raises_the_repair_issue(
    env: Env,
) -> None:
    """TASK-202: each reload gives the failure a new fingerprint, so no
    fingerprint reaches its own repair count. After three issues turns with
    a reload and no fall in the failure count, the next issues turn raises
    the repair issue of the agent. The agent keeps going."""
    agent = await env.agent()
    env.starter.reload = env.waker
    raised = await _churn_turns(env, agent, [[_churn_name(n)] for n in range(4)])
    assert raised == [False, False, False, True]
    assert env.waker.blocked(agent.id) == (CHURN_FINGERPRINT,)
    # No fingerprint of the agent has its own repair issue.
    rows = await env.db.run(lambda c: wake_store.fingerprints(c, agent.id))
    assert [r.fingerprint for r in rows if r.blocked_at] == [CHURN_FINGERPRINT]
    # A later issues turn keeps the one issue.
    assert await _churn_turns(env, agent, [[_churn_name(4)]]) == [True]
    blocks = [e.action for e in env.events if e.topic == "code_wakes"]
    assert blocks.count("blocked") == 1
    # The link shows it in the field ``blocked``.
    fresh = await env.db.run(lambda c: store.get_agent(c, agent.id))
    assert fresh is not None
    snapshot = agent_snapshot(
        fresh,
        status="error",
        running=0,
        cost_today_usd=None,
        last_result=None,
        blocked=env.waker.blocked(agent.id),
    )
    assert snapshot["blocked"] == [CHURN_FINGERPRINT]
    # The operator clears it.
    assert await env.waker.unblock(agent.id, CHURN_FINGERPRINT)
    assert env.waker.blocked(agent.id) == ()


async def test_the_churn_raises_the_repair_issue_again_after_an_operator_clear(
    env: Env,
) -> None:
    """TASK-202 (review B1): an operator clear does not turn off the churn
    check. The streak counts again from the turn after the raise, so the
    4th churn turn after the clear raises the issue again, once."""
    agent = await env.agent()
    env.starter.reload = env.waker
    raised = await _churn_turns(env, agent, [[_churn_name(n)] for n in range(4)])
    assert raised == [False, False, False, True]
    assert await env.waker.unblock(agent.id, CHURN_FINGERPRINT)
    again = await _churn_turns(env, agent, [[_churn_name(n)] for n in range(10, 16)])
    assert again == [False, False, False, True, True, True]
    blocks = [e.action for e in env.events if e.topic == "code_wakes"]
    assert blocks.count("blocked") == 2
    assert blocks.count("unblocked") == 1


async def test_a_fall_in_the_failure_count_or_no_reload_raises_no_churn_issue(
    env: Env,
) -> None:
    """TASK-202: a turn that reduces the count of failure fingerprints ends
    the run. A turn with no reload does not count."""
    agent = await env.agent()
    env.starter.reload = env.waker
    names = [_churn_name(n) for n in range(10)]
    sets = [names[0:2], names[2:3], names[3:5], names[5:6], names[6:8], names[8:9]]
    assert not any(await _churn_turns(env, agent, sets))
    env.starter.reload = None
    plain = [[f"limit:wall:{n}"] for n in range(5)]
    assert not any(await _churn_turns(env, agent, plain))
    assert env.waker.blocked(agent.id) == ()


async def test_a_quiet_day_clears_the_churn_repair_issue(env: Env) -> None:
    """TASK-202: with no issues turn for 24 hours, the churn repair issue
    clears, at the attempt check or at the next issues turn."""
    agent = await env.agent()
    env.starter.reload = env.waker
    await _churn_turns(env, agent, [[_churn_name(n)] for n in range(4)])
    assert env.waker.blocked(agent.id) == (CHURN_FINGERPRINT,)
    env.clock.advance(hours=23)
    await env.waker.check_attempts()
    assert env.waker.blocked(agent.id) == ()
    # The next issues turn after a quiet day starts a new count.
    env.clock.advance(hours=2)
    assert await _churn_turns(env, agent, [[_churn_name(10)]]) == [False]


def test_the_churn_streak_counts_reloaded_turns_with_no_fall() -> None:
    a, b, c, d = (frozenset({x}) for x in "abcd")
    # Newest first: each older turn reloaded, the count stays, the
    # fingerprint is new.
    assert churn_streak([(d, False), (c, True), (b, True), (a, True)]) == 3
    # An older turn with no reload ends the run.
    assert churn_streak([(d, False), (c, True), (b, False), (a, True)]) == 1
    # A fall in the count ends the run.
    assert churn_streak([(d, False), (b | c, True)]) == 0
    # Only old fingerprints: the repair count of each fingerprint applies.
    assert churn_streak([(a, False), (a, True)]) == 0
    assert churn_streak([(a, False), (a | b, True)]) == 0
    # A rise with a new fingerprint counts.
    assert churn_streak([(a | c, False), (a, True)]) == 1
    assert churn_streak([(a, False)]) == 0


async def test_a_restart_keeps_the_counts_and_the_blocks(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    first = _make_env(db, tmp_path)
    await first.waker.load()
    agent = await first.agent()
    await _fail_attempts(first, agent, "a", 3)
    # One more issues turn: the interval of the next one starts.
    assert len(await first.turn()) == 1
    await first.waker.close()
    second = _make_env(db, tmp_path)
    second.clock.now = first.clock.now + timedelta(minutes=1)
    await second.waker.load()
    try:
        assert second.waker.blocked(agent.id) == ("a",)
        # The last issues turn stays: a new fingerprint waits for the
        # interval.
        await second.fail(agent, "b")
        assert await second.turn() == []
        second.clock.advance(minutes=9)
        assert len(await second.turn()) == 1
    finally:
        await second.waker.close()
        await db.close()


async def test_a_turn_of_the_last_app_run_counts_as_interrupted(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path)
    await env.waker.load()
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    await env.waker.close()
    [turn] = await db.run(lambda c: wake_store.list_turns(c, agent.id))
    assert turn["status"] == "interrupted"
    await db.close()


# ------------------------------------------------------- the other reasons


async def test_attention_merges_by_text_and_follows_the_backoff(env: Env) -> None:
    """AC1: the same text merges into one entry with a count. A repeated
    text waits the backoff of its deliveries; a new text goes into the
    next issues turn."""
    agent = await env.agent()
    for n in range(20):
        await env.waker.attention(
            agent.id, "the boiler is slow", START.isoformat(), f"i{n}"
        )
    await env.waker.attention(agent.id, "a window is open", START.isoformat(), "j")
    [(_, wake, _)] = await env.turn()
    slow = wake.attention["the boiler is slow"]
    assert slow.count == 20
    assert slow.invocation_ids == [f"i{n}" for n in range(15, 20)]
    assert wake.attention["a window is open"].count == 1
    env.clock.advance(minutes=5)
    now = env.clock.now.isoformat()
    await env.waker.attention(agent.id, "the boiler is slow", now, None)
    assert await env.turn() == []
    env.clock.advance(minutes=5)
    [(_, again, _)] = await env.turn()
    assert set(again.attention) == {"the boiler is slow"}
    # At 20 min the text waits 15 min after its second delivery; a new text
    # does not wait for it.
    env.clock.advance(minutes=10)
    now = env.clock.now.isoformat()
    await env.waker.attention(agent.id, "the boiler is slow", now, None)
    await env.waker.attention(agent.id, "the door is open", now, None)
    [(_, third, _)] = await env.turn()
    assert set(third.attention) == {"the door is open"}
    assert set((await env.pending(agent)).attention) == {"the boiler is slow"}


async def test_errors_attention_and_warnings_reach_one_turn(env: Env) -> None:
    """AC1: errors, invalid results, attention requests and warnings that
    arrive together reach the agent in one turn, merged with counts."""
    agent = await env.agent()
    for n in range(3):
        await env.fail(agent, "exception:E:agent/a.py:f")
        await env.waker.failure(
            agent.id,
            Failure("invalid:missing:value", "invalid_result", START.isoformat()),
        )
        await env.waker.attention(agent.id, "check the boiler", START.isoformat(), None)
        await env.waker.warnings(
            agent.id, [_warning("log:agent:WARNING:a.py:f", START, f"slow {n}")]
        )
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["error", "invalid_result", "attention", "warning"]
    assert counts(wake) == {"exception:E:agent/a.py:f": 3, "invalid:missing:value": 3}
    assert wake.attention["check the boiler"].count == 3
    warning = wake.warnings["log:agent:WARNING:a.py:f"]
    assert (warning.count, warning.text) == (3, "slow 2")
    assert (await env.pending(agent)).empty()


async def test_warnings_join_any_turn_and_start_one_turn_a_day(env: Env) -> None:
    """AC4: warnings ride along with each turn. A turn of warnings alone
    starts at most once in 24 hours."""
    agent = await env.agent()
    fp = "warning:UserWarning:/code/src/agent/a.py"
    await env.waker.warnings(agent.id, [_warning(fp, START)])
    [(_, alone, _)] = await env.turn()
    assert alone.kinds() == ["warning"]
    env.clock.advance(hours=1)
    await env.waker.warnings(agent.id, [_warning(fp, env.clock.now)])
    assert await env.turn() == []
    # A request decision takes the warnings along.
    await env.waker.trigger(agent.id, {"id": "r1"})
    [(_, joined, _)] = await env.turn()
    assert joined.kinds() == ["trigger", "warning"]
    env.clock.advance(hours=1)
    await env.waker.warnings(agent.id, [_warning(fp, env.clock.now)])
    assert await env.turn() == []
    env.clock.advance(hours=22)
    [(_, day, _)] = await env.turn()
    assert day.kinds() == ["warning"]


async def test_a_conversation_trigger_starts_a_turn_with_its_instructions(
    env: Env,
) -> None:
    """TASK-160: the scheduler gives each fire of a conversation trigger to
    the waker. The fire is a ``trigger`` wake reason."""
    agent = await env.agent()
    block = {
        "id": "wake",
        "item_id": "i1",
        "type": "time",
        "deliver": "conversation",
        "instructions": "Check your code.",
        "due_at": START.isoformat(),
        "missed_count": 1,
    }
    await env.waker.trigger(agent.id, block)
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["trigger"]
    assert wake.triggers == {"wake": block}


async def test_fires_of_conversation_triggers_merge_into_one_turn(env: Env) -> None:
    """Two fires of one trigger merge (first due time, summed count). Two
    triggers share one turn."""
    agent = await env.agent()
    later = (START + timedelta(hours=1)).isoformat()
    await env.waker.trigger(agent.id, {"id": "a", "due_at": START.isoformat()})
    await env.waker.trigger(agent.id, {"id": "a", "due_at": later})
    await env.waker.trigger(
        agent.id, {"id": "b", "due_at": later, "changes": [{"entity_id": "x"}]}
    )
    [(_, wake, _)] = await env.turn()
    assert set(wake.triggers) == {"a", "b"}
    assert wake.triggers["a"]["due_at"] == START.isoformat()
    assert wake.triggers["a"]["missed_count"] == 2
    assert wake.triggers["b"]["changes"] == [{"entity_id": "x"}]


async def test_the_cache_check_reads_the_next_conversation_trigger(env: Env) -> None:
    """A conversation trigger due before the cache expires holds the
    compaction: the turn reads the warm cache."""
    agent = await env.agent()
    at = datetime(2026, 12, 2, 11, 0, 30, tzinfo=UTC)
    assert not await env.waker._wake_before(agent, at)
    env.due[agent.id] = datetime(2026, 12, 2, 11, 0, tzinfo=UTC)
    assert await env.waker._wake_before(agent, at)
    assert not await env.waker._wake_before(
        agent, datetime(2026, 12, 2, 10, 59, tzinfo=UTC)
    )


def test_a_stored_schedule_reason_reads_as_a_trigger() -> None:
    """A wake row of the release before TASK-160 holds ``schedule``."""
    wake = Wake.from_data({"schedule": {"at": START.isoformat(), "every_hours": 24}})
    assert wake.kinds() == ["trigger"]
    assert wake.triggers["schedule"]["at"] == START.isoformat()


async def test_a_dirty_tree_adds_a_commit_reminder_merged_with_others(
    env: Env,
) -> None:
    """AC6: a tree that stays dirty for the reminder interval adds
    commit_reminder, and it merges with the other pending reasons."""
    agent = await env.agent(turns={"commit_reminder_hours": 6})
    assert env.repos is not None
    await env.repos.sync(agent.id)
    tree = env.repos.paths(agent.id).tree
    await env.waker.check_dirty()
    assert (await env.pending(agent)).empty()
    (tree / "knowledge" / "notes.md").write_text("new\n")
    await env.waker.check_dirty()
    state = await env.waker.state(agent.id)
    assert state["dirty_since"] == START.isoformat()
    assert state["reasons"] == []
    env.clock.advance(hours=5, minutes=59)
    await env.waker.check_dirty()
    assert (await env.pending(agent)).empty()
    env.clock.advance(minutes=1)
    await env.waker.check_dirty()
    await env.fail(agent, "limit:wall:event")
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["error", "commit_reminder"]
    assert wake.commit_reminder is not None
    assert wake.commit_reminder["files"] == ["?? knowledge/notes.md"]
    # The next reminder comes one interval after the turn.
    env.clock.advance(hours=1)
    await env.waker.check_dirty()
    assert (await env.pending(agent)).empty()
    # A clean tree clears the dirty time.
    (tree / "knowledge" / "notes.md").unlink()
    await env.waker.check_dirty()
    assert (await env.waker.state(agent.id))["dirty_since"] is None


async def test_no_reminder_while_a_turn_runs(env: Env) -> None:
    agent = await env.agent(turns={"commit_reminder_hours": 1})
    assert env.repos is not None
    await env.repos.sync(agent.id)
    (env.repos.paths(agent.id).tree / "x.txt").write_text("x\n")
    env.starter.gate = asyncio.Event()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    await env.waker.check_dirty()
    assert (await env.waker.state(agent.id))["dirty_since"] is None
    env.starter.gate.set()
    await env.waker.idle()


# ------------------------------------------------------- the record path


@pytest.fixture
async def rig_env(tmp_path: Path) -> AsyncIterator[tuple[Rig, Env]]:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path / "w")
    env.clock.now = datetime.now(UTC)
    await env.waker.load()
    rig = await make_rig(tmp_path / "r", db=db, wakes=lambda: env.waker)
    yield rig, env
    await env.waker.close()
    await rig.close()
    await db.close()


async def test_a_burst_of_1000_failures_makes_one_turn_with_both_counts(
    rig_env: tuple[Rig, Env],
) -> None:
    """AC3: 1000 failures with two fingerprints through the record path of
    the runtime cause one turn, which shows both fingerprints with counts."""
    rig, env = rig_env
    agent = await rig.add_agent()
    rig.handler(
        agent,
        """
def handle(inv):
    if inv["data"]["n"] % 3:
        raise ValueError("odd")
    raise KeyError("even")
""",
    )
    for n in range(1000):
        outcome = await rig.invoke(agent, f"inv-{n}", data={"n": n})
        assert not outcome.ok
    assert env.starter.turns == []
    env.clock.now = datetime.now(UTC)
    [(_, wake, _)] = await env.turn()
    found = counts(wake)
    assert len(found) == 2
    assert sorted(found.values()) == [334, 666]
    for entry in wake.failures.values():
        assert entry.kind == "error"
        assert len(entry.invocation_ids) == 5
        assert entry.case is not None and "Error" in entry.case
        assert entry.first_at <= entry.last_at
    # The next tick starts no second turn (the minimum interval).
    await rig.invoke(agent, "inv-late", data={"n": 1})
    assert await env.turn() == []


async def test_attention_of_many_invocations_merges_into_one_entry(
    rig_env: tuple[Rig, Env],
) -> None:
    """AC9 through the record path of the runtime."""
    rig, env = rig_env
    agent = await rig.add_agent()
    rig.handler(
        agent,
        """
def handle(inv):
    return {"attention": "the flow sensor is stuck"}
""",
    )
    for n in range(30):
        assert (await rig.invoke(agent, f"inv-{n}")).ok
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["attention"]
    assert wake.attention["the flow sensor is stuck"].count == 30


async def test_a_failed_reload_and_a_restored_file_add_error_reasons(
    rig_env: tuple[Rig, Env],
) -> None:
    rig, env = rig_env
    agent = await rig.add_agent()
    rig.handler(agent, "def handle(inv):\n    return {}\n")
    assert (await rig.invoke(agent, "a")).ok
    rig.handler(agent, "import not_a_module\n")
    (rig.tree(agent) / "env/pyproject.toml").write_text("changed = true\n")
    assert await rig.runtime.reload(agent.id, "test") == "failed"
    wake = await env.pending(agent)
    kinds = {e.source for e in wake.failures.values()}
    assert kinds == {"protected_file", "reload"}
    assert "protected_file:env/pyproject.toml" in wake.failures


async def test_an_invalid_agent_toml_adds_an_error_reason(
    rig_env: tuple[Rig, Env],
) -> None:
    from hagent_app.code.declarations import DeclarationSync  # noqa: PLC0415

    rig, env = rig_env
    sync = DeclarationSync(
        rig.db,
        scheduler=lambda: None,
        outputs=lambda: None,
        tool_names=lambda _agent: frozenset(),
    )
    rig.runtime.parts = type(rig.runtime.parts)(
        **{
            name: getattr(rig.runtime.parts, name)
            for name in rig.runtime.parts.__dataclass_fields__
        }
        | {"declarations": lambda: sync}
    )
    agent = await rig.add_agent()
    rig.handler(agent, "def handle(inv):\n    return {}\n")
    rig.write(agent, "agent.toml", "entry = 3\n")
    assert (await rig.invoke(agent, "a")).ok
    wake = await env.pending(agent)
    assert "agent_toml:invalid" in wake.failures
    assert wake.failures["agent_toml:invalid"].source == "agent_toml"


class _Scheduler:
    """The scheduler part of the core check: no subscription, no schedule."""

    def tool_env(self) -> object:
        return object()


class _Outputs:
    async def specs(self, agent_id: str) -> dict[str, Any]:
        return {}


async def test_inputs_over_the_limit_start_an_error_turn(
    rig_env: tuple[Rig, Env],
) -> None:
    """TASK-83 AC3: a declaration of inputs past guardrails.max_outputs is
    refused. The last valid version stays, and an error turn shows the
    message."""
    from hagent_app.code.declarations import DeclarationSync  # noqa: PLC0415

    rig, env = rig_env
    sync = DeclarationSync(
        rig.db,
        scheduler=_Scheduler,  # type: ignore[arg-type]
        outputs=_Outputs,  # type: ignore[arg-type]
        tool_names=lambda _agent: frozenset(),
    )
    rig.runtime.parts = type(rig.runtime.parts)(
        **{
            name: getattr(rig.runtime.parts, name)
            for name in rig.runtime.parts.__dataclass_fields__
        }
        | {"declarations": lambda: sync}
    )
    agent = await rig.add_agent(guardrails={"max_outputs": 1})
    rig.handler(agent, "def handle(inv):\n    return {}\n")
    rig.write(
        agent,
        "agent.toml",
        "[inputs.a]\nplatform = 'button'\nname = 'A'\n"
        "[inputs.b]\nplatform = 'switch'\nname = 'B'\n",
    )
    assert (await rig.invoke(agent, "a")).ok
    assert await sync.last_valid(agent.id) is None
    [(_, wake, _)] = await env.turn()
    entry = wake.failures["agent_toml:invalid"]
    assert entry.source == "agent_toml"
    # The turn shows the location and the message of the check.
    assert entry.case is not None
    assert "inputs" in entry.case
    assert "at most 1 together (guardrails.max_outputs)" in entry.case


# ------------------------------------------------------------------ API


async def test_the_wake_routes(env: Env) -> None:
    from aiohttp.test_utils import TestClient, TestServer  # noqa: PLC0415
    from hagent_app.code.api import CodeApi  # noqa: PLC0415
    from hagent_app.http import HttpServer  # noqa: PLC0415

    agent = await env.agent()
    pipeline = await env.agent(kind="machine", name="Pipeline")
    await _fail_attempts(env, agent, "limit:wall:event", 3)
    await env.fail(agent, "exception:E:agent/a.py:f")
    ready: dict[str, Any] = {"db": None}
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(CodeApi(lambda: ready["db"], lambda: env.waker).routes())
    path = f"/api/agents/{agent.id}/wakes"
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.get(path)
        assert resp.status == 503
        ready["db"] = env.db
        resp = await client.get(path)
        assert resp.status == 200
        data = await resp.json()
        assert data["reasons"] == ["error"]
        assert [f["fingerprint"] for f in data["pending"]["failures"]] == [
            "limit:wall:event",
            "exception:E:agent/a.py:f",
        ]
        blocked = {f["fingerprint"]: f["blocked_at"] for f in data["fingerprints"]}
        assert blocked["limit:wall:event"] is not None
        assert data["turns"][0]["reasons"] == ["error"]
        assert data["turns"][0]["reloaded"] is True
        assert (data["running"], data["runner"]) == (False, True)
        resp = await client.get(f"/api/agents/{pipeline.id}/wakes")
        assert resp.status == 409
        resp = await client.get(f"/api/agents/{'0' * 32}/wakes")
        assert resp.status == 404
        unblock = f"{path}/unblock"
        resp = await client.post(unblock, json={"fingerprint": 3})
        assert resp.status == 400
        resp = await client.post(unblock, json={"fingerprint": "limit:wall:event"})
        assert resp.status == 200
        assert await resp.json() == {
            "fingerprint": "limit:wall:event",
            "blocked": False,
        }
        resp = await client.post(unblock, json={"fingerprint": "limit:wall:event"})
        assert resp.status == 404
        assert (await resp.json())["error"]["code"] == "not_blocked"
    assert env.waker.blocked(agent.id) == ()


# ------------------------------------------- review fixes of TASK-66.8.1


async def _running_turn(env: Env, agent: Agent, fp: str) -> asyncio.Event:
    """Merge a failure and start a turn that waits on the gate. Return the
    gate."""
    await env.fail(agent, fp)
    gate = env.starter.gate = asyncio.Event()
    await env.waker.tick()
    await asyncio.sleep(0)
    assert env.waker.running(agent.id)
    return gate


async def _row(env: Env, agent: Agent) -> wake_store.FingerprintRow:
    [row] = await env.db.run(lambda c: wake_store.fingerprints(c, agent.id))
    return row


async def test_a_failure_of_the_old_worker_before_adoption_fails_no_attempt(
    env: Env,
) -> None:
    """S1: the old worker runs while the new one starts. Its failures after
    the reload point do not fail the attempt; failures of invocations after
    the new worker took over do."""
    agent = await env.agent()
    fp = "exception:KeyError:agent/a.py:handle"
    gate = await _running_turn(env, agent, fp)
    await env.waker.reload_point(agent.id, "code_reload")
    # The new worker starts; the old worker fails again meanwhile.
    for _ in range(3):
        env.clock.advance(seconds=10)
        await env.fail(agent, fp)
    row = await _row(env, agent)
    assert (row.failed_attempts, row.adopted_at) == (0, None)
    assert row.attempt_at is not None
    # The new worker takes over. An invocation that started before that time
    # (it ran on the old worker) still does not count.
    env.clock.advance(seconds=10)
    adopted = env.clock.now
    await env.waker.adopted(agent.id, adopted.isoformat())
    await env.fail(agent, fp, at=adopted - timedelta(seconds=1))
    assert (await _row(env, agent)).failed_attempts == 0
    # An invocation of the new worker fails the attempt.
    env.clock.advance(seconds=1)
    await env.fail(agent, fp)
    row = await _row(env, agent)
    assert (row.failed_attempts, row.attempt_at) == (1, None)
    gate.set()
    await env.waker.idle()


async def test_reloads_that_the_turn_does_not_make_start_no_attempt(
    env: Env,
) -> None:
    """S1: a reload at the end of the worker life, at app start, or after a
    core or environment change starts no fix attempt."""
    agent = await env.agent()
    fp = "exception:KeyError:agent/a.py:handle"
    gate = await _running_turn(env, agent, fp)
    for reason in ("life", "app_start", "core_change", "environment"):
        await env.waker.reload_point(agent.id, reason)
        await env.waker.adopted(agent.id, env.clock.now.isoformat())
    env.clock.advance(seconds=1)
    await env.fail(agent, fp)
    # No fix attempt starts. The failure after the delivery still counts
    # the issues turn as a turn without a fix (review S2).
    row = await _row(env, agent)
    assert (row.attempt_at, row.failed_attempts, row.shown_count) == (None, 1, 1)
    assert env.waker.blocked(agent.id) == ()
    gate.set()
    await env.waker.idle()
    [*_, first] = await env.db.run(lambda c: wake_store.list_turns(c, agent.id))
    assert first["reloaded"] is False


def test_each_part_of_a_fingerprint_has_a_length_limit() -> None:
    """S2: agent code controls the class, file and function names. Each
    part has a limit, so the unblock route (1000 characters) takes each
    fingerprint, and the same text gives the same fingerprint."""
    long = "a" * 5000
    frames = [["/code/src/" + long, "f" * 5000]]
    fingerprints = [
        exception_fingerprint("E" * 5000, frames, "event"),
        exception_fingerprint("E" * 5000, [], "k" * 5000),
        import_fingerprint("E" * 5000, frames),
        invalid_fingerprint([ResultError("c" * 5000, ("x" * 5000,), "")]),
    ]
    for fingerprint in fingerprints:
        assert len(fingerprint) < 1000
        assert all(len(part) <= MAX_FINGERPRINT_PART for part in fingerprint.split(":"))
    assert exception_fingerprint("E" * 5000, frames, "event") == fingerprints[0]
    other = exception_fingerprint("E" * 4999 + "F", frames, "event")
    assert other != fingerprints[0]
    # Line breaks and backticks go; a short name stays as it is.
    assert exception_fingerprint("A`b\nc", [], "event") == "exception:A_b_c:event"
    assert (
        exception_fingerprint("KeyError", [["/code/src/a.py", "f"]], "event")
        == "exception:KeyError:a.py:f"
    )


async def test_a_failure_alone_writes_no_fingerprint_row(env: Env) -> None:
    """S3: a row starts only at the first delivery (TASK-82.4), and each
    agent keeps at most a fixed count of rows."""
    agent = await env.agent()
    for n in range(300):
        await env.fail(agent, f"exception:E{n}:agent/a.py:f")
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []
    assert len((await env.pending(agent)).failures) == 50

    def fill(conn: Any) -> None:
        for n in range(wake_store.MAX_FINGERPRINT_ROWS + 20):
            wake_store.put_fingerprint(
                conn,
                wake_store.FingerprintRow(
                    agent.id, f"old{n:03}", failed_attempts=1, last_at=f"2026-{n:03}"
                ),
            )
        wake_store.put_fingerprint(
            conn,
            wake_store.FingerprintRow(
                agent.id, "blocked", blocked_at="x", last_at="2000"
            ),
        )

    await env.db.run(fill)
    env.starter.reload = env.waker
    assert len(await env.turn()) == 1

    def count(conn: Any) -> list[str]:
        return [
            r[0]
            for r in conn.execute(
                "SELECT fingerprint FROM code_fingerprints WHERE agent_id = ?",
                (agent.id,),
            )
        ]

    names = await env.db.run(count)
    assert len(names) == wake_store.MAX_FINGERPRINT_ROWS
    # The blocked row and the 50 open attempts of the turn stay; the oldest
    # other rows went.
    assert "blocked" in names
    assert sum(n.startswith("exception:") for n in names) == 50
    assert "old000" not in names
    # The API shows each blocked row and at most 100 others.
    state = await env.waker.state(agent.id)
    assert len(state["fingerprints"]) == wake_store.MAX_SHOWN_FINGERPRINTS + 1
    assert state["fingerprints"][0]["fingerprint"] == "blocked"


async def test_a_quiet_fix_attempt_ends_as_a_success(env: Env) -> None:
    """S5: no failure for 24 hours after the new worker took over ends the
    attempt as a success; the count of failed attempts goes back to 0, so
    incidents months apart do not add up to a repair issue."""
    agent = await env.agent()
    fp = "exception:KeyError:agent/a.py:handle"
    env.starter.reload = env.waker
    await env.fail(agent, fp)
    await env.turn()
    env.clock.advance(minutes=1)
    await env.fail(agent, fp)  # attempt 1 fails
    assert (await _row(env, agent)).failed_attempts == 1
    env.clock.advance(hours=2)
    await env.turn()  # attempt 2 starts
    # A month later the same fingerprint comes back: a new incident, not a
    # failed attempt.
    env.clock.advance(days=30)
    await env.fail(agent, fp)
    assert env.waker.blocked(agent.id) == ()
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []
    # The sweep of the schedule check ends a quiet attempt too.
    await env.turn()
    assert (await _row(env, agent)).attempt_at is not None
    env.clock.advance(hours=23)
    await env.waker.check_attempts()
    assert len(await env.db.run(lambda c: wake_store.fingerprints(c, agent.id))) == 1
    env.clock.advance(hours=2)
    await env.waker.check_attempts()
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []
    # A failed attempt with no new attempt after it ages out too: its count
    # does not add to an incident a month later.
    await env.fail(agent, fp)
    await env.turn()
    env.clock.advance(minutes=1)
    await env.fail(agent, fp)
    row = await _row(env, agent)
    assert (row.failed_attempts, row.attempt_at) == (1, None)
    env.starter.reload = None
    env.clock.advance(hours=2)
    await env.turn()  # no reload: no new attempt
    env.clock.advance(hours=25)
    await env.waker.check_attempts()
    assert await env.db.run(lambda c: wake_store.fingerprints(c, agent.id)) == []


async def test_a_failed_turn_puts_its_chat_back(env: Env) -> None:
    """S6: a failed turn puts its chat messages back.
    The next tick retries them, not the end of the failed turn. A runner
    that always fails stops after MAX_REQUEUES retries."""
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(ok=False, error="provider down")
    await env.waker.chat(agent.id, {"text": "hello"})
    await env.waker.idle()
    # The chat turn starts at once; the failed turn starts no retry itself.
    assert len(env.starter.turns) == 1
    assert (await env.pending(agent)).chat == [{"text": "hello"}]
    for _ in range(MAX_REQUEUES + 3):
        env.clock.advance(seconds=30)
        await env.turn()
    assert len(env.starter.turns) == MAX_REQUEUES + 1
    for _, wake, _ in env.starter.turns:
        assert wake.chat == [{"text": "hello"}]
    assert (await env.pending(agent)).empty()
    # A turn that ends ok resets the count.
    env.starter.outcome = TurnOutcome()
    await env.waker.chat(agent.id, {"text": "again"})
    await env.waker.idle()
    assert len(env.starter.turns) == MAX_REQUEUES + 2


async def test_failed_error_turns_do_not_spend_the_retries_of_a_chat(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S6: only failed turns with chat messages count
    toward MAX_REQUEUES. The test lowers MAX_REQUEUES, so that more failed
    error turns than MAX_REQUEUES run."""
    requeues = 2
    monkeypatch.setattr(waker_module, "MAX_REQUEUES", requeues)
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(ok=False, error="provider down")
    for _ in range(requeues + 2):
        env.clock.advance(hours=2)
        await env.fail(agent, "limit:wall:event")
        assert len(await env.turn()) == 1
    before = len(env.starter.turns)
    await env.waker.chat(agent.id, {"text": "r1"})
    await env.waker.idle()
    assert len(env.starter.turns) == before + 1
    assert (await env.pending(agent)).chat == [{"text": "r1"}]


async def test_a_failed_turn_keeps_the_order_of_the_items(env: Env) -> None:
    """S6: the items of the failed turn come before the items that arrived
    during it."""
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    env.starter.outcome = TurnOutcome(ok=False)
    await env.waker.chat(agent.id, {"text": "r1"})
    for _ in polls():
        if env.starter.turns:
            break
        await asyncio.sleep(0.001)
    await env.waker.chat(agent.id, {"text": "r2"})
    env.starter.gate.set()
    await env.waker.idle()
    env.starter.gate = None
    for _ in range(MAX_REQUEUES):
        env.clock.advance(seconds=30)
        await env.turn()
    [(_, first, _), *retries] = env.starter.turns
    assert first.chat == [{"text": "r1"}]
    assert retries
    for _, wake, _ in retries:
        assert wake.chat == [{"text": "r1"}, {"text": "r2"}]


async def test_an_interrupted_turn_puts_its_chat_back(tmp_path: Path) -> None:
    """S6: an app stop during a turn, and a turn that the last app run left
    running, put the chat back into the pending wake."""
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path)
    await env.waker.load()
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    await env.waker.chat(agent.id, {"text": "hello"})
    for _ in polls():
        if env.starter.turns:
            break
        await asyncio.sleep(0.001)
    assert env.waker.running(agent.id)
    await env.waker.close()
    assert (await env.pending(agent)).chat == [{"text": "hello"}]
    # The last app run left a turn running (no cancel ran).
    wake = Wake()
    wake.add_chat({"text": "r1"})

    def leave(conn: Any) -> None:
        wake_store.save(conn, agent.id, wake_store.WakeRow(Wake(), None, None), "t")
        wake_store.start_turn(conn, agent.id, env.clock.now.isoformat(), wake)
        conn.commit()

    await db.run(leave)
    again = _make_env(db, tmp_path, bind=False)
    await again.waker.load()
    pending = await again.pending(agent)
    assert pending.chat == [{"text": "r1"}]
    statuses = [
        t["status"] for t in await db.run(lambda c: wake_store.list_turns(c, agent.id))
    ]
    assert statuses == ["interrupted", "interrupted"]
    await again.waker.close()
    await db.close()


async def test_the_turn_route_gives_one_turn_with_its_wake(env: Env) -> None:
    """S7: the wake state leaves the wake of each turn out; a route gives
    one turn with its wake."""
    from aiohttp.test_utils import TestClient, TestServer  # noqa: PLC0415
    from hagent_app.code.api import CodeApi  # noqa: PLC0415
    from hagent_app.http import HttpServer  # noqa: PLC0415

    agent = await env.agent()
    other = await env.agent(name="Other")
    await env.waker.trigger(agent.id, {"id": "r1"})
    [(_, _, turn_id)] = await env.turn()
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(CodeApi(lambda: env.db, lambda: env.waker).routes())
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.get(f"/api/agents/{agent.id}/wakes")
        [turn] = (await resp.json())["turns"]
        assert "wake" not in turn
        resp = await client.get(f"/api/agents/{agent.id}/wakes/turns/{turn_id}")
        assert resp.status == 200
        data = await resp.json()
        assert data["id"] == turn_id
        assert data["wake"]["triggers"] == [{"id": "r1"}]
        resp = await client.get(f"/api/agents/{other.id}/wakes/turns/{turn_id}")
        assert resp.status == 404
        assert (await resp.json())["error"]["code"] == "turn_not_found"


# ------------------------------------------- reasons into a running turn (80.3)


@dataclass
class InboxStarter(Starter):
    """A fake runner that asks for new reasons once, after ``ready``, as
    the runner does before a model request."""

    ready: asyncio.Event = field(default_factory=asyncio.Event)
    joined: list[Wake | None] = field(default_factory=list)
    waker: Waker | None = None

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        self.turns.append((agent.id, wake, turn_id))
        await self.ready.wait()
        assert self.waker is not None
        self.joined.append(await self.waker.deliver(agent.id, turn_id))
        return self.outcome


def _inbox(env: Env) -> InboxStarter:
    starter = InboxStarter(outcome=TurnOutcome(reply="the answer"), waker=env.waker)
    env.waker.starter = starter
    env.starter = starter
    return starter


async def test_a_chat_message_during_a_turn_joins_the_turn(env: Env) -> None:
    starter = _inbox(env)
    agent = await env.agent()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    assert env.waker.running(agent.id)
    future = await env.waker.send_chat(agent.id, "inv-1", "how warm is it?")
    starter.ready.set()
    await env.waker.idle()
    [joined] = starter.joined
    assert joined is not None
    assert [m["text"] for m in joined.chat] == ["how warm is it?"]
    # One turn handled both reasons, and the chat has its answer.
    [(_, wake, turn_id)] = starter.turns
    assert wake.kinds() == ["trigger", "chat"]
    reply = await future
    assert (reply.ok, reply.text, reply.turn_id) == (True, "the answer", turn_id)
    assert (await env.pending(agent)).empty()
    row = await env.waker.turn(agent.id, turn_id)
    assert row is not None
    assert row["reasons"] == ["trigger", "chat"]
    links = await env.db.run(
        lambda c: c.execute(
            "SELECT chat_invocation_id, turn_id FROM code_turn_chats"
        ).fetchall()
    )
    assert [tuple(r) for r in links] == [("inv-1", turn_id)]
    source = await env.db.run(
        lambda c: c.execute(
            "SELECT source FROM invocations WHERE id = ?",
            (f"code-{agent.id}-{turn_id}",),
        ).fetchone()
    )
    assert source[0] == "wake:trigger+chat"


async def test_failures_join_a_running_turn_only_within_the_pacing(
    env: Env,
) -> None:
    starter = _inbox(env)
    agent = await env.agent()
    # An issues turn 1 minute ago holds the interval.
    await env.fail(agent, "x")
    starter.ready.set()
    assert len(await env.turn()) == 1
    starter.ready.clear()
    env.clock.advance(minutes=1)
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    await env.fail(agent, "a")
    await env.waker.warnings(agent.id, [_warning("log:w", env.clock.now)])
    starter.ready.set()
    await env.waker.idle()
    # The warning joins the running turn; the failure waits.
    [*_, joined] = starter.joined
    assert joined is not None
    assert joined.kinds() == ["warning"]
    assert "a" in (await env.pending(agent)).failures


async def test_a_failed_turn_puts_back_the_chat_that_joined_it(env: Env) -> None:
    starter = _inbox(env)
    starter.outcome = TurnOutcome(ok=False, error="boom")
    agent = await env.agent()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    await env.waker.send_chat(agent.id, "inv-1", "hello")
    starter.ready.set()
    await env.waker.idle()
    pending = await env.pending(agent)
    assert [m["invocation_id"] for m in pending.chat] == ["inv-1"]


async def test_deliver_for_a_turn_that_does_not_run_takes_nothing(env: Env) -> None:
    agent = await env.agent()
    await env.waker.trigger(agent.id, {"id": "r1"})
    assert await env.waker.deliver(agent.id, 99) is None
    assert not (await env.pending(agent)).empty()


def test_a_merge_adds_the_reasons_of_another_wake() -> None:
    mine = Wake()
    mine.add_failure(Failure("a", "error", "2026-11-01T08:00:00+00:00"))
    mine.add_attention("look", "2026-11-01T08:00:00+00:00", "i1")
    other = Wake()
    other.add_failure(Failure("a", "error", "2026-11-01T09:00:00+00:00", case="new"))
    other.add_failure(Failure("b", "invalid_result", "2026-11-01T09:00:00+00:00"))
    other.add_attention("look", "2026-11-01T09:00:00+00:00", "i2")
    other.add_chat({"invocation_id": "c1"})
    other.add_trigger({"id": "wake", "due_at": "x"})
    mine.merge(other)
    assert mine.failures["a"].count == 2
    assert mine.failures["a"].case == "new"
    assert mine.failures["b"].count == 1
    assert mine.attention["look"].count == 2
    assert mine.attention["look"].invocation_ids == ["i1", "i2"]
    assert mine.kinds() == [
        "trigger",
        "error",
        "invalid_result",
        "attention",
        "chat",
    ]


def test_an_old_request_decision_of_a_stored_wake_is_ignored() -> None:
    """TASK-159 removed the change requests, so ``request_decision`` has no
    producer. A wake stored before holds the key ``request_decisions``: it
    loads with no reason and no error, and it writes the key no more."""
    old = Wake.from_data({"request_decisions": [{"request_id": "r1"}]})
    assert old.empty()
    assert old.to_data() == {}
    mixed = Wake.from_data(
        {"request_decisions": [{"request_id": "r1"}], "chat": [{"text": "hi"}]}
    )
    assert mixed.kinds() == ["chat"]


# ------------------------------------------------- resume of a stopped turn (80.4)


async def test_an_app_stop_during_a_turn_resumes_it_in_the_next_app_run(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    first = _make_env(db, tmp_path)
    await first.waker.load()
    agent = await first.agent()
    first.starter.gate = asyncio.Event()
    await first.waker.chat(agent.id, {"text": "r1"})
    for _ in polls():
        if first.starter.turns:
            break
        await asyncio.sleep(0.001)
    [(_, _, turn_id)] = first.starter.turns
    await first.waker.close()
    second = _make_env(db, tmp_path)
    await second.waker.load()
    try:
        resume = (await second.pending(agent)).resume
        assert resume is not None
        assert (resume["turn_id"], resume["cause"], resume["attempt"]) == (
            turn_id,
            "interrupted",
            1,
        )
        [(_, wake, _)] = await second.turn()
        assert wake.kinds() == ["chat", "resume"]
    finally:
        await second.waker.close()
        await db.close()


async def test_a_crash_during_a_turn_resumes_it(tmp_path: Path) -> None:
    """The app stopped with no clean close: the next start finds the
    running turn and adds the resume reason."""
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path)
    agent = await env.agent()
    wake = Wake()
    wake.add_trigger({"id": "wake", "due_at": START.isoformat()})
    turn_id = await db.run(
        lambda c: wake_store.start_turn(c, agent.id, START.isoformat(), wake)
    )
    await env.waker.load()
    try:
        resume = (await env.pending(agent)).resume
        assert resume is not None
        assert (resume["turn_id"], resume["cause"]) == (turn_id, "interrupted")
    finally:
        await env.waker.close()
        await db.close()


async def test_a_budget_stop_resumes_when_the_budget_is_free(env: Env) -> None:
    agent = await env.agent()
    left = [Decimal(1)]

    async def budget_left(_agent_id: str) -> Decimal | None:
        return left[0]

    env.waker.parts.budget_left = budget_left
    env.starter.outcome = TurnOutcome(ok=False, error="spent", held=True)
    await env.waker.trigger(agent.id, {"id": "r1"})
    [(_, _, turn_id)] = await env.turn()
    resume = (await env.pending(agent)).resume
    assert resume is not None
    assert (resume["turn_id"], resume["cause"]) == (turn_id, "budget")
    # The budget stays spent: no turn starts.
    left[0] = Decimal(0)
    env.clock.advance(minutes=30)
    assert await env.turn() == []
    # The budget is free again: the turn resumes.
    left[0] = Decimal(1)
    env.starter.outcome = TurnOutcome()
    [(_, wake, _)] = await env.turn()
    assert "resume" in wake.kinds()
    assert (await env.pending(agent)).empty()


QUOTA = TurnOutcome(
    ok=False, error="ModelQuotaExceededError: spend limit", unavailable=True
)


async def _provider_stop(env: Env, agent: Agent) -> dict[str, Any]:
    """The ``resume`` reason of the pending wake after a provider stop."""
    resume = (await env.pending(agent)).resume
    assert resume is not None
    assert resume["cause"] == "provider"
    return resume


async def test_a_provider_stop_keeps_the_reasons_and_waits(env: Env) -> None:
    """TASK-169: a turn that a spent provider quota stops puts each of its
    reasons back. No turn starts before ``retry_at``, also not for a new
    reason. The wait doubles with each stop in a row, up to one hour. The
    stops do not count toward MAX_REQUEUES, so the chat message stays."""
    agent = await env.agent()
    env.starter.outcome = QUOTA
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.chat(agent.id, {"text": "hello"})
    [(_, first, turn_id)] = await env.turn()
    assert first.triggers and first.chat
    pending = await env.pending(agent)
    assert list(pending.triggers) == ["r1"]
    assert pending.chat == [{"text": "hello"}]
    resume = await _provider_stop(env, agent)
    assert (resume["turn_id"], resume["retries"], resume["attempt"]) == (
        turn_id,
        1,
        1,
    )
    assert resume["retry_at"] == (env.clock.now + timedelta(minutes=1)).isoformat()
    [(error,)] = await env.db.run(
        lambda c: c.execute(
            "SELECT error FROM code_turns WHERE id = ?", (turn_id,)
        ).fetchall()
    )
    assert error.startswith(wake_store.PROVIDER_PREFIX)
    # Before retry_at: no turn, also not for a new trigger.
    env.clock.advance(seconds=30)
    await env.waker.trigger(agent.id, {"id": "r2"})
    assert await env.turn() == []
    assert env.waker._state(agent.id).held == PROVIDER_HELD
    # Each stop in a row doubles the wait, up to one hour.
    waits = []
    for _ in range(MAX_REQUEUES + 2):
        retry_at = datetime.fromisoformat(
            (await _provider_stop(env, agent))["retry_at"]
        )
        env.clock.now = retry_at - timedelta(seconds=1)
        assert await env.turn() == []
        before = env.clock.now
        env.clock.now = retry_at
        [(_, wake, _)] = await env.turn()
        assert set(wake.triggers) == {"r1", "r2"}
        assert wake.chat == [{"text": "hello"}]
        waits.append(
            datetime.fromisoformat((await _provider_stop(env, agent))["retry_at"])
            - env.clock.now
        )
        assert before < env.clock.now
    assert waits[:3] == [timedelta(minutes=m) for m in (2, 4, 8)]
    assert max(waits) == timedelta(hours=1)
    assert (await _provider_stop(env, agent))["retries"] == MAX_REQUEUES + 3
    # The provider accepts the calls again: the next turn ends ok and
    # takes each reason.
    env.starter.outcome = TurnOutcome()
    env.clock.now = datetime.fromisoformat(
        (await _provider_stop(env, agent))["retry_at"]
    )
    [(_, wake, _)] = await env.turn()
    assert set(wake.triggers) == {"r1", "r2"}
    assert wake.chat == [{"text": "hello"}]
    assert wake.resume is not None
    assert wake.resume["cause"] == "provider"
    assert (await env.pending(agent)).empty()


async def test_a_provider_stop_waits_for_the_retry_after(env: Env) -> None:
    agent = await env.agent()
    env.starter.outcome = replace(QUOTA, retry_after=600)
    await env.waker.trigger(agent.id, {"id": "r1"})
    assert len(await env.turn()) == 1
    resume = await _provider_stop(env, agent)
    assert resume["retry_at"] == (env.clock.now + timedelta(minutes=10)).isoformat()
    # A wait above the cap stops at the cap.
    assert provider_wait(1, 10 * 3600) == timedelta(hours=1)
    assert provider_wait(3) == timedelta(minutes=4)


async def test_a_failed_turn_of_another_cause_does_not_wait(env: Env) -> None:
    """Only a provider quota or rate limit waits: another failure keeps the
    old rule (the chat goes back, the trigger goes, no resume)."""
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(ok=False, error="boom")
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.chat(agent.id, {"text": "hello"})
    assert len(await env.turn()) == 1
    pending = await env.pending(agent)
    assert pending.triggers == {}
    assert pending.resume is None
    assert pending.chat == [{"text": "hello"}]


BUDGET_STOP = TurnOutcome(ok=False, error="spent", held=True)


@pytest.mark.parametrize(
    ("stop", "cause"), [(QUOTA, "provider"), (BUDGET_STOP, "budget")]
)
@pytest.mark.parametrize("snapshot", [True, False])
async def test_a_stop_restores_the_reasons_by_the_snapshot(
    env: Env, stop: TurnOutcome, cause: str, snapshot: bool
) -> None:
    """Review B1 of TASK-169: a provider stop or a budget stop whose run
    left a complete snapshot puts back only its chat messages. The next
    turn continues from that snapshot, and its history already holds the
    trigger. A stop with no snapshot puts back each reason."""
    agent = await env.agent()
    env.starter.outcome = replace(stop, snapshot=snapshot)
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.chat(agent.id, {"text": "hello"})
    [(_, first, turn_id)] = await env.turn()
    assert first.triggers and first.chat
    pending = await env.pending(agent)
    assert pending.chat == [{"text": "hello"}]
    assert list(pending.triggers) == ([] if snapshot else ["r1"])
    assert pending.resume is not None
    assert (pending.resume["turn_id"], pending.resume["cause"]) == (turn_id, cause)


class _NoKeys:
    def key(self, _provider: Any) -> None:
        return None


# gpt-4o-mini input costs USD 0.15 per million tokens.
_MILLION = TokenUsage(input_tokens=1_000_000)


class _Estimates:
    """The estimator of the budget check (TASK-164), as the conversation
    runner behaves: an agent has an estimate only after one of its turns
    sent a model request, ok or refused. Each turn of the fake starter of
    ``_meter_env`` does (``ran``). ``seen`` gives an agent the shape of a
    turn from before the test. The estimate is what a turn reserves (USD
    0.15), or the amount that ``seen`` gives. The waker adds the margin.
    ``checked`` and ``models`` record each estimate and its model choice.
    ``during`` runs inside each estimate (a race, review N1)."""

    def __init__(self, meter: Meter) -> None:
        self.meter = meter
        self.pusd: dict[str, int] = {}
        self.checked: list[str] = []
        self.models: list[Mapping[str, Any] | None] = []
        self.during: Callable[[], Awaitable[None]] | None = None

    def seen(self, agent_id: str, usd: str | None = None) -> None:
        self.pusd[agent_id] = (
            self.meter.estimate(_meter_spec(agent_id), _MILLION)[0]
            if usd is None
            else to_pusd(Decimal(usd))
        )

    def ran(self, agent_id: str) -> None:
        if agent_id not in self.pusd:
            self.seen(agent_id)

    async def next_call_pusd(
        self, agent: Agent, model: Mapping[str, Any] | None
    ) -> int | None:
        self.checked.append(agent.id)
        self.models.append(model)
        if self.during is not None:
            await self.during()
        return self.pusd.get(agent.id)

    def forget(self, agent_id: str) -> None:
        self.pusd.pop(agent_id, None)


def _meter_env(env: Env, **config: Any) -> Meter:
    """Bind a real meter to the waker as the app does (TASK-131): each turn
    reserves USD 0.15, and ``budget_left`` is 0 while a budget of the agent
    is spent. The budget check of the holds (TASK-164) uses the meter and
    an ``_Estimates`` (``_estimates``)."""
    meter = Meter(env.db, ProvidersConfig(**config), PriceTable(), _NoKeys(), env.clock)

    async def budget_left(agent_id: str) -> Decimal | None:
        if await meter.spent_budgets(agent_id):
            return Decimal(0)
        return (await meter.budget_state(agent_id)).remaining_usd

    estimates = _Estimates(meter)

    async def starter(agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        env.starter.turns.append((agent.id, wake, turn_id))
        estimates.ran(agent.id)
        try:
            async with meter.call(_meter_spec(agent.id), _MILLION) as call:
                call.complete(_MILLION)
        except BudgetExceededError as err:
            return TurnOutcome(ok=False, error=str(err), held=True)
        return TurnOutcome()

    env.waker.parts.budget_left = budget_left
    env.waker.parts.holds = meter
    env.waker.estimator = estimates
    env.waker.starter = starter
    return meter


def _estimates(env: Env) -> _Estimates:
    found = env.waker.estimator
    assert isinstance(found, _Estimates)
    return found


def _meter_spec(agent_id: str | None) -> CallSpec:
    return CallSpec(agent_id, "openai", "chat", "gpt-4o-mini", "openai")


async def _turn_rows(env: Env, agent: Agent) -> int:
    return int(
        await env.db.run(
            lambda c: c.execute(
                "SELECT COUNT(*) FROM code_turns WHERE agent_id = ?", (agent.id,)
            ).fetchone()[0]
        )
    )


async def test_a_small_budget_rest_starts_no_failed_turns(env: Env) -> None:
    """TASK-131: the rest of the agent budget is above 0 but below the first
    reservation of a turn. One turn fails; while the budget stays spent no
    other turn row starts; a higher budget starts the resume once."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=0.20)
    async with meter.call(_meter_spec(agent.id), _MILLION) as call:
        call.complete(_MILLION)  # USD 0.15 of 0.20
    await env.waker.trigger(agent.id, {"id": "r1"})
    assert len(await env.turn()) == 1
    assert (await env.pending(agent)).resume is not None
    # The budget checks (TASK-164) find that the next turn does not fit.
    for _ in range(12):
        env.clock.advance(minutes=5)
        assert await env.turn() == []
    assert await _turn_rows(env, agent) == 1
    assert _estimates(env).checked == [agent.id, agent.id]
    # The operator raises the budget of the agent.
    meter.set_agent_budgets({agent.id: 1.0})
    [(_, wake, _)] = await env.turn()
    assert "resume" in wake.kinds()
    assert await _turn_rows(env, agent) == 2
    assert (await env.pending(agent)).empty()


async def test_a_spent_installation_budget_starts_no_failed_turns(
    env: Env,
) -> None:
    """TASK-131: the installation budget is spent by another agent. The
    agent budget has money left, but no turn row starts until the new
    budget day."""
    agent = await env.agent()
    meter = _meter_env(
        env, agent_daily_budget_usd=1.0, installation_daily_budget_usd=0.20
    )
    # Another agent of the same harness spends the harness budget.
    other = await env.agent(name="Other")
    async with meter.call(_meter_spec(other.id), _MILLION) as call:
        call.complete(_MILLION)
    await env.waker.trigger(agent.id, {"id": "r1"})
    assert len(await env.turn()) == 1
    for _ in range(12):
        env.clock.advance(minutes=5)
        assert await env.turn() == []
    assert await _turn_rows(env, agent) == 1
    env.clock.advance(days=1)
    [(_, wake, _)] = await env.turn()
    assert "resume" in wake.kinds()
    assert await env.turn() == []
    assert await _turn_rows(env, agent) == 2


async def _stale_hold(
    env: Env, meter: Meter, payer: str | None, needed_usd: str
) -> None:
    """Store a refusal of the budget of ``payer`` (an agent, or ``None`` for
    the code harness, TASK-208.4) that needed ``needed_usd``, as a refusal under an
    older, higher estimate or of a larger call did (TASK-164)."""
    day = meter.today()
    now = env.clock().isoformat()
    needed = to_pusd(Decimal(needed_usd))
    key = "harness:code" if payer is None else f"agent:{payer}"
    await env.db.run(
        lambda c: c.execute(
            "INSERT INTO budget_holds (payer, budget_day, needed_pusd, held_at)"
            " VALUES (?, ?, ?, ?)",
            (key, day, needed, now),
        )
    )


async def _chat_rows(env: Env, agent: Agent) -> int:
    return int(
        await env.db.run(
            lambda c: c.execute(
                "SELECT COUNT(*) FROM code_chat_posts WHERE agent_id = ?",
                (agent.id,),
            ).fetchone()[0]
        )
    )


async def _held_until_check(env: Env, agent: Agent) -> None:
    """No turn row and no budget check until ``HOLD_CHECK_INTERVAL``."""
    for _ in range(5):
        assert await env.turn() == []
        env.clock.advance(minutes=5)
    assert await env.turn() == []
    assert await _turn_rows(env, agent) == 0
    assert _estimates(env).checked == []
    env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()) - 25 * 60)


async def _hold_row(env: Env, payer: str | None) -> tuple[int, str] | None:
    key = "harness:code" if payer is None else f"agent:{payer}"
    row = await env.db.run(
        lambda c: c.execute(
            "SELECT needed_pusd, held_at FROM budget_holds WHERE payer = ?", (key,)
        ).fetchone()
    )
    return None if row is None else (int(row[0]), str(row[1]))


def _with_margin(usd: str) -> Decimal:
    """The estimate of ``usd`` with the margin of the waker (review N5)."""
    return Decimal(usd) * (100 + NEXT_CALL_MARGIN_PERCENT) / 100


async def test_a_budget_check_clears_a_stale_hold_and_the_turn_starts(
    env: Env,
) -> None:
    """TASK-164, the live case: a refusal of today needed more than the
    whole rest (USD 0.85), but the next turn needs USD 0.15 (with the
    margin, 0.165). The hold stays until the budget check. The check starts
    no turn: it clears the hold, and then the turn starts and fits."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    _estimates(env).seen(agent.id)
    async with meter.call(_meter_spec(agent.id), _MILLION) as call:
        call.complete(_MILLION)  # USD 0.15 of 1.00
    await _stale_hold(env, meter, agent.id, "2.00")
    await env.waker.trigger(agent.id, {"id": "r1"})
    await _held_until_check(env, agent)
    await env.waker.check_holds([agent.id])
    assert _estimates(env).checked == [agent.id]
    # A trigger has no model choice: the model of the definition.
    assert _estimates(env).models == [None]
    assert await meter.spent_budgets(agent.id) == []
    assert await _turn_rows(env, agent) == 0
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["trigger"]
    assert (await env.pending(agent)).empty()


async def test_a_budget_check_keeps_a_hold_that_still_does_not_fit(
    env: Env,
) -> None:
    """TASK-164: the next turn still does not fit. The check keeps the hold
    with the new estimate. No turn row starts, and the chat gets no new
    message: a held chat message stays pending. The check prices the model
    of the chat message (review S2)."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=0.20)
    _estimates(env).seen(agent.id)
    async with meter.call(_meter_spec(agent.id), _MILLION) as call:
        call.complete(_MILLION)  # USD 0.15 of 0.20
    await _stale_hold(env, meter, agent.id, "2.00")
    choice = {"provider": "openai", "model": "gpt-4o-mini", "reasoning_effort": "low"}
    future = await env.waker.send_chat(agent.id, "inv-1", "hello", model=choice)
    await env.waker.idle()
    chats = await _chat_rows(env, agent)
    await _held_until_check(env, agent)
    for _ in range(MAX_REQUEUES + 3):
        assert await env.turn() == []
        env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()))
    assert await env.turn() == []
    assert len(_estimates(env).checked) == MAX_REQUEUES + 4
    assert _estimates(env).models[0] == choice
    [spent] = await meter.spent_budgets(agent.id)
    assert spent.needed_usd == _with_margin("0.15")
    assert await _turn_rows(env, agent) == 0
    assert await _chat_rows(env, agent) == chats
    assert not future.done()
    assert len((await env.pending(agent)).chat) == 1
    # A higher budget frees the message at once, with no check.
    meter.set_agent_budgets({agent.id: 1.0})
    [(_, wake, _)] = await env.turn()
    assert "chat" in wake.kinds()
    assert (await future).ok


async def test_a_budget_check_clears_a_hold_of_an_ancestor(env: Env) -> None:
    """TASK-164: the parent budget holds a sub-agent. The check estimates
    the next call of the sub-agent against the parent budget. The store
    makes no code sub-agent today; the test sets the parent directly, as
    the TASK-142 tests do, because the meter and the check are generic."""
    parent = await env.agent()
    child = await env.agent(name="child")
    await env.db.run(
        lambda c: c.execute(
            "UPDATE agents SET parent_agent_id = ? WHERE id = ?", (parent.id, child.id)
        )
    )
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    _estimates(env).seen(child.id)
    await _stale_hold(env, meter, parent.id, "2.00")
    await env.waker.trigger(child.id, {"id": "r1"})
    await _held_until_check(env, child)
    [(agent_id, _, _)] = await env.turn()
    assert agent_id == child.id
    assert _estimates(env).checked == [child.id]
    assert await meter.spent_budgets(child.id) == []


async def test_a_budget_check_of_the_installation_waits_for_the_sum_of_the_calls(
    env: Env,
) -> None:
    """TASK-164: an installation hold stops two agents. The check clears it
    only when the next calls of both fit together (re-review S1: the same
    tick starts both), so no turn starts only to be refused. The trade-off
    (review N3): the small agent waits behind the large one."""
    small = await env.agent()
    large = await env.agent(name="large")
    meter = _meter_env(
        env, agent_daily_budget_usd=5.0, installation_daily_budget_usd=1.0
    )
    await _stale_hold(env, meter, None, "2.00")
    estimates = _estimates(env)
    estimates.seen(small.id)
    estimates.seen(large.id, "1.50")
    await env.waker.trigger(small.id, {"id": "r1"})
    await env.waker.trigger(large.id, {"id": "r2"})
    await _held_until_check(env, small)
    assert await env.turn() == []
    assert sorted(estimates.checked) == sorted([small.id, large.id])
    [spent] = await meter.spent_budgets(small.id)
    assert spent.scope == "installation"
    assert spent.needed_usd == _with_margin("1.50") + _with_margin("0.15")
    # The large agent no longer needs as much: the next check clears it.
    estimates.seen(large.id, "0.50")
    env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()))
    started = {agent_id for agent_id, _, _ in await env.turn()}
    assert started == {small.id, large.id}


async def test_calls_that_each_fit_but_not_together_keep_a_shared_hold(
    env: Env,
) -> None:
    """Re-review S1: the next call of each agent fits the rest of the
    installation budget, but the same tick starts both turns, and both
    first calls reserve before one ends. Their sum does not fit, so the
    hold stays with the sum as the needed amount, and no turn starts. The
    hold clears when the sum fits."""
    first = await env.agent()
    second = await env.agent(name="second")
    meter = _meter_env(
        env, agent_daily_budget_usd=5.0, installation_daily_budget_usd=1.0
    )
    await _stale_hold(env, meter, None, "2.00")
    estimates = _estimates(env)
    estimates.seen(first.id, "0.50")
    estimates.seen(second.id, "0.50")
    await env.waker.trigger(first.id, {"id": "r1"})
    await env.waker.trigger(second.id, {"id": "r2"})
    await _held_until_check(env, first)
    assert _with_margin("0.50") < Decimal("1.00")
    assert await env.turn() == []
    [spent] = await meter.spent_budgets(first.id)
    assert spent.scope == "installation"
    assert spent.needed_usd == 2 * _with_margin("0.50")
    assert await _turn_rows(env, first) == 0
    assert await _turn_rows(env, second) == 0
    estimates.seen(second.id, "0.30")
    env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()))
    started = {agent_id for agent_id, _, _ in await env.turn()}
    assert started == {first.id, second.id}


async def test_an_agent_that_another_budget_stops_does_not_count(
    env: Env,
) -> None:
    """Re-review S1 (sum): agent B has its own hold that is not due, so B
    cannot start on this tick. Its estimate does not count in the sum of
    the installation hold, so A is not starved: the installation hold
    clears, A starts, and B waits for its own hold."""
    first = await env.agent()
    second = await env.agent(name="second")
    meter = _meter_env(
        env, agent_daily_budget_usd=5.0, installation_daily_budget_usd=1.0
    )
    await _stale_hold(env, meter, None, "2.00")
    estimates = _estimates(env)
    estimates.seen(first.id, "0.50")
    estimates.seen(second.id, "0.50")
    await env.waker.trigger(first.id, {"id": "r1"})
    await env.waker.trigger(second.id, {"id": "r2"})
    await _held_until_check(env, first)
    # A refusal of the own budget of B, now: not due for a check.
    await _stale_hold(env, meter, second.id, "9.00")
    started = {agent_id for agent_id, _, _ in await env.turn()}
    assert started == {first.id}
    assert estimates.checked == [first.id]
    assert await _hold_row(env, None) is None
    assert await _hold_row(env, second.id) is not None


async def test_an_agent_hold_settles_before_the_installation_hold(
    env: Env,
) -> None:
    """Re-review S1 (sum): both the own hold of agent B and the
    installation hold are due. The check settles the hold of B first. B
    still does not fit its own budget, so B cannot start, and its estimate
    does not count for the installation hold: A starts."""
    first = await env.agent()
    second = await env.agent(name="second")
    meter = _meter_env(
        env, agent_daily_budget_usd=5.0, installation_daily_budget_usd=1.0
    )
    await _stale_hold(env, meter, None, "2.00")
    await _stale_hold(env, meter, second.id, "9.00")
    estimates = _estimates(env)
    estimates.seen(first.id, "0.50")
    estimates.seen(second.id, "6.00")
    await env.waker.trigger(first.id, {"id": "r1"})
    await env.waker.trigger(second.id, {"id": "r2"})
    await _held_until_check(env, first)
    started = {agent_id for agent_id, _, _ in await env.turn()}
    assert started == {first.id}
    assert await _hold_row(env, None) is None
    kept = await _hold_row(env, second.id)
    assert kept is not None
    assert kept[0] == to_pusd(_with_margin("6.00"))


async def test_a_hold_that_cannot_settle_gets_no_estimate(env: Env) -> None:
    """Re-review N3: an agent that pays from the due hold runs a turn, so
    the hold stays as it is until the next tick. The check makes no
    estimate for it. A hold with only idle agents gets no estimate
    either."""
    busy = await env.agent()
    waiting = await env.agent(name="waiting")
    meter = _meter_env(
        env, agent_daily_budget_usd=5.0, installation_daily_budget_usd=1.0
    )
    await _stale_hold(env, meter, None, "2.00")
    estimates = _estimates(env)
    estimates.seen(waiting.id, "0.10")
    await env.waker.trigger(waiting.id, {"id": "r1"})
    await _held_until_check(env, waiting)
    before = await _hold_row(env, None)
    env.waker.running = lambda agent_id: agent_id == busy.id  # type: ignore[method-assign]
    await env.waker.check_holds([waiting.id])
    assert estimates.checked == []
    assert await _hold_row(env, None) == before
    # Only idle agents: no estimate, the hold stays as it is.
    env.waker.running = lambda agent_id: agent_id == ""  # type: ignore[method-assign]
    await env.waker.check_holds([])
    assert estimates.checked == []
    assert await _hold_row(env, None) == before


async def test_an_agent_with_no_estimate_does_not_end_a_shared_hold(
    env: Env,
) -> None:
    """Review B1: agent A was refused by the installation budget, so its
    shape is known. Agent B never ran a turn since the app start, so the
    estimator has no estimate for it. B does not end the hold that the
    estimate of A keeps. No turn starts only to be refused."""
    first = await env.agent()
    second = await env.agent(name="second")
    meter = _meter_env(
        env, agent_daily_budget_usd=5.0, installation_daily_budget_usd=1.0
    )
    await _stale_hold(env, meter, None, "2.00")
    estimates = _estimates(env)
    estimates.seen(first.id, "1.50")
    await env.waker.trigger(first.id, {"id": "r1"})
    await env.waker.trigger(second.id, {"id": "r2"})
    await _held_until_check(env, first)
    for _ in range(3):
        assert await env.turn() == []
        env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()))
    assert sorted(set(estimates.checked)) == sorted([first.id, second.id])
    [spent] = await meter.spent_budgets(second.id)
    # The sum of the known estimates: the second agent adds nothing.
    assert spent.needed_usd == _with_margin("1.50")
    assert await _turn_rows(env, first) == 0
    assert await _turn_rows(env, second) == 0
    # The known call fits now: the check clears the hold. B has no
    # estimate, so it takes its chance with A (documented).
    estimates.seen(first.id, "0.50")
    started = {agent_id for agent_id, _, _ in await env.turn()}
    assert started == {first.id, second.id}


async def test_a_budget_check_with_no_estimate_ends_the_hold(env: Env) -> None:
    """TASK-164: no pending agent that pays from the hold has an estimate
    (no turn of it sent a request since the app start). The hold ends at
    its check, as a plain expiry."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    await _stale_hold(env, meter, agent.id, "2.00")
    await env.waker.trigger(agent.id, {"id": "r1"})
    await _held_until_check(env, agent)
    assert len(await env.turn()) == 1
    assert _estimates(env).checked == [agent.id]


async def test_a_held_agent_with_no_wake_keeps_its_hold(env: Env) -> None:
    """Review N2: the held agent has no pending wake at the check, so there
    is no estimate. The hold stays as it is: no expiry for that reason
    alone. It stays due, so the first tick with a wake checks it."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    _estimates(env).seen(agent.id)
    await _stale_hold(env, meter, agent.id, "2.00")
    before = await _hold_row(env, agent.id)
    env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()) * 3)
    assert await env.turn() == []
    assert await _hold_row(env, agent.id) == before
    assert _estimates(env).checked == []
    await env.waker.trigger(agent.id, {"id": "r1"})
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["trigger"]
    assert _estimates(env).checked == [agent.id]


async def test_a_budget_check_ends_a_hold_that_stops_no_code_agent(
    env: Env,
) -> None:
    """TASK-164: no enabled code agent pays from the held budget (here, a
    refusal of a pipeline agent). The hold ends at its check."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    await _stale_hold(env, meter, "pipeline-1", "2.00")
    env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()))
    assert await _hold_row(env, "pipeline-1") is not None
    assert await env.turn() == []
    assert await _hold_row(env, "pipeline-1") is None
    assert _estimates(env).checked == []
    assert await meter.spent_budgets(agent.id) == []


async def test_a_refusal_during_the_check_is_not_lost(env: Env) -> None:
    """Review N1: a call of the held budget is refused while the check
    estimates. The refusal sets a newer hold. The check then changes
    nothing: the hold of the refusal stays."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    estimates = _estimates(env)
    estimates.seen(agent.id)
    await _stale_hold(env, meter, agent.id, "2.00")
    await env.waker.trigger(agent.id, {"id": "r1"})
    env.clock.advance(seconds=int(HOLD_CHECK_INTERVAL.total_seconds()))
    big = TokenUsage(input_tokens=10_000_000)

    async def refuse() -> None:
        env.clock.advance(seconds=1)
        with pytest.raises(BudgetExceededError):
            async with meter.call(_meter_spec(agent.id), big):
                pass

    estimates.during = refuse
    await env.waker.check_holds([agent.id])
    row = await _hold_row(env, agent.id)
    assert row is not None
    assert row[0] == meter.estimate(_meter_spec(agent.id), big)[0]
    assert row[1] == env.clock().isoformat()


async def test_a_restart_clears_a_hold_of_today(env: Env) -> None:
    """TASK-164: the start of the app (``clear_reservations``) deletes the
    refusals of today, so the turn starts at once."""
    agent = await env.agent()
    meter = _meter_env(env, agent_daily_budget_usd=1.0)
    await _stale_hold(env, meter, agent.id, "2.00")
    await env.waker.trigger(agent.id, {"id": "r1"})
    assert await env.turn() == []
    await meter.clear_reservations()
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["trigger"]


async def test_a_turn_that_fails_for_another_reason_does_not_resume(
    env: Env,
) -> None:
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(ok=False, error="ProviderError: down")
    await env.waker.chat(agent.id, {"text": "r1"})
    await env.waker.idle()
    assert len(env.starter.turns) == 1
    assert (await env.pending(agent)).resume is None
    env.starter.outcome = TurnOutcome()
    env.clock.advance(minutes=1)
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["chat"]


async def test_a_turn_that_keeps_stopping_resumes_at_most_max_resumes_times(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path)
    agent = await env.agent()
    attempts: list[int] = []
    try:
        for _ in range(MAX_RESUMES + 1):
            wake = await env.pending(agent)

            def start(conn: Any, held: Wake = wake) -> int:
                # The turn takes the pending wake, as a real start does.
                empty = wake_store.WakeRow(Wake(), None, None)
                wake_store.save(conn, agent.id, empty, START.isoformat())
                return wake_store.start_turn(conn, agent.id, START.isoformat(), held)

            assert await db.run(start)
            await env.waker.load()
            resume = (await env.pending(agent)).resume
            attempts.append(0 if resume is None else int(resume["attempt"]))
    finally:
        await env.waker.close()
        await db.close()
    assert attempts == [*range(1, MAX_RESUMES + 1), 0]


# ------------------------------------------------- goal follow-up (review B2)


async def test_an_open_goal_starts_follow_up_turns_while_they_change_the_plan(
    env: Env,
) -> None:
    """An ok turn with an open goal that changed its plan adds the
    ``resume`` reason with the cause ``goal``, and the next turn starts at
    once. ``attempt`` counts the goal turns in a row. A turn that does not
    change the plan ends the chain: the goal waits for the next reason."""
    agent = await env.agent()
    moved = TurnOutcome(goal="open", progress=True)
    env.starter.planned = [moved, moved, TurnOutcome(goal="open", progress=False)]
    await env.waker.trigger(agent.id, {"id": "r1"})
    turns = await env.turn()
    attempts = [None if w.resume is None else w.resume["attempt"] for _, w, _ in turns]
    assert attempts == [None, 1, 2]
    assert all(w.resume["cause"] == "goal" for _, w, _ in turns[1:] if w.resume)
    assert (await env.pending(agent)).empty()


async def test_a_goal_turn_that_does_not_change_the_plan_waits_for_the_next_reason(
    env: Env,
) -> None:
    """Review B2: a step that waits for time or outside data leaves the plan
    as it is. The goal then waits for a schedule, an event or a message,
    and no turn starts at once."""
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(goal="open", progress=False)
    await env.waker.trigger(agent.id, {"id": "r1"})
    assert len(await env.turn()) == 1
    assert (await env.pending(agent)).empty()


async def test_a_goal_chain_stops_after_the_most_follow_ups(env: Env) -> None:
    """Review B2-R1: each turn moves the plan on, but after
    ``MAX_GOAL_FOLLOW_UPS`` follow-up turns in a row the goal waits for
    the next other reason."""
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(goal="open", progress=True)
    await env.waker.trigger(agent.id, {"id": "r1"})
    turns = await env.turn()
    attempts = [None if w.resume is None else w.resume["attempt"] for _, w, _ in turns]
    assert attempts == [None, *range(1, MAX_GOAL_FOLLOW_UPS + 1)]
    assert (await env.pending(agent)).empty()


async def test_a_goal_follow_up_counts_the_goal_turns_in_a_row(env: Env) -> None:
    agent = await env.agent()
    wake = Wake()
    wake.add_resume({"turn_id": 1, "cause": "goal", "at": "t", "attempt": 3})

    def follow(conn: Any) -> bool:
        return _follow_goal(conn, agent.id, 2, wake, progress=True, now="t2")

    assert await env.db.run(follow)
    resume = (await env.pending(agent)).resume
    assert resume is not None
    assert (resume["turn_id"], resume["cause"], resume["attempt"]) == (2, "goal", 4)


async def test_a_resume_of_a_resume_keeps_the_earlier_stopped_turns(
    env: Env,
) -> None:
    """Review S-R4: the next turn lists the cut-off calls of each stopped
    turn in a row, so the new reason keeps the earlier turn IDs."""
    agent = await env.agent()
    wake = Wake()
    wake.add_resume(
        {"turn_id": 2, "cause": "interrupted", "at": "t", "attempt": 2, "earlier": [1]}
    )

    def stop(conn: Any) -> bool:
        return _resume(conn, agent.id, 3, wake, cause="interrupted", now="t2")

    assert await env.db.run(stop)
    resume = (await env.pending(agent)).resume
    assert resume is not None
    assert (resume["turn_id"], resume["attempt"], resume["earlier"]) == (3, 3, [1, 2])


async def test_an_app_stop_after_a_goal_follow_up_counts_from_one(env: Env) -> None:
    """The attempts of the goal and of the app stops are separate."""
    agent = await env.agent()
    wake = Wake()
    wake.add_resume({"turn_id": 1, "cause": "goal", "at": "t", "attempt": 3})

    def stop(conn: Any) -> bool:
        return _resume(conn, agent.id, 2, wake, cause="interrupted", now="t2")

    assert await env.db.run(stop)
    resume = (await env.pending(agent)).resume
    assert resume is not None
    assert (resume["cause"], resume["attempt"]) == ("interrupted", 1)


# ------------------------------------------------- stop of a turn (review B3)


async def test_a_stopped_turn_puts_its_reasons_back_and_does_not_resume(
    env: Env,
) -> None:
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    await env.waker.chat(agent.id, {"text": "r1"})
    for _ in polls():
        if env.starter.turns:
            break
        await asyncio.sleep(0.001)
    assert env.waker.running(agent.id)
    assert await env.waker.stop_turn(agent.id, "disabled")
    assert not env.waker.running(agent.id)
    [turn] = await env.db.run(lambda c: wake_store.list_turns(c, agent.id))
    assert (turn["status"], turn["error"]) == ("interrupted", "stopped: disabled")
    pending = await env.pending(agent)
    assert pending.kinds() == ["chat"]
    assert pending.resume is None
    # A second stop finds no turn.
    assert not await env.waker.stop_turn(agent.id, "disabled")


async def test_a_turn_does_not_start_when_the_agent_goes_off_during_the_start(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S-R1: the start reads the agent (on), then waits for the
    budget. The agent goes off, and the stop finds no turn. The start reads
    the agent again in its transaction, so no turn starts."""
    agent = await env.agent()
    await env.waker.trigger(agent.id, {"id": "r1"})
    gate, waiting = asyncio.Event(), asyncio.Event()

    async def budget(_agent_id: str) -> str:
        waiting.set()
        await gate.wait()
        return "free"

    monkeypatch.setattr(env.waker, "_budget", budget)
    start = asyncio.ensure_future(env.waker.maybe_start(agent.id))
    await asyncio.wait_for(waiting.wait(), timeout=30)
    await env.db.run(lambda c: store.set_enabled(c, agent.id, False))
    assert not await env.waker.stop_turn(agent.id, "disabled")
    gate.set()
    assert not await start
    assert env.starter.turns == []
    assert (await env.pending(agent)).kinds() == ["trigger"]


async def test_code_agents_off_stops_a_turn_that_starts_at_that_time(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S3-1: the start holds the lock and reads ``code_agents`` (on),
    then waits for its transaction. The operator turns ``code_agents`` off.
    ``stop_turns`` waits for the lock of the agent, finds the new turn and
    stops it."""
    agent = await env.agent()
    await env.waker.trigger(agent.id, {"id": "r1"})
    env.starter.gate = asyncio.Event()
    gate, waiting = asyncio.Event(), asyncio.Event()
    run = env.db.run

    async def slow_run(fn: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(fn, "__name__", "") == "take":
            waiting.set()
            await gate.wait()
        return await run(fn, *args, **kwargs)

    monkeypatch.setattr(env.db, "run", slow_run)
    start = asyncio.ensure_future(env.waker.maybe_start(agent.id))
    await asyncio.wait_for(waiting.wait(), timeout=30)
    env.flag[0] = False
    stop = asyncio.ensure_future(env.waker.stop_turns("code_agents_off"))
    await asyncio.sleep(0)
    gate.set()
    assert await start
    assert await stop == 1
    assert not env.waker.running(agent.id)
    [turn] = await env.db.run(lambda c: wake_store.list_turns(c, agent.id))
    assert (turn["status"], turn["error"]) == (
        "interrupted",
        "stopped: code_agents_off",
    )


async def test_a_stop_after_the_starter_returned_lets_the_turn_end(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S-R2: a stop that comes while the app stores the end of the
    turn does not cancel it. The turn ends as it is, its chat ticket ends,
    and the stop mark does not stay for a later turn."""
    agent = await env.agent()
    end = env.waker._end
    gate, ending = asyncio.Event(), asyncio.Event()

    async def slow_end(*args: Any) -> None:
        ending.set()
        await gate.wait()
        await end(*args)

    monkeypatch.setattr(env.waker, "_end", slow_end)
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.wait_for(ending.wait(), timeout=30)
    stop = asyncio.ensure_future(env.waker.stop_turn(agent.id, "disabled"))
    await asyncio.sleep(0)
    gate.set()
    assert await stop
    [turn] = await env.db.run(lambda c: wake_store.list_turns(c, agent.id))
    assert turn["status"] == "ok"
    assert turn["error"] is None
    assert env.waker._state(agent.id).stop is None


async def test_a_stop_keeps_the_dropped_messages_of_other_agents(env: Env) -> None:
    """Review S-R3: the stop of one agent removes only the dropped chat
    messages of its own turn."""
    agent = await env.agent()
    env.waker._dropped.add("inv-of-another-agent")
    env.starter.gate = asyncio.Event()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    assert await env.waker.stop_turn(agent.id, "disabled")
    assert "inv-of-another-agent" in env.waker._dropped


async def test_stop_turns_stops_the_turn_of_each_agent(env: Env) -> None:
    first, second = await env.agent(), await env.agent(name="Coder 2")
    env.starter.gate = asyncio.Event()
    for agent in (first, second):
        await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    assert await env.waker.stop_turns("code_agents_off") == 2
    for agent in (first, second):
        assert not env.waker.running(agent.id)
        assert (await env.pending(agent)).resume is None


async def test_an_app_stop_puts_back_a_reason_that_joined_in_the_database(
    env: Env,
) -> None:
    """Review S2: a cancel can stop ``deliver`` after its database write and
    before its merge in memory. The cancel path reads the stored wake of
    the turn, so the joined chat message goes back to the pending wake."""
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    [(_, wake, turn_id)] = env.starter.turns
    joined = Wake.from_data(wake.to_data())
    joined.add_chat({"text": "how warm is it?", "invocation_id": "inv-9"})
    await env.db.run(lambda c: wake_store.extend_turn(c, turn_id, joined))
    assert wake.chat == []
    await env.waker.close()
    pending = await env.pending(agent)
    assert [m["text"] for m in pending.chat] == ["how warm is it?"]
    assert pending.resume is not None


# ------------------------------------------------ a new conversation (TASK-88)


async def test_the_new_conversation_route(env: Env) -> None:
    """The route records the start after the newest turn and drops a
    pending resume reason. While a turn runs, it gives 409."""
    from aiohttp.test_utils import TestClient, TestServer  # noqa: PLC0415
    from hagent_app.code.api import CodeApi  # noqa: PLC0415
    from hagent_app.code.history import conversation_start  # noqa: PLC0415
    from hagent_app.http import HttpServer  # noqa: PLC0415

    agent = await env.agent()
    pipeline = await env.agent(kind="machine", name="Pipeline")
    env.starter.gate = asyncio.Event()
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.tick()
    await asyncio.sleep(0)
    [(_, _, turn_id)] = env.starter.turns
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(CodeApi(lambda: env.db, lambda: env.waker).routes())
    path = f"/api/agents/{agent.id}/conversation/new"
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.post(path)
        assert resp.status == 409
        assert (await resp.json())["error"]["code"] == "turn_running"
        env.starter.gate.set()
        await env.waker.idle()
        await env.waker._merge(
            agent.id,
            lambda w: w.add_resume({"turn_id": turn_id, "cause": "budget"}),
        )
        resp = await client.post(path)
        assert resp.status == 200
        assert await resp.json() == {"agent_id": agent.id, "after_turn": turn_id}
        resp = await client.post(f"/api/agents/{pipeline.id}/conversation/new")
        assert resp.status == 409
        resp = await client.post(f"/api/agents/{'0' * 32}/conversation/new")
        assert resp.status == 404
    assert (await env.pending(agent)).resume is None
    assert await env.db.run(lambda c: conversation_start(c, agent.id)) == turn_id
    assert any(e.action == "new_conversation" for e in env.events)


async def test_a_new_conversation_ends_a_goal_follow_up_chain(env: Env) -> None:
    """A pending goal follow-up goes with the new conversation, so the next
    goal follow-up counts from one again (``attempt`` lives in the reason)."""
    agent = await env.agent()
    await env.waker._merge(
        agent.id,
        lambda w: w.add_resume(
            {"turn_id": 4, "cause": "goal", "at": "t", "attempt": MAX_GOAL_FOLLOW_UPS}
        ),
    )
    assert await env.waker.new_conversation(agent.id) is not None
    pending = await env.pending(agent)
    assert pending.resume is None

    def follow(conn: Any) -> bool:
        return _follow_goal(conn, agent.id, 5, pending, progress=True, now="t2")

    assert await env.db.run(follow)
    resume = (await env.pending(agent)).resume
    assert resume is not None
    assert (resume["cause"], resume["attempt"]) == ("goal", 1)
