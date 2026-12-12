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
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.store import delete_agent
from hagent_app.http import ChangeEvents, HttpServer
from hagent_app.outputs import OutputsComponent, OutputSpec, check_value
from hagent_app.outputs import store as store_module
from hagent_app.outputs.spec import OutputValueError
from hagent_app.outputs.store import new_context_id
from hagent_app.pipeline.rules.spec import RuleSpec
from hagent_app.pipeline.turns.prompt import _identity
from hagent_app.tools import ToolContext, ToolExecutor, ToolResult
from hagent_app.tools.stores import StoreError
from helpers.wait import wait_until
from pydantic import ValidationError
from test_backtest import AGREE_WITHIN_ONE, Env, _const, _history, _start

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
    result = await _tool(env, agent, "self.create", {"kind": "output", "spec": spec})
    assert result.ok, (result.error_code, result.error)
    data: dict[str, Any] = result.data
    return data


async def _values(env: Env, agent: Agent) -> dict[str, Any]:
    result = await _tool(env, agent, "self.list", {"kind": "output"})
    assert result.ok, result.error
    return {item["key"]: item for item in result.data}


# ---------------------------------------------------------------- the spec


def test_the_spec_kinds_and_their_values() -> None:
    assert OutputSpec.model_validate(ROOM).value_kind == "text"
    assert OutputSpec.model_validate(ZONE).value_kind == "enum"
    assert OutputSpec.model_validate(TEMP_OUT).value_kind == "number"
    assert OutputSpec.model_validate(HOME).value_kind == "bool"
    # options set the device class enum in the stored form.
    assert OutputSpec.model_validate(ZONE).to_data()["device_class"] == "enum"
    assert check_value(OutputSpec.model_validate(ZONE), "home") == "home"
    assert check_value(OutputSpec.model_validate(TEMP_OUT), 21.5) == 21.5
    assert check_value(OutputSpec.model_validate(HOME), True) is True
    assert check_value(OutputSpec.model_validate(ROOM), None) is None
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
            check_value(OutputSpec.model_validate(spec), value)
    # The longest number that HA keeps as a state still passes.
    assert check_value(OutputSpec.model_validate(TEMP_OUT), 10**254) == 10**254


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
        {**ROOM, "device_class": "timestamp"},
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
        OutputSpec.model_validate(spec)


def test_a_good_spec_with_unicode_text_passes() -> None:
    spec = OutputSpec.model_validate(
        {**ZONE, "name": "Zône 😀", "options": ["à la maison", "away"]}
    )
    assert spec.name == "Zône 😀"
    big = [f"{i:02d}" + "x" * 38 for i in range(100)]
    assert OutputSpec.model_validate({**ZONE, "options": big}).options == big


def test_a_context_id_is_a_ulid() -> None:
    first, second = new_context_id(), new_context_id()
    assert len(first) == 26
    assert first != second
    assert set(first) <= set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")


def test_the_prompt_identity_holds_no_value() -> None:
    item = {
        "id": "i1",
        "key": "room",
        "name": "Room",
        "platform": "sensor",
        "value": "Hall",
        "value_at": "now",
        "last_confirmed": "now",
    }
    assert _identity(item) == {
        "id": "i1",
        "key": "room",
        "name": "Room",
        "platform": "sensor",
    }


# ------------------------------------------------------ the self tools


async def test_an_agent_creates_updates_and_deletes_its_outputs(env: Env) -> None:
    agent = await env.agent()
    created = await _create(env, agent, ZONE)
    assert created["key"] == "zone"
    assert created["unique_id"] == f"{agent.id}_output_zone"
    assert created["value"] is None
    await _create(env, agent, ROOM)
    assert sorted(await _values(env, agent)) == ["room", "zone"]

    # A changed spec with the same key and platform.
    result = await _tool(
        env,
        agent,
        "self.update",
        {
            "kind": "output",
            "item_id": created["id"],
            "spec": {**ZONE, "name": "Where"},
        },
    )
    assert result.ok, result.error
    assert result.data["name"] == "Where"

    for change in ({**ZONE, "key": "place"}, {**HOME, "key": "zone"}):
        result = await _tool(
            env,
            agent,
            "self.update",
            {"kind": "output", "item_id": created["id"], "spec": change},
        )
        assert result.error_code == "fixed_field"

    result = await _tool(
        env,
        agent,
        "self.set_enabled",
        {"kind": "output", "item_id": created["id"], "enabled": False},
    )
    assert result.error_code == "not_supported"

    result = await _tool(
        env, agent, "self.delete", {"kind": "output", "item_id": created["id"]}
    )
    assert result.ok, result.error
    assert sorted(await _values(env, agent)) == ["room"]


async def test_the_definition_limit_and_the_key_checks(env: Env) -> None:
    agent = await env.agent(guardrails__max_outputs=1)
    await _create(env, agent, ROOM)
    result = await _tool(env, agent, "self.create", {"kind": "output", "spec": ZONE})
    assert result.error_code == "limit_reached"

    other = await env.agent(name="Other")
    await _create(env, other, ROOM)
    result = await _tool(env, other, "self.create", {"kind": "output", "spec": ROOM})
    assert result.error_code == "key_in_use"

    result = await _tool(
        env, other, "self.create", {"kind": "output", "spec": {**ROOM, "key": "A"}}
    )
    assert result.error_code == "invalid_spec"


async def test_an_agent_cannot_change_the_output_of_another_agent(env: Env) -> None:
    owner = await env.agent()
    created = await _create(env, owner, ROOM)
    intruder = await env.agent(name="Other")
    for tool, args in [
        ("self.update", {"kind": "output", "item_id": created["id"], "spec": ROOM}),
        ("self.delete", {"kind": "output", "item_id": created["id"]}),
    ]:
        result = await _tool(env, intruder, tool, args)
        assert result.error_code == "not_owner"
    assert sorted(await _values(env, owner)) == ["room"]


async def test_sub_agents_and_parallel_agents_have_no_outputs(env: Env) -> None:
    agent = await env.agent()
    child = dataclasses.replace(agent, parent_agent_id="f" * 32)
    result = await _tool(env, child, "self.create", {"kind": "output", "spec": ROOM})
    assert result.error_code == "sub_agent"

    parallel = await env.agent(name="Fast", outputs=[], concurrency__mode="parallel")
    result = await _tool(env, parallel, "self.create", {"kind": "output", "spec": ROOM})
    assert result.error_code == "parallel_agent"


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


async def test_a_spec_change_that_refuses_the_value_clears_it(env: Env) -> None:
    agent = await env.agent()
    created = await _create(env, agent, ZONE)
    await _tool(env, agent, "output.set", {"values": {"zone": "away"}})
    result = await _tool(
        env,
        agent,
        "self.update",
        {
            "kind": "output",
            "item_id": created["id"],
            "spec": {**ZONE, "options": ["home", "work"]},
        },
    )
    assert result.ok, result.error
    assert result.data["value"] is None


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
        await outputs.create(first.id, "output", OutputSpec(**ROOM).to_data())
        await outputs.create(second.id, "output", OutputSpec(**ROOM).to_data())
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
        spec = OutputSpec(**ROOM).to_data()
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
                await outputs.create(owner.id, "output", OutputSpec(**spec).to_data())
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
            await outputs.create(owner.id, "output", OutputSpec(**TEMP_OUT).to_data())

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
            await outputs.create(owner.id, "output", OutputSpec(**ROOM).to_data())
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


async def test_outputs_that_do_not_fit_the_link_fail_at_create(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review R2: a create or an update that can make the outputs too large
    for the link fails with a clear error. Values count at their largest
    size, so a later value write can never pass the link bound."""
    from hagent_app.link import protocol  # noqa: PLC0415 - patched below
    from hagent_app.outputs import component  # noqa: PLC0415 - read below

    agent = await env.agent()
    room = await _create(env, agent, ROOM)
    one = len(json.dumps([{**(await env.outputs.link_outputs(agent.id))[0]}]))
    monkeypatch.setattr(protocol, "MAX_OUTPUTS_BYTES", one + component.VALUE_ROOM_BYTES)
    result = await _tool(
        env, agent, "self.create", {"kind": "output", "spec": TEMP_OUT}
    )
    assert result.error_code == "outputs_too_large"
    assert "bytes" in (result.error or "")
    assert set(await _values(env, agent)) == {"room"}
    # An update that makes the spec larger also fails and changes nothing.
    result = await _tool(
        env,
        agent,
        "self.update",
        {"kind": "output", "item_id": room["id"], "spec": {**ROOM, "name": "R" * 64}},
    )
    assert result.error_code == "outputs_too_large"
    assert (await _values(env, agent))["room"]["name"] == "Room"
    # At the default bound, the default limit of 100 outputs with the
    # largest options fits.
    monkeypatch.setattr(protocol, "MAX_OUTPUTS_BYTES", 1024 * 1024)
    options = [f"{i:03d}" + "o" * 37 for i in range(100)]
    spec = OutputSpec(**{**ZONE, "options": options}).to_data()
    assert len(json.dumps(options)) >= 4000
    for i in range(99):
        await env.outputs.create(agent.id, "output", {**spec, "key": f"zone{i}"})


async def test_an_update_with_the_same_spec_after_a_delete_is_not_found(
    env: Env,
) -> None:
    """Review R5: the row of a same-spec update comes from the transaction."""
    agent = await env.agent()
    row = await _create(env, agent, ROOM)
    same = await env.outputs.update(
        agent.id, "output", row["id"], OutputSpec(**ROOM).to_data()
    )
    assert same["id"] == row["id"]
    await env.outputs.delete(agent.id, "output", row["id"])
    with pytest.raises(StoreError) as err:
        await env.outputs.update(
            agent.id, "output", row["id"], OutputSpec(**ROOM).to_data()
        )
    assert err.value.code == "not_owner"


async def test_output_set_reports_the_rate_bound(env: Env) -> None:
    agent = await env.agent(guardrails__max_output_changes=1)
    await _create(env, agent, ROOM)
    assert (await _tool(env, agent, "output.set", {"values": {"room": "a"}})).ok
    result = await _tool(env, agent, "output.set", {"values": {"room": "b"}})
    assert result.error_code == "rate_limited"


# ------------------------------------------------------------ rule writes


def test_a_rule_write_is_a_service_call_or_an_output() -> None:
    spec = RuleSpec.model_validate(
        {
            "name": "probe",
            "match": "{{ true }}",
            "action": {"type": "template", "template": "home"},
            "writes": [{"output": "zone", "value": "{{ result }}"}],
        }
    )
    assert ("writes.0.value", "{{ result }}") in spec.templates()
    with pytest.raises(ValidationError):
        RuleSpec.model_validate(
            {
                "name": "probe",
                "match": "{{ true }}",
                "action": {"type": "template", "template": "home"},
                "writes": [{"output": "zone", "value": "x", "service": "a.b"}],
            }
        )


async def test_an_active_rule_writes_a_managed_output(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ZONE)
    await env.rule(
        agent,
        activate=True,
        action={"type": "template", "template": "away"},
        writes=[{"output": "zone", "value": "{{ result }}"}],
    )
    result = await env.invoke(agent)
    assert (result.status, result.path) == ("ok", "rule"), result.error
    assert (await _values(env, agent))["zone"]["value"] == "away"


@pytest.mark.parametrize("bound", [0, 1])
async def test_a_rate_limited_rule_write_ends_the_invocation(
    env: Env, bound: int
) -> None:
    """Review R1: a rule write past the write-rate bound ends the invocation
    with ``rate_limited``. The next handler and the fallback do not run, and
    the rollback does not count it. Bound 0 fails the first write; bound 1
    fails the second write of a rule with two writes."""
    agent = await env.agent(guardrails__max_output_changes=bound)
    await _create(env, agent, ZONE)
    await _create(env, agent, ROOM)
    first = await env.rule(
        agent,
        activate=True,
        action={"type": "template", "template": "away"},
        writes=[
            {"output": "zone", "value": "{{ result }}"},
            {"output": "room", "value": "Hall"},
        ],
    )
    second = await env.rule(
        agent,
        activate=True,
        name="next",
        action={"type": "template", "template": "home"},
        writes=[{"output": "zone", "value": "{{ result }}"}],
    )
    result = await env.invoke(agent)
    assert (result.status, result.error_code) == ("error", "rate_limited")
    assert result.path is None
    assert result.rule_id == first
    assert "rate_limited" in (result.error or "")
    assert env.turns.turns == []
    assert [step["outcome"] for step in result.handler_chain] == ["failed"]
    [version] = (await env.rule_stats(agent, first))["versions"]
    assert (version["matched"], version["errors"]) == (1, 1)
    assert "rate_limited" in version["last_error"]
    [unused] = (await env.rule_stats(agent, second))["versions"]
    assert unused["matched"] == 0
    values = await _values(env, agent)
    assert values["zone"]["value"] == ("away" if bound else None)
    assert values["room"]["value"] is None


async def test_a_rule_cannot_name_an_unknown_output(env: Env) -> None:
    agent = await env.agent()
    other = await env.agent(name="Other")
    await _create(env, other, ZONE)
    spec = {
        "name": "probe",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "away"},
        "writes": [{"output": "zone", "value": "{{ result }}"}],
    }
    result = await _tool(env, agent, "self.create", {"kind": "rule", "spec": spec})
    assert result.error_code == "unknown_output"


async def test_an_old_approval_rule_holds_no_output_write(env: Env) -> None:
    """TASK-159: the app drops the approval rules of an older definition.
    A rule with output writes is valid, and output.set runs."""
    agent = await env.agent(approval__tools=["output.set"])
    await _create(env, agent, ZONE)
    spec = {
        "name": "probe",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "away"},
        "writes": [{"output": "zone", "value": "{{ result }}"}],
    }
    result = await _tool(env, agent, "self.create", {"kind": "rule", "spec": spec})
    assert result.ok, result.error
    written = await _tool(env, agent, "output.set", {"values": {"zone": "home"}})
    assert written.ok, written.error
    assert (await _values(env, agent))["zone"]["value"] == "home"


async def test_a_backtest_checks_output_writes_and_stores_nothing(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ZONE)
    await _history(env, agent, [("18", "home"), ("22", "away")])
    rule_id = await env.rule(
        agent,
        action={"type": "template", "template": "garden"},
        writes=[{"output": "zone", "value": "{{ result }}"}],
    )
    result = await env.backtest.backtester.run(agent, rule_id)
    # garden is not an option: each case fails the output check.
    assert {c["outcome"] for c in result["cases"]} == {"error"}
    rule_id = await env.rule(
        agent,
        name="ok",
        action={"type": "template", "template": "away"},
        writes=[{"output": "zone", "value": "{{ result }}"}],
    )
    result = await env.backtest.backtester.run(agent, rule_id)
    assert result["status"] == "ok"
    assert result["cases"][0]["writes"] == [{"output": "zone", "value": "away"}]
    assert (await _values(env, agent))["zone"]["value"] is None


async def test_a_shadow_rule_never_writes_a_managed_output(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, TEMP_OUT)
    rule_id = await env.rule(
        agent,
        match=WARM,
        action={"type": "template", "template": "40"},
        writes=[{"output": "temp", "value": "{{ result }}"}],
        agreement=AGREE_WITHIN_ONE,
    )
    await env.call(
        agent, "self.set_rule_state", {"rule_id": rule_id, "state": "shadow"}
    )
    await env.temp("22")
    env.turns.answer = _const(41)
    result = await env.invoke(agent)
    assert (result.path, result.result) == ("agent_turn", 41)
    await wait_until(lambda: not env.backtest.shadows.tasks)

    def rows(conn: sqlite3.Connection) -> list[Any]:
        return list(conn.execute("SELECT status, writes FROM rule_shadow_runs"))

    [(status, writes)] = await env.h.db.run(rows)
    assert status == "agreed"
    assert '"output": "temp"' in writes or '"output":"temp"' in writes
    assert (await _values(env, agent))["temp"]["value"] is None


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
        delete_agent(conn, agent.id, "delete")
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
