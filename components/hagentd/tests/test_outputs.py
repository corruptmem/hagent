"""Tests of managed outputs (task-64, ADR 2026-11-26).

- The spec and the value checks.
- The kind ``output`` of the ``self`` tools: create, update, delete, the
  definition limit, sub-agents and the fixed fields.
- ``output.set``: changed and confirmed values, the scope (no foreign
  write), the dry run and the audit log.
- Rule writes: the live stage, the static check, backtests and shadow runs.
- The user routes, the cleanup on agent delete and the change events.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.store import delete_agent
from hagent_app.http import ChangeEvents, HttpServer
from hagent_app.outputs import OutputsComponent, SensorSpec, check_value
from hagent_app.outputs import store as store_module
from hagent_app.outputs.spec import OutputValueError
from hagent_app.outputs.store import new_context_id
from hagent_app.tools import ToolContext, ToolExecutor, ToolResult
from hagent_app.tools.stores import StoreError
from helpers.outputs_env import Env
from helpers.outputs_env import outputs_env as _start
from pydantic import ValidationError

ROOM = {"key": "room", "name": "Room", "platform": "sensor"}
ZONE = {
    "key": "zone",
    "name": "Zone",
    "platform": "sensor",
    "options": ["home", "away"],
    "icon": "mdi:map-marker",
}
TEMP_OUT = {
    "key": "temp",
    "name": "Temperature",
    "platform": "sensor",
    "unit": "°C",
    "device_class": "temperature",
    "state_class": "measurement",
}
HOME = {"key": "home", "name": "Someone home", "platform": "binary_sensor"}
WARM = "{{ states('sensor.lounge_temp') | float > 20 }}"


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with _start(tmp_path) as value:
        yield value


async def _tool(
    env: Env, agent: Agent, tool: str, args: dict[str, Any], *, dry_run: bool = False
) -> ToolResult:
    ctx = ToolContext(agent, invocation_id="inv-out", dry_run=dry_run)
    return await env.tools.executor().execute(ctx, tool, args)


async def _create(env: Env, agent: Agent, spec: dict[str, Any]) -> dict[str, Any]:
    # TASK-255.3 removed the tool self.create: the declarations of a code
    # agent create its outputs through the outputs component.
    return await env.outputs.create(agent.id, "output", spec)


async def _values(env: Env, agent: Agent) -> dict[str, Any]:
    items = await env.outputs.list_items(agent.id, "output")
    return {item["key"]: item for item in items}


# ---------------------------------------------------------------- the spec


def test_the_spec_kinds_and_their_values() -> None:
    assert SensorSpec.model_validate(ROOM).value_kind == "text"
    assert SensorSpec.model_validate(ZONE).value_kind == "enum"
    assert SensorSpec.model_validate(TEMP_OUT).value_kind == "number"
    assert SensorSpec.model_validate(HOME).value_kind == "bool"
    # options set the device class enum in the stored form.
    assert SensorSpec.model_validate(ZONE).to_data()["device_class"] == "enum"
    assert check_value(SensorSpec.model_validate(ZONE), "home") == "home"
    assert check_value(SensorSpec.model_validate(TEMP_OUT), 21.5) == 21.5
    assert check_value(SensorSpec.model_validate(HOME), True) is True
    assert check_value(SensorSpec.model_validate(ROOM), None) is None
    for spec, value in [
        (ZONE, "garden"),
        (TEMP_OUT, "warm"),
        (TEMP_OUT, True),
        (TEMP_OUT, float("nan")),
        (HOME, "on"),
        (ROOM, 3),
        (ROOM, "x" * 256),
        # Review L1: an int past the float range, and one longer than an
        # HA state, fail as a bad value, not as an internal error.
        (TEMP_OUT, 10**400),
        (TEMP_OUT, 10**300),
        (TEMP_OUT, 10**256),
        (TEMP_OUT, float("inf")),
    ]:
        with pytest.raises(OutputValueError):
            check_value(SensorSpec.model_validate(spec), value)
    # The longest number that HA keeps as a state still passes.
    assert check_value(SensorSpec.model_validate(TEMP_OUT), 10**254) == 10**254


@pytest.mark.parametrize(
    "spec",
    [
        {**ROOM, "key": "Room"},
        {**ROOM, "key": "1room"},
        {**ROOM, "name": ""},
        {**ROOM, "platform": "switch"},
        {**ROOM, "extra": 1},
        {**HOME, "unit": "W"},
        {**ZONE, "unit": "W"},
        {**ZONE, "options": ["home", "home"]},
        {**ROOM, "device_class": "enum"},
        {**ROOM, "device_class": "timestamp", "unit": "s"},
        {**ROOM, "icon": "fa:house"},
        # Review N1: control and format characters (bidi, zero-width, C1).
        {**ROOM, "name": "Sta\u202etus"},
        {**ROOM, "name": "Ro\u200bom"},
        {**ROOM, "name": "Ro\x85om"},
        {**ROOM, "name": "Room\x7f"},
        {**TEMP_OUT, "unit": "\u2066C"},
        {**ZONE, "options": ["home", "a\ufeffway"]},
        # Review N2: a device class that HA does not know.
        {**ROOM, "device_class": "banana"},
        {**HOME, "device_class": "temperature"},
        # Review M2: the options are at most 4096 bytes in total.
        {**ZONE, "options": [f"{i:03d}" + "\U0001f600" * 24 for i in range(50)]},
    ],
)
def test_a_bad_spec_fails(spec: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SensorSpec.model_validate(spec)


def test_a_good_spec_with_unicode_text_passes() -> None:
    spec = SensorSpec.model_validate(
        {**ZONE, "name": "Zône 😀", "options": ["à la maison", "away"]}
    )
    assert spec.name == "Zône 😀"
    big = [f"{i:02d}" + "x" * 38 for i in range(100)]
    assert SensorSpec.model_validate({**ZONE, "options": big}).options == big


def test_a_context_id_is_a_ulid() -> None:
    first, second = new_context_id(), new_context_id()
    assert len(first) == 26
    assert first != second
    assert set(first) <= set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")


# ------------------------------------------------------ the self tools


# ------------------------------------------------------------- output.set


async def test_output_set_stores_changed_and_confirmed_values(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ZONE)
    await _create(env, agent, TEMP_OUT)
    result = await _tool(
        env, agent, "output.set", {"values": {"zone": "home", "temp": 20.5}}
    )
    assert result.ok, result.error
    assert sorted(result.data["changed"]) == ["temp", "zone"]
    first = await _values(env, agent)
    assert first["zone"]["value"] == "home"
    assert first["temp"]["value"] == 20.5
    assert first["zone"]["last_confirmed"] == first["zone"]["value_at"]

    # The same value again is a confirmation: only last_confirmed moves.
    result = await _tool(env, agent, "output.set", {"values": {"zone": "home"}})
    assert result.ok, result.error
    assert (result.data["changed"], result.data["confirmed"]) == ([], ["zone"])
    second = await _values(env, agent)
    assert second["zone"]["value_at"] == first["zone"]["value_at"]
    assert second["zone"]["last_confirmed"] > first["zone"]["last_confirmed"]

    # A bad value fails before any value is stored.
    result = await _tool(
        env, agent, "output.set", {"values": {"temp": 19.0, "zone": "garden"}}
    )
    assert result.error_code == "invalid_value"
    assert (await _values(env, agent))["temp"]["value"] == 20.5

    # The audit log records each permitted write as a change.
    audit = await env.h.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM tool_audit WHERE tool = 'output.set'"
            " AND decision = 'allowed'"
        ).fetchone()[0]
    )
    assert audit == 2


async def test_output_set_never_writes_the_output_of_another_agent(env: Env) -> None:
    """Two agents have the key room. A write of one agent never reaches the
    output of the other: the keys resolve for the invocation agent only."""
    first = await env.agent(name="First")
    second = await env.agent(name="Second")
    await _create(env, first, ROOM)
    await _create(env, second, ROOM)
    result = await _tool(env, first, "output.set", {"values": {"room": "Hall"}})
    assert result.ok, result.error
    assert (await _values(env, first))["room"]["value"] == "Hall"
    assert (await _values(env, second))["room"]["value"] is None

    # An agent with no output of this key gets unknown_output.
    third = await env.agent(name="Third")
    result = await _tool(env, third, "output.set", {"values": {"room": "Attic"}})
    assert result.error_code == "unknown_output"
    assert (await _values(env, first))["room"]["value"] == "Hall"


async def test_a_dry_run_of_output_set_stores_nothing(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    result = await _tool(
        env, agent, "output.set", {"values": {"room": "Hall"}}, dry_run=True
    )
    assert result.ok, result.error
    assert result.data["dry_run"] is True
    assert (await _values(env, agent))["room"]["value"] is None


async def test_the_change_events_skip_a_confirmation(tmp_path: Path) -> None:
    """The link sends a snapshot on each event; a confirmation sends none."""
    async with _start(tmp_path) as env:
        events = ChangeEvents()
        seen: list[Any] = []
        events.subscribe(seen.append)
        outputs = OutputsComponent(events)
        outputs.bind(env.h.db)
        first = await env.agent(name="First")
        second = await env.agent(name="Second")
        await outputs.create(first.id, "output", SensorSpec(**ROOM).to_data())
        await outputs.create(second.id, "output", SensorSpec(**ROOM).to_data())
        seen.clear()
        await outputs.set_values(first.id, {"room": "Hall"}, context_id="c1")
        await outputs.set_values(first.id, {"room": "Hall"}, context_id="c2")
        assert [(e.topic, e.action, e.id) for e in seen] == [
            ("outputs", "value", first.id)
        ]
        [link] = await outputs.link_outputs(first.id)
        assert (link["value"], link["context_id"]) == ("Hall", "c1")
        [other] = await outputs.link_outputs(second.id)
        assert other["value"] is None


async def test_an_update_with_the_same_spec_publishes_nothing(
    tmp_path: Path,
) -> None:
    """Review N3: no event, so the link sends no snapshot."""
    async with _start(tmp_path) as env:
        events = ChangeEvents()
        seen: list[Any] = []
        events.subscribe(seen.append)
        outputs = OutputsComponent(events)
        outputs.bind(env.h.db)
        agent = await env.agent()
        spec = SensorSpec(**ROOM).to_data()
        row = await outputs.create(agent.id, "output", spec)
        await outputs.set_values(agent.id, {"room": "Hall"}, context_id="c1")
        seen.clear()
        same = await outputs.update(agent.id, "output", row["id"], dict(spec))
        assert same["value"] == "Hall"
        assert seen == []
        await outputs.update(agent.id, "output", row["id"], {**spec, "name": "Where"})
        assert [(e.topic, e.action) for e in seen] == [("outputs", "updated")]


async def test_value_changes_have_a_rate_bound_for_each_agent(
    tmp_path: Path,
) -> None:
    """Review L4: a write past the bound stores nothing and says why. A
    confirmation does not count. The bound is per agent."""
    now = [0.0]
    async with _start(tmp_path) as env:
        outputs = OutputsComponent(window=60, clock=lambda: now[0])
        outputs.bind(env.h.db)
        agent = await env.agent(name="Fast", guardrails__max_output_changes=3)
        other = await env.agent(name="Other", guardrails__max_output_changes=3)
        for owner in (agent, other):
            for spec in (ROOM, TEMP_OUT):
                await outputs.create(owner.id, "output", SensorSpec(**spec).to_data())
        await outputs.set_values(agent.id, {"room": "a", "temp": 1}, context_id="c")
        await outputs.set_values(agent.id, {"room": "a"}, context_id="c")  # confirm
        await outputs.set_values(agent.id, {"room": "b"}, context_id="c")
        with pytest.raises(StoreError) as err:
            await outputs.set_values(agent.id, {"room": "c"}, context_id="c")
        assert err.value.code == "rate_limited"
        assert "at most 3" in err.value.message
        assert {r["key"]: r["value"] for r in await outputs.link_outputs(agent.id)} == {
            "room": "b",
            "temp": 1,
        }
        # Two changes in one call count as two and fail together.
        await outputs.set_values(other.id, {"room": "x", "temp": 2}, context_id="c")
        with pytest.raises(StoreError):
            await outputs.set_values(other.id, {"room": "y", "temp": 3}, context_id="c")
        # After the window, the agent can write again.
        now[0] = 61.0
        await outputs.set_values(agent.id, {"room": "c"}, context_id="c")
        assert (await outputs.link_outputs(agent.id))[0]["value"] == "c"


async def test_the_rate_bound_is_the_guardrail_of_each_agent(
    tmp_path: Path,
) -> None:
    """TASK-241.5: guardrails.max_output_changes sets the bound of each
    agent. The default is 120. A raised bound lets more changes through, and
    a lowered bound refuses earlier. The message names the field."""
    now = [0.0]
    async with _start(tmp_path) as env:
        outputs = OutputsComponent(window=60, clock=lambda: now[0])
        outputs.bind(env.h.db)
        default = await env.agent(name="Default")
        raised = await env.agent(name="Raised", guardrails__max_output_changes=200)
        lowered = await env.agent(name="Lowered", guardrails__max_output_changes=2)
        assert default.definition.guardrails.max_output_changes == 120
        for owner in (default, raised, lowered):
            await outputs.create(owner.id, "output", SensorSpec(**TEMP_OUT).to_data())

        async def change(agent_id: str, times: int) -> None:
            for i in range(times):
                await outputs.set_values(agent_id, {"temp": i}, context_id="c")

        await change(default.id, 120)
        with pytest.raises(StoreError) as err:
            await outputs.set_values(default.id, {"temp": -1}, context_id="c")
        assert err.value.code == "rate_limited"
        assert "at most 120" in err.value.message
        assert "guardrails.max_output_changes" in err.value.message

        await change(raised.id, 200)
        with pytest.raises(StoreError) as err:
            await outputs.set_values(raised.id, {"temp": -1}, context_id="c")
        assert "at most 200" in err.value.message

        await change(lowered.id, 2)
        with pytest.raises(StoreError) as err:
            await outputs.set_values(lowered.id, {"temp": -1}, context_id="c")
        assert "at most 2" in err.value.message


async def test_a_failed_write_uses_no_quota_and_idle_agents_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review R3: the bound counts only committed changes, and it forgets
    an agent with no change inside the window."""
    now = [0.0]
    async with _start(tmp_path) as env:
        outputs = OutputsComponent(window=60, clock=lambda: now[0])
        outputs.bind(env.h.db)
        agent = await env.agent(name="Fast", guardrails__max_output_changes=1)
        other = await env.agent(name="Other", guardrails__max_output_changes=1)
        for owner in (agent, other):
            await outputs.create(owner.id, "output", SensorSpec(**ROOM).to_data())
        real = store_module.set_value

        def broken(*args: Any, **kwargs: Any) -> None:
            msg = "database is locked"
            raise sqlite3.OperationalError(msg)

        monkeypatch.setattr(store_module, "set_value", broken)
        with pytest.raises(sqlite3.OperationalError):
            await outputs.set_values(agent.id, {"room": "a"}, context_id="c")
        monkeypatch.setattr(store_module, "set_value", real)
        # The failed write stored nothing and used no quota.
        await outputs.set_values(agent.id, {"room": "a"}, context_id="c")
        assert set(outputs._changes) == {agent.id}
        # After the window, a write of another agent forgets the idle one.
        now[0] = 61.0
        await outputs.set_values(other.id, {"room": "b"}, context_id="c")
        assert set(outputs._changes) == {other.id}


async def test_an_update_with_the_same_spec_after_a_delete_is_not_found(
    env: Env,
) -> None:
    """Review R5: the row of a same-spec update comes from the transaction."""
    agent = await env.agent()
    row = await _create(env, agent, ROOM)
    same = await env.outputs.update(
        agent.id, "output", row["id"], SensorSpec(**ROOM).to_data()
    )
    assert same["id"] == row["id"]
    await env.outputs.delete(agent.id, "output", row["id"])
    with pytest.raises(StoreError) as err:
        await env.outputs.update(
            agent.id, "output", row["id"], SensorSpec(**ROOM).to_data()
        )
    assert err.value.code == "not_owner"


async def test_output_set_reports_the_rate_bound(env: Env) -> None:
    agent = await env.agent(guardrails__max_output_changes=1)
    await _create(env, agent, ROOM)
    assert (await _tool(env, agent, "output.set", {"values": {"room": "a"}})).ok
    result = await _tool(env, agent, "output.set", {"values": {"room": "b"}})
    assert result.error_code == "rate_limited"


# ------------------------------------------------------------ rule writes


# ------------------------------------------------------ routes and cleanup


@pytest.fixture
async def api(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.outputs.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        yield client


async def test_the_user_lists_and_deletes_managed_outputs(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, ZONE)
    base = f"/api/agents/{agent.id}/outputs"
    resp = await api.get(base)
    assert resp.status == 200
    body = await resp.json()
    assert [i["key"] for i in body["items"]] == ["room", "zone"]
    resp = await api.delete(f"{base}/zone")
    assert (resp.status, (await resp.json())["deleted"]) == (200, "zone")
    resp = await api.delete(f"{base}/zone")
    assert resp.status == 404
    resp = await api.get(f"/api/agents/{'0' * 32}/outputs")
    assert resp.status == 404
    assert sorted(await _values(env, agent)) == ["room"]


async def test_an_agent_delete_removes_its_outputs(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)

    def run(conn: sqlite3.Connection) -> int:
        delete_agent(conn, agent.id)
        return int(conn.execute("SELECT COUNT(*) FROM managed_outputs").fetchone()[0])

    assert await env.h.db.run(run) == 0


class RecordingCalls:
    """A ``ServiceCallObserver`` that records each call (design section 12)."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[str | None] = []

    def call_started(self, agent_id: str) -> int:
        self.started.append(agent_id)
        return len(self.started)

    def call_finished(self, token: int, context_id: str | None) -> None:
        self.finished.append(context_id)


async def test_output_set_gives_its_context_id_to_the_own_write_tracker(
    env: Env,
) -> None:
    agent = await env.agent()
    await _create(env, agent, ZONE)
    calls = RecordingCalls()
    base = env.tools.executor()
    assert env.tools.audit is not None
    executor = ToolExecutor(dataclasses.replace(base.env, calls=calls), env.tools.audit)
    ctx = ToolContext(agent, invocation_id="inv-ctx")
    result = await executor.execute(ctx, "output.set", {"values": {"zone": "home"}})
    assert result.ok, result.error
    assert calls.started == [agent.id]
    [context_id] = calls.finished
    assert context_id is not None
    [link] = await env.outputs.link_outputs(agent.id)
    assert link["context_id"] == context_id
