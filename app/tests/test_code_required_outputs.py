"""Tests of the required outputs of a code agent (TASK-126, before TASK-108).

- Each output of ``agent.toml`` is required. ``required = false`` opts out.
  The old list form of invocation kinds loads as required, with a note.
- ``stale_after_seconds`` sets the staleness duration: in ``[freshness]``
  for the agent (default 300), and in an output table for one output. A
  bad value makes the file invalid, so the last valid version stays.
- The wake service checks the stale required outputs and adds one
  ``error`` reason for each new set, in live and in shadow mode. The same
  set adds no second reason, also after a restart. A cleared set with no
  new key warns again only after one hour (flapping). A fix attempt on the
  warning fails when the set is still stale one duration after the reload.
- The per-invocation check of TASK-108 is gone: an invocation that writes
  no output has no failure.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code import wake_store
from hagent_app.code.agent_toml import (
    DEFAULT_ENTRY,
    DEFAULT_STALE_AFTER,
    Declarations,
    Invalid,
    parse,
)
from hagent_app.code.declarations import DeclarationSync, Plan
from hagent_app.code.waker import STALE_SOURCE, stale_fingerprint, stale_text
from hagent_app.outputs.spec import OutputSpec
from hagent_app.outputs.staleness import StaleOutput
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.code import Rig, make_rig
from test_code_wakes import Env, _make_env

OUTPUTS = """
{freshness}
[outputs.flow]
name = "Flow"
platform = "sensor"
unit = "°C"
{flow}

[outputs.mode]
name = "Mode"
platform = "sensor"
"""


def _toml(flow: str = "", freshness: str = "") -> bytes:
    return OUTPUTS.format(flow=flow, freshness=freshness).encode()


def _declarations(flow: str = "", freshness: str = "") -> Declarations:
    parsed = parse(_toml(flow, freshness))
    assert isinstance(parsed, Declarations), parsed
    return parsed


# ------------------------------------------------------------ the parser


def test_each_output_is_required_by_default_and_false_opts_out() -> None:
    default = _declarations()
    assert default.required_outputs == {
        "flow": DEFAULT_STALE_AFTER,
        "mode": DEFAULT_STALE_AFTER,
    }
    assert DEFAULT_STALE_AFTER == 300
    assert _declarations("required = true").required_outputs == {
        "flow": 300,
        "mode": 300,
    }
    optional = _declarations("required = false")
    assert optional.required_outputs == {"mode": 300}
    assert optional.optional_outputs == ("flow",)
    # The HA spec never sees the fields of the app.
    assert "required" not in optional.outputs["flow"]
    assert default.notes == ()


def test_the_old_list_form_loads_as_required_with_a_note() -> None:
    decl = _declarations('required = ["schedule", "call"]')
    assert decl.required_outputs == {"flow": 300, "mode": 300}
    [note] = decl.notes
    assert note.startswith("outputs.flow.required:")
    assert "required = false" in note


def test_the_staleness_duration_of_the_agent_and_of_one_output() -> None:
    decl = _declarations(
        "stale_after_seconds = 900", "[freshness]\nstale_after_seconds = 60\n"
    )
    assert decl.required_outputs == {"flow": 900, "mode": 60}
    assert "stale_after_seconds" not in decl.outputs["flow"]


@pytest.mark.parametrize(
    ("flow", "freshness", "loc"),
    [
        ('required = "yes"', "", "outputs.flow.required"),
        ("required = 1", "", "outputs.flow.required"),
        ("required = []", "", "outputs.flow.required"),
        ('required = ["nightly"]', "", "outputs.flow.required"),
        ("stale_after_seconds = 5", "", "outputs.flow.stale_after_seconds"),
        ('stale_after_seconds = "300"', "", "outputs.flow.stale_after_seconds"),
        ("stale_after_seconds = true", "", "outputs.flow.stale_after_seconds"),
        ("", "[freshness]\nstale_after_seconds = 0\n", "freshness.stale_after_seconds"),
        (
            "",
            "[freshness]\nstale_after_seconds = 99999999\n",
            "freshness.stale_after_seconds",
        ),
        ("", "[freshness]\nother = 1\n", "freshness.other"),
    ],
)
def test_an_invalid_value_makes_the_file_invalid(
    flow: str, freshness: str, loc: str
) -> None:
    parsed = parse(_toml(flow, freshness))
    assert isinstance(parsed, Invalid)
    assert loc in [m.loc for m in parsed.messages]


def test_the_stored_form_keeps_the_rule() -> None:
    decl = _declarations("required = false", "[freshness]\nstale_after_seconds = 120\n")
    back = Declarations.from_data(decl.sha256, decl.to_data())
    assert back.required_outputs == {"mode": 120}
    timed = _declarations("stale_after_seconds = 900")
    back = Declarations.from_data(timed.sha256, timed.to_data())
    assert back.required_outputs == {"flow": 900, "mode": 300}
    # A stored row from before TASK-126: each output is required, also
    # with the old kinds, and with the default duration.
    old = decl.to_data()
    for name in ("optional_outputs", "freshness", "output_stale_after"):
        del old[name]
    old["required_outputs"] = {"flow": ["schedule"]}
    assert Declarations.from_data(decl.sha256, old).required_outputs == {
        "flow": 300,
        "mode": 300,
    }


async def test_an_invalid_value_keeps_the_last_valid_version(
    tmp_path: Path,
) -> None:
    """The usual last-valid rule: the file is not valid, the last valid
    version stays, and the error reaches the wake."""
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path / "w")
    env.clock.now = datetime.now(UTC)
    await env.waker.load()
    sync = DeclarationSync(
        db,
        scheduler=lambda: None,
        outputs=lambda: None,
        tool_names=lambda _agent: frozenset(),
    )
    rig = await make_rig(
        tmp_path / "r", db=db, wakes=lambda: env.waker, declarations=lambda: sync
    )
    try:
        agent = await rig.add_agent()
        rig.handler(agent, "def handle(inv):\n    return {}\n")
        rig.write(agent, "agent.toml", _toml("stale_after_seconds = 1").decode())
        outcome = await rig.invoke(agent, "a")
        assert outcome.ok and outcome.record.failure is None
        assert await sync.last_valid(agent.id) is None
        wake = await env.pending(agent)
        entry = wake.failures["agent_toml:invalid"]
        assert entry.case is not None
        assert "outputs.flow.stale_after_seconds" in entry.case
    finally:
        await env.waker.close()
        await rig.close()
        await db.close()


# ------------------------------------------------------- the stale warning


@dataclass
class StaleEnv:
    env: Env
    stale: dict[str, list[StaleOutput]]
    seen: list[tuple[str, bool]]


@pytest.fixture
async def se(tmp_path: Path) -> AsyncIterator[StaleEnv]:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path)
    await env.waker.load()
    stale: dict[str, list[StaleOutput]] = {}
    seen: list[tuple[str, bool]] = []

    async def source(agent: Agent, now: datetime) -> Sequence[StaleOutput]:
        seen.append((agent.id, agent.definition.mode == "shadow"))
        return stale.get(agent.id, [])

    env.waker.parts.stale_outputs = source
    yield StaleEnv(env, stale, seen)
    await env.waker.close()
    await db.close()


def _stale(env: Env, key: str, minutes: float, seconds: int = 300) -> StaleOutput:
    since = env.clock.now - timedelta(minutes=minutes)
    return StaleOutput(key, since.isoformat(), seconds)


async def test_a_stale_set_warns_once_and_clears_after_a_write(se: StaleEnv) -> None:
    env = se.env
    agent = await env.agent()
    await env.waker.check_stale_outputs()
    assert (await env.pending(agent)).empty()

    se.stale[agent.id] = [_stale(env, "mode", 8), _stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    wake = await env.pending(agent)
    fingerprint = "stale_outputs:flow,mode"
    assert list(wake.failures) == [fingerprint]
    entry = wake.failures[fingerprint]
    assert (entry.kind, entry.source, entry.count) == ("error", STALE_SOURCE, 1)
    assert entry.case is not None
    assert "flow (no write for 6 min, duration 5 min)" in entry.case
    assert "mode (no write for 8 min" in entry.case
    assert "required = false" in entry.case
    assert "Agents must keep each required output up to date" in entry.case

    # The same set: no second reason, also after a later check.
    env.clock.advance(minutes=1)
    await env.waker.check_stale_outputs()
    assert (await env.pending(agent)).failures[fingerprint].count == 1

    # The outputs are written again: the waiting reason goes.
    se.stale[agent.id] = []
    await env.waker.check_stale_outputs()
    assert (await env.pending(agent)).empty()

    # A new stale episode after the hold warns again.
    env.clock.advance(minutes=61)
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    wake = await env.pending(agent)
    assert list(wake.failures) == ["stale_outputs:flow"]


async def test_a_changed_set_warns_again_and_a_turn_gets_it(se: StaleEnv) -> None:
    env = se.env
    agent = await env.agent()
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["error"]
    assert "stale_outputs:flow" in wake.failures
    # The turn took the reason; the set is the same, so no new reason.
    await env.waker.check_stale_outputs()
    assert (await env.pending(agent)).empty()
    se.stale[agent.id] = [_stale(env, "flow", 7), _stale(env, "mode", 6)]
    await env.waker.check_stale_outputs()
    assert list((await env.pending(agent)).failures) == ["stale_outputs:flow,mode"]


async def test_a_new_key_replaces_the_old_reason_and_a_smaller_set_does_not(
    se: StaleEnv,
) -> None:
    env = se.env
    agent = await env.agent()
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    # mode goes stale too, with no turn in between: a new key warns at once
    # and the old reason goes.
    se.stale[agent.id] = [_stale(env, "flow", 7), _stale(env, "mode", 6)]
    await env.waker.check_stale_outputs()
    assert list((await env.pending(agent)).failures) == ["stale_outputs:flow,mode"]
    # mode got a write: no new key, so no new reason.
    se.stale[agent.id] = [_stale(env, "flow", 8)]
    await env.waker.check_stale_outputs()
    wake = await env.pending(agent)
    assert list(wake.failures) == ["stale_outputs:flow,mode"]
    assert wake.failures["stale_outputs:flow,mode"].count == 1


async def test_a_flapping_output_warns_at_most_once_an_hour(se: StaleEnv) -> None:
    """S1: a change-only writer goes stale and fresh again and again. The
    same set warns again only after it stayed clear for the hold."""
    env = se.env
    agent = await env.agent()
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    assert len(await env.turn()) == 1
    for _ in range(5):
        env.clock.advance(minutes=2)
        se.stale[agent.id] = []
        await env.waker.check_stale_outputs()
        env.clock.advance(minutes=6)
        se.stale[agent.id] = [_stale(env, "flow", 6)]
        await env.waker.check_stale_outputs()
        assert (await env.pending(agent)).empty()
        assert await env.turn() == []
    # A new key within the hold warns at once.
    se.stale[agent.id] = [_stale(env, "flow", 7), _stale(env, "mode", 6)]
    await env.waker.check_stale_outputs()
    assert list((await env.pending(agent)).failures) == ["stale_outputs:flow,mode"]
    assert len(await env.turn()) == 1
    # Clear for longer than the hold: the same set warns again.
    se.stale[agent.id] = []
    await env.waker.check_stale_outputs()
    env.clock.advance(minutes=61)
    se.stale[agent.id] = [_stale(env, "flow", 6), _stale(env, "mode", 6)]
    await env.waker.check_stale_outputs()
    assert list((await env.pending(agent)).failures) == ["stale_outputs:flow,mode"]


async def test_a_fix_that_does_not_work_fails_its_fix_attempt(se: StaleEnv) -> None:
    """S3: a reload opened a fix attempt on the warning. The same set is
    still stale one staleness duration after the new worker took over: the
    set is reported once more, so the attempt fails."""
    env = se.env
    agent = await env.agent()
    fingerprint = "stale_outputs:flow"
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    assert len(await env.turn()) == 1
    # The turn committed a fix: a reload opened an attempt, and the new
    # worker took over at once.
    opened = env.clock.now.isoformat()
    await env.db.run(
        lambda c: wake_store.put_fingerprint(
            c,
            wake_store.FingerprintRow(
                agent.id,
                fingerprint,
                attempt_at=opened,
                attempt_turn=1,
                adopted_at=opened,
                last_at=opened,
            ),
        )
    )

    async def failed() -> int:
        row = await env.db.run(
            lambda c: wake_store.get_fingerprint(c, agent.id, fingerprint)
        )
        assert row is not None
        return row.failed_attempts

    # Within the duration: nothing yet.
    env.clock.advance(minutes=4)
    await env.waker.check_stale_outputs()
    assert (await env.pending(agent)).empty()
    assert await failed() == 0
    # One duration after the take-over: the attempt fails, and a new
    # reason waits.
    env.clock.advance(minutes=2)
    await env.waker.check_stale_outputs()
    assert await failed() == 1
    assert fingerprint in (await env.pending(agent)).failures
    # Once for each attempt: no more reports while no new attempt opens.
    env.clock.advance(minutes=10)
    await env.waker.check_stale_outputs()
    assert await failed() == 1
    assert (await env.pending(agent)).failures[fingerprint].count == 1


async def test_a_restart_does_not_warn_again_for_the_same_set(
    se: StaleEnv, tmp_path: Path
) -> None:
    """The reported set is in the database: a new wake service (an app
    restart) adds no reason for a set that is still stale, also after a
    turn took the first one. So a restart never fails a fix attempt."""
    env = se.env
    agent = await env.agent()
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    [(_, wake, _)] = await env.turn()
    assert "stale_outputs:flow" in wake.failures
    await env.waker.close()

    async def source(agent: Agent, now: datetime) -> Sequence[StaleOutput]:
        return se.stale.get(agent.id, [])

    restarted = _make_env(env.db, tmp_path / "restart")
    restarted.waker.parts.stale_outputs = source
    await restarted.waker.load()
    try:
        await restarted.waker.check_stale_outputs()
        assert (await restarted.pending(agent)).empty()
        assert await restarted.turn() == []
        # A new set after the restart still warns.
        se.stale[agent.id] = [_stale(env, "flow", 7), _stale(env, "mode", 6)]
        await restarted.waker.check_stale_outputs()
        assert list((await restarted.pending(agent)).failures) == [
            "stale_outputs:flow,mode"
        ]
        # Cleared for longer than the hold, then the old set again: a new
        # warning.
        se.stale[agent.id] = []
        await restarted.waker.check_stale_outputs()
        restarted.clock.advance(minutes=61)
        se.stale[agent.id] = [_stale(env, "flow", 6), _stale(env, "mode", 6)]
        await restarted.waker.check_stale_outputs()
        entry = (await restarted.pending(agent)).failures["stale_outputs:flow,mode"]
        assert entry.count == 1
    finally:
        await restarted.waker.close()


async def test_live_and_shadow_agents_are_checked(se: StaleEnv) -> None:
    env = se.env
    live = await env.agent()
    shadow = await env.agent(mode="shadow", name="Shadow")
    se.stale[shadow.id] = [_stale(env, "flow", 6)]
    await env.waker.check_stale_outputs()
    assert sorted(se.seen) == sorted([(live.id, False), (shadow.id, True)])
    assert "stale_outputs:flow" in (await env.pending(shadow)).failures
    assert (await env.pending(live)).empty()


async def test_with_code_agents_off_nothing_is_checked(se: StaleEnv) -> None:
    env = se.env
    agent = await env.agent()
    se.stale[agent.id] = [_stale(env, "flow", 6)]
    env.flag[0] = False
    await env.waker.check_stale_outputs()
    assert se.seen == []
    env.flag[0] = True
    assert (await env.pending(agent)).empty()


def test_the_fingerprint_and_the_text() -> None:
    now = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    stale = [
        StaleOutput("b", (now - timedelta(hours=8)).isoformat(), 300),
        StaleOutput("a", (now - timedelta(seconds=40)).isoformat(), 30),
    ]
    assert stale_fingerprint(stale) == "stale_outputs:a,b"
    text = stale_text(stale, now)
    assert text.startswith(
        "these required outputs are stale: a (no write for 40 s, duration 30 s),"
        " b (no write for 8 h, duration 5 min)."
    )


# ------------------------------------------- no per-invocation check left


@dataclass
class FakeSync:
    """The part of ``DeclarationSync`` that the runtime uses: the last
    valid version is fixed, and a reload applies nothing."""

    last: Declarations | None

    async def last_valid(self, agent_id: str) -> Declarations | None:
        return self.last

    async def prepare(self, agent: Agent, run_tree: Any) -> Plan:
        return Plan(DEFAULT_ENTRY, "dict")

    async def failed_plan(self, agent: Agent, run_tree: Any) -> Plan:
        return Plan(DEFAULT_ENTRY, "dict")

    async def record(self, agent: Agent, plan: Plan, run_tree: Any) -> None:
        return None

    async def apply(self, agent: Agent, decl: Declarations, run_tree: Any) -> None:
        return None


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[tuple[Rig, Env]]:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path / "w")
    env.clock.now = datetime.now(UTC)
    await env.waker.load()
    sync = FakeSync(_declarations("required = true"))
    made = await make_rig(
        tmp_path / "r", db=db, wakes=lambda: env.waker, declarations=lambda: sync
    )
    yield made, env
    await env.waker.close()
    await made.close()
    await db.close()


async def test_an_invocation_without_a_write_has_no_failure(
    rig: tuple[Rig, Env],
) -> None:
    made, env = rig
    agent = await made.add_agent()
    made.specs[agent.id] = {
        "flow": OutputSpec(key="flow", name="Flow", platform="sensor", unit="°C"),
        "mode": OutputSpec(key="mode", name="Mode", platform="sensor"),
    }
    made.handler(agent, "def handle(inv):\n    return {'outputs': {'mode': 'a'}}\n")
    outcome = await made.invoke(agent, "a")
    assert outcome.ok
    assert outcome.record.failure is None
    assert outcome.record.fingerprint is None
    assert (await env.pending(agent)).empty()


# ------------------------------------------------------------ migration


def test_the_migration_keeps_the_rows_and_accepts_the_old_failure(
    tmp_path: Path,
) -> None:
    """Old records with ``missing_output`` (TASK-108) stay readable."""
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and len(item.name.split("_")[0]) == 4:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    insert = (
        "INSERT INTO code_invocations (invocation_id, agent_id, kind, mode,"
        " started_at, ended_at, wall_ms, status, failure, fingerprint)"
        " VALUES (?, 'a', 'event', 'live', 't', 't', 1.0, 'ok', ?, ?)"
    )
    conn.execute(insert, ("old", "outputs", "outputs:E"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("new", "missing_output", "missing_output:x:event"))
    migrate(conn, default_source())
    conn.execute(insert, ("new", "missing_output", "missing_output:x:event"))
    rows = conn.execute(
        "SELECT invocation_id, failure FROM code_invocations ORDER BY 1"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("new", "missing_output"),
        ("old", "outputs"),
    ]
