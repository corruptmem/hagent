"""Tests of managed devices (TASK-137).

- The device spec and the output field ``device``.
- The kind ``device`` of the ``self`` tools: create, update, delete, the
  fixed key, the runaway bound, sub-agents and the scope (no foreign
  change).
- The device of an output: ``unknown_device`` and ``device_in_use``.
- The user route lists the devices, and an agent delete removes them.
"""

from __future__ import annotations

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
from hagent_app.outputs.spec import DeviceSpec
from hagent_app.tools import ToolContext, ToolResult
from hagent_app.tools.stores import StateKind
from helpers.outputs_env import Env
from helpers.outputs_env import outputs_env as _start
from pydantic import ValidationError

ROOM = {"key": "room", "name": "Room", "platform": "sensor"}
BEDROOM = {
    "key": "bedroom",
    "name": "Bedroom Readings",
    "suggested_area": "bedroom",
    "model": "Room readings",
}


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with _start(tmp_path) as value:
        yield value


async def _tool(env: Env, agent: Agent, tool: str, args: dict[str, Any]) -> ToolResult:
    ctx = ToolContext(agent, invocation_id="inv-dev")
    return await env.tools.executor().execute(ctx, tool, args)


async def _create(
    env: Env, agent: Agent, kind: StateKind, spec: dict[str, Any]
) -> dict[str, Any]:
    # TASK-255.3 removed the tool self.create.
    return await env.outputs.create(agent.id, kind, spec)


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
            "name": "Bedroom Readings",
            "suggested_area": "bedroom",
            "model": "Room readings",
        }
    ]
    outputs = {o["key"]: o for o in await env.outputs.link_outputs(agent.id)}
    assert outputs["room"]["device"] == "bedroom"
    assert outputs["hall"]["device"] is None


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
    assert (device["key"], device["name"]) == ("bedroom", "Bedroom Readings")
    [item] = body["items"]
    assert item["spec"]["device"] == "bedroom"


async def test_an_agent_delete_removes_its_devices(env: Env) -> None:
    agent = await env.agent()
    await env.outputs.create(agent.id, "device", BEDROOM)

    def run(conn: sqlite3.Connection) -> int:
        delete_agent(conn, agent.id, "delete")
        return int(conn.execute("SELECT COUNT(*) FROM managed_devices").fetchone()[0])

    assert await env.h.db.run(run) == 0
