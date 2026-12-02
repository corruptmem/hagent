"""Tests of the required outputs of a code agent (TASK-108).

An output table of ``agent.toml`` can take ``required``: ``true`` (each
invocation kind) or a list of invocation kinds. After each valid result, the
runtime checks that the invocation wrote each required output: a key in
``Result.outputs`` (``None`` is the explicit unavailable state) or an
``output.set`` call that went through. A miss records the failure
``missing_output`` with a fingerprint, and it reaches the pending wake as an
``error`` reason, merged like the other failures.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code import records
from hagent_app.code.agent_toml import DEFAULT_ENTRY, Declarations, Invalid, parse
from hagent_app.code.contract import missing_fingerprint, missing_outputs
from hagent_app.code.declarations import DeclarationSync, Plan
from hagent_app.outputs.spec import OutputSpec
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.code import Rig, make_rig
from helpers.tools import Harness, harness
from test_code_shadow import _calls, _output_set
from test_code_wakes import Env, _make_env

OUTPUTS = """
[outputs.flow]
name = "Flow"
platform = "sensor"
unit = "°C"
required = {required}

[outputs.mode]
name = "Mode"
platform = "sensor"
"""


def _toml(required: str) -> bytes:
    return OUTPUTS.format(required=required).encode()


def _declarations(required: str) -> Declarations:
    parsed = parse(_toml(required))
    assert isinstance(parsed, Declarations), parsed
    return parsed


# ------------------------------------------------------------ the parser


def test_required_true_and_a_kind_list_are_kept_outside_the_spec() -> None:
    every = _declarations("true")
    assert every.required_outputs == {"flow": ()}
    # The HA spec never sees the field.
    assert "required" not in every.outputs["flow"]
    assert _declarations('["schedule", "call"]').required_outputs == {
        "flow": ("schedule", "call")
    }
    assert _declarations("false").required_outputs == {}


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ('"yes"', "required takes true, false or a list"),
        ("1", "required takes true, false or a list"),
        ("[]", "required takes true, false or a list"),
        ('["nightly"]', "required takes true, false or a list"),
        ('["test"]', "required takes true, false or a list"),
        ('["call", "call"]', "must be unique"),
    ],
)
def test_an_invalid_required_value_makes_the_file_invalid(
    value: str, text: str
) -> None:
    parsed = parse(_toml(value))
    assert isinstance(parsed, Invalid)
    [message] = parsed.messages
    assert message.loc == "outputs.flow.required"
    assert text in message.msg


def test_the_stored_form_keeps_the_required_outputs() -> None:
    decl = _declarations('["schedule"]')
    back = Declarations.from_data(decl.sha256, decl.to_data())
    assert back.required_outputs == {"flow": ("schedule",)}
    # A stored row from before TASK-108 has no field: nothing is required.
    old = decl.to_data()
    del old["required_outputs"]
    assert Declarations.from_data(decl.sha256, old).required_outputs == {}


# ------------------------------------------------------------ the check


def test_the_check_of_the_writes() -> None:
    required: dict[str, tuple[str, ...]] = {"flow": (), "mode": ("schedule",)}
    # Write present.
    assert missing_outputs(required, "schedule", ["flow", "mode"]) == []
    # Write missing.
    assert missing_outputs(required, "schedule", ["flow"]) == ["mode"]
    assert missing_outputs(required, "schedule", []) == ["flow", "mode"]
    # The source filter: mode is required only for schedule invocations.
    assert missing_outputs(required, "event", []) == ["flow"]
    assert missing_fingerprint(["flow", "mode"], "schedule") == (
        "missing_output:flow,mode:schedule"
    )


# ------------------------------------------------- the runtime and the wake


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


@dataclass
class Setup:
    rig: Rig
    env: Env
    sync: FakeSync


@pytest.fixture
async def su(tmp_path: Path) -> AsyncIterator[Setup]:
    db = await Database.open(tmp_path / "hagent.db")
    env = _make_env(db, tmp_path / "w")
    env.clock.now = datetime.now(UTC)
    await env.waker.load()
    sync = FakeSync(None)
    rig = await make_rig(
        tmp_path / "r",
        db=db,
        wakes=lambda: env.waker,
        declarations=lambda: sync,
    )
    yield Setup(rig, env, sync)
    await env.waker.close()
    await rig.close()
    await db.close()


SPECS = {
    "flow": OutputSpec(key="flow", name="Flow", platform="sensor", unit="°C"),
    "mode": OutputSpec(key="mode", name="Mode", platform="sensor"),
}


async def _agent(su: Setup, outputs: str, required: str, **changes: Any) -> Agent:
    agent = await su.rig.add_agent(**changes)
    su.rig.specs[agent.id] = SPECS
    su.rig.handler(
        agent,
        "def handle(inv):\n"
        f"    result = {{'outputs': {outputs}}}\n"
        "    if inv['kind'] == 'call':\n"
        "        result['response'] = 'done'\n"
        "    return result\n",
    )
    su.sync.last = _declarations(required)
    return agent


async def test_a_missing_write_records_a_failure_and_coalesces_in_the_wake(
    su: Setup,
) -> None:
    agent = await _agent(su, "{'mode': 'auto'}", "true")
    for n in range(3):
        outcome = await su.rig.invoke(agent, f"inv-{n}")
        # The invocation stays ok: the caller gets the response.
        assert outcome.ok
        record = outcome.record
        assert record.status == "ok"
        assert record.failure == "missing_output"
        assert record.fingerprint == "missing_output:flow:event"
        assert record.error is not None and "flow" in record.error
    stored = await su.rig.db.run(lambda c: records.get(c, "inv-2"))
    assert stored is not None and stored.failure == "missing_output"
    [(_, wake, _)] = await su.env.turn()
    assert wake.kinds() == ["error"]
    entry = wake.failures["missing_output:flow:event"]
    assert entry.kind == "error"
    assert entry.count == 3
    assert entry.invocation_ids == ["inv-0", "inv-1", "inv-2"]
    assert entry.case is not None and "required output(s) flow" in entry.case


async def test_a_present_write_and_an_explicit_unavailable_pass(su: Setup) -> None:
    agent = await _agent(su, "{'flow': 21.5}", "true")
    outcome = await su.rig.invoke(agent, "a")
    assert outcome.ok and outcome.record.failure is None
    # None is the explicit unavailable state: it counts as a write.
    su.rig.handler(agent, "def handle(inv):\n    return {'outputs': {'flow': None}}\n")
    await su.rig.runtime.reload(agent.id, "test")
    outcome = await su.rig.invoke(agent, "b")
    assert outcome.ok and outcome.record.failure is None
    assert (await su.env.pending(agent)).empty()


async def test_the_source_filter_checks_only_the_named_kinds(su: Setup) -> None:
    agent = await _agent(su, "{}", '["call"]')
    event = await su.rig.invoke(agent, "a")
    assert event.ok and event.record.failure is None
    call = await su.rig.invoke(agent, "b", source="invoke", text="x")
    assert call.ok and call.response == "done"
    assert call.record.failure == "missing_output"
    assert call.record.fingerprint == "missing_output:flow:call"


async def test_without_a_declaration_nothing_is_required(su: Setup) -> None:
    agent = await _agent(su, "{}", "false")
    su.sync.last = None
    outcome = await su.rig.invoke(agent, "a")
    assert outcome.ok and outcome.record.failure is None


async def test_shadow_mode_is_checked_the_same_way(su: Setup) -> None:
    agent = await _agent(su, "{'mode': 'auto'}", "true", mode="shadow")
    outcome = await su.rig.invoke(agent, "a")
    assert outcome.ok
    assert outcome.record.failure == "missing_output"
    # The shadow record keeps the values, and nothing is set.
    assert su.rig.set_values == []
    wake = await su.env.pending(agent)
    assert "missing_output:flow:event" in wake.failures


async def test_a_miss_with_an_outputs_failure_reaches_the_wake_on_its_own(
    su: Setup,
) -> None:
    """The record keeps the app-side failure ``outputs``; the miss is a
    second wake failure with the invocation ID."""
    agent = await _agent(su, "{'mode': 'auto'}", "true")
    su.rig.outputs_error = ConnectionError("HA is not connected")
    outcome = await su.rig.invoke(agent, "a")
    assert outcome.ok
    assert outcome.record.failure == "outputs"
    wake = await su.env.pending(agent)
    assert set(wake.failures) == {
        "outputs:ConnectionError",
        "missing_output:flow:event",
    }
    assert wake.failures["missing_output:flow:event"].invocation_ids == ["a"]


async def test_an_invalid_required_value_keeps_the_last_valid_version(
    tmp_path: Path,
) -> None:
    """The usual last-valid rule: the file is not valid, the last valid
    version stays (here none), and the error reaches the wake."""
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
        rig.write(agent, "agent.toml", _toml('"yes"').decode())
        outcome = await rig.invoke(agent, "a")
        assert outcome.ok and outcome.record.failure is None
        assert await sync.last_valid(agent.id) is None
        wake = await env.pending(agent)
        entry = wake.failures["agent_toml:invalid"]
        assert entry.case is not None and "outputs.flow.required" in entry.case
    finally:
        await env.waker.close()
        await rig.close()
        await db.close()


# ------------------------------------------------------------ output.set


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        value.agents._code_agents = lambda: True
        yield value


async def test_an_output_set_call_counts_as_a_write(h: Harness) -> None:
    agent, args = await _output_set(h)
    calls = _calls(h, agent)
    result = await calls.run("output.set", args)
    assert result.ok, result.error
    assert calls.written == {"room"}
    # A refused call is no write.
    refused = await calls.run("output.set", {"values": {"other": 1}})
    assert not refused.ok
    assert calls.written == {"room"}


# ------------------------------------------------------------ migration


def test_the_migration_keeps_the_rows_and_accepts_the_new_failure(
    tmp_path: Path,
) -> None:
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
    indexes = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
            " AND tbl_name = 'code_invocations' AND sql IS NOT NULL"
        )
    }
    assert indexes == {"code_invocations_agent", "code_invocations_fingerprint"}
