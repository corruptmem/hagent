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

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.store import delete_agent
from hagent_app.outputs import OutputsComponent, SensorSpec, check_value
from hagent_app.outputs.spec import OutputValueError
from hagent_app.tools import ToolContext, ToolResult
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


# ------------------------------------------------------------ rule writes


# ------------------------------------------------------ routes and cleanup


async def test_an_agent_delete_removes_its_outputs(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)

    def run(conn: sqlite3.Connection) -> int:
        delete_agent(conn, agent.id)
        return int(conn.execute("SELECT COUNT(*) FROM managed_outputs").fetchone()[0])

    assert await env.h.db.run(run) == 0
