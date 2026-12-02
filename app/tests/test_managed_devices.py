"""Tests of managed devices (TASK-137).

- The device spec and the output field ``device``.
- The kind ``device`` of the ``self`` tools: create, update, delete, the
  fixed key, the runaway bound, sub-agents and the scope (no foreign
  change).
- The device of an output: ``unknown_device`` and ``device_in_use``.
- The user route lists the devices, and an agent delete removes them.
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
from hagent_app.outputs import OutputsComponent, OutputSpec
from hagent_app.outputs.spec import MAX_DEVICES, DeviceSpec
from hagent_app.tools import ToolContext, ToolResult
from hagent_app.turns.prompt import BaseParts
from pydantic import ValidationError
from test_backtest import Env, _start

ROOM = {"key": "room", "name": "Room", "platform": "sensor"}
BEDROOM = {
    "key": "bedroom",
    "name": "Bedroom Climate Fusion",
    "suggested_area": "bedroom",
    "model": "Climate Fusion",
}


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with _start(tmp_path) as value:
        yield value


async def _tool(env: Env, agent: Agent, tool: str, args: dict[str, Any]) -> ToolResult:
    ctx = ToolContext(agent, invocation_id="inv-dev")
    return await env.tools.executor().execute(ctx, tool, args)


async def _create(
    env: Env, agent: Agent, kind: str, spec: dict[str, Any]
) -> dict[str, Any]:
    result = await _tool(env, agent, "self.create", {"kind": kind, "spec": spec})
    assert result.ok, (result.error_code, result.error)
    data: dict[str, Any] = result.data
    return data


async def _list(env: Env, agent: Agent, kind: str) -> dict[str, dict[str, Any]]:
    result = await _tool(env, agent, "self.list", {"kind": kind})
    assert result.ok, result.error
    return {item["key"]: item for item in result.data}


def test_the_device_spec() -> None:
    assert DeviceSpec.model_validate(BEDROOM).to_data() == BEDROOM
    assert DeviceSpec.model_validate({"key": "a", "name": " A "}).to_data() == {
        "key": "a",
        "name": "A",
    }
    for bad in (
        {"key": "A", "name": "x"},
        {"key": "a", "name": ""},
        {"key": "a", "name": "x" * 65},
        {"key": "a", "name": "a\u202eb"},
        {"key": "a", "name": "x", "suggested_area": "x" * 101},
        {"key": "a", "name": "x", "suggested_area": "a\x00"},
        {"key": "a", "name": "x", "model": ""},
        {"key": "a", "name": "x", "area": "bedroom"},
    ):
        with pytest.raises(ValidationError):
            DeviceSpec.model_validate(bad)
    # The output field: a key, and absent from the stored form when unset.
    assert OutputSpec.model_validate(ROOM).to_data() == ROOM
    spec = OutputSpec.model_validate({**ROOM, "device": "bedroom"})
    assert spec.to_data()["device"] == "bedroom"
    with pytest.raises(ValidationError):
        OutputSpec.model_validate({**ROOM, "device": "Bed Room"})


async def test_an_agent_creates_updates_and_deletes_its_devices(env: Env) -> None:
    agent = await env.agent()
    device = await _create(env, agent, "device", BEDROOM)
    assert device["identifier"] == f"{agent.id}_device_bedroom"
    assert device["spec"] == BEDROOM

    result = await _tool(
        env,
        agent,
        "self.update",
        {"kind": "device", "item_id": device["id"], "spec": {**BEDROOM, "name": "Bed"}},
    )
    assert result.ok, result.error
    assert result.data["name"] == "Bed"
    result = await _tool(
        env,
        agent,
        "self.update",
        {"kind": "device", "item_id": device["id"], "spec": {**BEDROOM, "key": "b"}},
    )
    assert result.error_code == "fixed_field"
    result = await _tool(env, agent, "self.create", {"kind": "device", "spec": BEDROOM})
    assert result.error_code == "key_in_use"
    result = await _tool(
        env, agent, "self.create", {"kind": "device", "spec": {"key": "x"}}
    )
    assert result.error_code == "invalid_spec"

    result = await _tool(
        env, agent, "self.delete", {"kind": "device", "item_id": device["id"]}
    )
    assert result.ok, result.error
    assert await _list(env, agent, "device") == {}


async def test_an_output_names_a_device_of_its_own_agent(env: Env) -> None:
    agent = await env.agent()
    other = await env.agent(name="Other")
    # A device of another agent is an unknown device.
    await _create(env, other, "device", BEDROOM)
    result = await _tool(
        env,
        agent,
        "self.create",
        {"kind": "output", "spec": {**ROOM, "device": "bedroom"}},
    )
    assert result.error_code == "unknown_device"
    assert await _list(env, agent, "output") == {}

    device = await _create(env, agent, "device", BEDROOM)
    output = await _create(env, agent, "output", {**ROOM, "device": "bedroom"})
    assert output["spec"]["device"] == "bedroom"

    # The device is in use: the delete fails and names the output.
    result = await _tool(
        env, agent, "self.delete", {"kind": "device", "item_id": device["id"]}
    )
    assert result.error_code == "device_in_use"
    assert "room" in (result.error or "")
    assert "bedroom" in await _list(env, agent, "device")

    # A move to an unknown device fails; a move to the agent device passes.
    result = await _tool(
        env,
        agent,
        "self.update",
        {"kind": "output", "item_id": output["id"], "spec": {**ROOM, "device": "x"}},
    )
    assert result.error_code == "unknown_device"
    result = await _tool(
        env,
        agent,
        "self.update",
        {"kind": "output", "item_id": output["id"], "spec": ROOM},
    )
    assert result.ok, result.error
    result = await _tool(
        env, agent, "self.delete", {"kind": "device", "item_id": device["id"]}
    )
    assert result.ok, result.error


async def test_an_agent_cannot_change_the_device_of_another_agent(env: Env) -> None:
    """The scope test of the new kind: a call with the item ID of another
    agent's device fails with not_owner and never reaches the store."""
    owner = await env.agent()
    device = await _create(env, owner, "device", BEDROOM)
    intruder = await env.agent(name="Other")
    calls: list[str] = []
    outputs = env.outputs
    for name in ("update", "delete"):
        original = getattr(outputs, name)

        async def spy(
            *args: Any, _name: str = name, _f: Any = original, **kw: Any
        ) -> Any:
            calls.append(_name)
            return await _f(*args, **kw)

        setattr(outputs, name, spy)
    for tool, args in [
        ("self.update", {"kind": "device", "item_id": device["id"], "spec": BEDROOM}),
        ("self.delete", {"kind": "device", "item_id": device["id"]}),
    ]:
        result = await _tool(env, intruder, tool, args)
        assert result.error_code == "not_owner"
    assert calls == []
    assert list(await _list(env, owner, "device")) == ["bedroom"]
    # The owner of an output item ID is not the owner of a device.
    output = await _create(env, owner, "output", ROOM)
    result = await _tool(
        env, owner, "self.delete", {"kind": "device", "item_id": output["id"]}
    )
    assert result.error_code == "not_owner"


async def test_the_runaway_bound_and_sub_agents(env: Env) -> None:
    agent = await env.agent()
    for index in range(MAX_DEVICES):
        await env.outputs.create(
            agent.id, "device", {"key": f"d{index}", "name": f"D {index}"}
        )
    result = await _tool(env, agent, "self.create", {"kind": "device", "spec": BEDROOM})
    assert result.error_code == "limit_reached"

    child = dataclasses.replace(agent, parent_agent_id="f" * 32)
    result = await _tool(env, child, "self.create", {"kind": "device", "spec": BEDROOM})
    assert result.error_code == "sub_agent"


async def test_device_changes_publish_the_outputs_event(tmp_path: Path) -> None:
    """The link sends the snapshot again on each device change."""
    async with _start(tmp_path) as env:
        events = ChangeEvents()
        seen: list[Any] = []
        events.subscribe(seen.append)
        outputs = OutputsComponent(events)
        outputs.bind(env.h.db)
        agent = await env.agent()
        device = await outputs.create(agent.id, "device", BEDROOM)
        await outputs.update(agent.id, "device", device["id"], BEDROOM)
        await outputs.update(
            agent.id, "device", device["id"], {**BEDROOM, "model": "B"}
        )
        await outputs.delete(agent.id, "device", device["id"])
        # The update with the same spec publishes nothing.
        assert [(e.topic, e.action) for e in seen] == [
            ("outputs", "device_created"),
            ("outputs", "device_updated"),
            ("outputs", "device_deleted"),
        ]


async def test_the_link_form_names_the_device(env: Env) -> None:
    agent = await env.agent()
    await env.outputs.create(agent.id, "device", BEDROOM)
    await env.outputs.create(agent.id, "output", {**ROOM, "device": "bedroom"})
    await env.outputs.create(agent.id, "output", {**ROOM, "key": "hall"})
    assert await env.outputs.link_devices(agent.id) == [
        {
            "key": "bedroom",
            "name": "Bedroom Climate Fusion",
            "suggested_area": "bedroom",
            "model": "Climate Fusion",
        }
    ]
    outputs = {o["key"]: o for o in await env.outputs.link_outputs(agent.id)}
    assert outputs["room"]["device"] == "bedroom"
    assert outputs["hall"]["device"] is None


def test_the_base_prompt_lists_devices_only_when_there_are_some() -> None:
    def parts(items: dict[str, dict[str, str]]) -> str:
        return BaseParts(
            instructions="x", scopes="scopes", tools="", memory=False, items=items
        ).render()

    empty = parts({k: {} for k in ("rule", "schedule", "subscription", "output")})
    assert "Managed devices" not in empty
    assert "Managed outputs (0)" in empty
    one = parts({"device": {"d1": '{"key":"bedroom"}'}})
    assert 'Managed devices (1):\n- {"key":"bedroom"}' in one


@pytest.fixture
async def api(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.outputs.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        yield client


async def test_the_outputs_route_lists_the_devices(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await env.outputs.create(agent.id, "device", BEDROOM)
    await env.outputs.create(agent.id, "output", {**ROOM, "device": "bedroom"})
    resp = await api.get(f"/api/agents/{agent.id}/outputs")
    assert resp.status == 200
    body = await resp.json()
    [device] = body["devices"]
    assert (device["key"], device["name"]) == ("bedroom", "Bedroom Climate Fusion")
    [item] = body["items"]
    assert item["spec"]["device"] == "bedroom"


async def test_an_agent_delete_removes_its_devices(env: Env) -> None:
    agent = await env.agent()
    await env.outputs.create(agent.id, "device", BEDROOM)

    def run(conn: sqlite3.Connection) -> int:
        delete_agent(conn, agent.id, "delete")
        return int(conn.execute("SELECT COUNT(*) FROM managed_devices").fetchone()[0])

    assert await env.h.db.run(run) == 0
