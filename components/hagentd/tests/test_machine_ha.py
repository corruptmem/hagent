"""TASK-210.4: the HA paths of the machine channel (design-machine 5.2).

Each test runs the channel on a UNIX socket against the fake HA with the
sample home (``helpers.home``). The safety rule of AGENTS.md: an HA call
outside the scope never reaches HA, on each path.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import pytest
from hagent_app import json_text
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.ha import paging
from hagent_app.ha.client import HAError
from hagent_app.machine import ha_api, ha_routes
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.directory import Directory
from hagent_app.machine.ha_api import HAGateway, HAServices, event_fate
from hagent_app.maintenance import RunGate
from hagent_app.tools import registry as registry_module
from hagent_app.tools.scope import ENTITY_ID, agent_scope
from helpers.agents import definition
from helpers.answers import taken
from helpers.fake_ha import FakeCommandError
from helpers.fake_incus import short_dir
from helpers.gate import LISTS, Gate, Pause
from helpers.home import DEV_KITCHEN
from helpers.jump_clock import jump_clock
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, wait_until

URL = "http://127.0.0.1:3180"
KITCHEN = {"level": "control", "scope": {"areas": ["kitchen"]}}
# The kitchen area: light.kitchen (through its device) and switch.kettle
# (own area). number.kitchen_level is no indirect target, and
# light.kitchen_spot has the area lounge of its own.
KITCHEN_IDS = ["light.kitchen", "switch.kettle"]


@dataclass
class Env:
    h: Harness
    gateway: HAGateway
    agent: Agent
    sock: Path
    gate: RunGate
    server: ChannelServer

    async def call(
        self, method: str, path: str, body: Any = None
    ) -> tuple[int, Any, Any]:
        connector = aiohttp.UnixConnector(path=str(self.sock))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(
                method,
                URL + path,
                data=None if body is None else json.dumps(body),
                headers={"Authorization": "Bearer hagent"},
            ) as response,
        ):
            return (
                response.status,
                await response.json(content_type=None),
                response.headers,
            )

    async def audit(self) -> list[dict[str, Any]]:
        def run(conn: Any) -> list[dict[str, Any]]:
            rows = conn.execute("SELECT * FROM tool_audit ORDER BY id").fetchall()
            return [dict(r) for r in rows]

        return await self.h.db.run(run)

    async def rescope(self, ha: dict[str, Any]) -> None:
        current = await self.h.agents.get(self.agent.id)
        data = json.loads(current.definition.model_dump_json())
        data["tools"]["ha"] = ha
        await self.h.agents.update(
            self.agent.id, AgentDefinition.from_json(json.dumps(data))
        )
        self.gateway.invalidate(self.agent.id)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h, short_dir() as folder:
        agent = await h.agent(tools__ha=KITCHEN)
        services = HAServices(
            reader=h.agents.reader,
            ha=h.client,
            states=h.states,
            grounds=h.grounds,
            executor=lambda: h.executor,
            registry=lambda: h.registry,
            audit=lambda: h.audit,
        )
        gateway = HAGateway(services)

        async def facts(_agent_id: str) -> dict[str, Any] | None:
            return {}

        channel = ChannelServices(
            ha=gateway,
            ha_client=h.client,
            directory=Directory(services, gateway),
            outputs=None if h.outputs is None else h.outputs.component,
        )
        server = ChannelServer(facts, channel)
        sock = folder / "hagent.sock"
        await server.open(agent.id, sock, None)
        try:
            h.reset()
            yield Env(h, gateway, agent, sock, channel.gate, server)
        finally:
            await server.close_all()


def _service_calls(env: Env) -> list[dict[str, Any]]:
    return env.h.ha.commands_of("call_service")


# ------------------------------------------------------------------- REST


async def test_the_api_root_answers(env: Env) -> None:
    status, body, _ = await env.call("GET", "/ha/api/")
    assert (status, body) == (200, {"message": "API running."})


async def test_states_hold_only_the_read_scope(env: Env) -> None:
    status, body, headers = await env.call("GET", "/ha/api/states")
    assert status == 200
    assert sorted(s["entity_id"] for s in body) == KITCHEN_IDS
    assert headers["Hagent-Request"]
    assert {"state", "attributes", "last_changed", "context"} <= set(body[0])
    status, body, _ = await env.call("GET", "/ha/api/states/light.kitchen")
    assert (status, body["entity_id"]) == (200, "light.kitchen")
    # Outside the scope and unknown give the same answer.
    for entity_id in ("light.lounge", "light.no_such_light", "not-an-id"):
        status, body, headers = await env.call("GET", f"/ha/api/states/{entity_id}")
        assert status == 404
        assert body["code"] == "not_found"
        assert headers["Hagent-Error"] == "not_found"
    rows = await env.audit()
    assert rows
    assert {(r["origin"], r["machine"]) for r in rows} == {(None, 1)}
    assert {r["code_read"] for r in rows} == {1}


async def test_an_out_of_scope_service_call_never_reaches_ha(env: Env) -> None:
    for path, body in (
        ("/ha/api/services/light/turn_on", {"entity_id": "light.lounge"}),
        ("/ha/api/services/light/turn_on", {"area_id": "lounge"}),
        ("/ha/api/services/script/turn_on", {"entity_id": "script.morning"}),
        ("/ha/api/services/light/turn_on", {"entity_id": "all"}),
    ):
        status, reply, headers = await env.call("POST", path, body)
        assert status == 403, (path, body)
        assert reply["code"] == "scope_denied"
        assert headers["x-should-retry"] == "false"
    assert _service_calls(env) == []
    rows = await env.audit()
    assert [r["decision"] for r in rows] == ["denied"] * 4
    assert {(r["origin"], r["machine"]) for r in rows} == {(None, 1)}


async def test_an_in_scope_service_call_runs_with_its_audit_row(env: Env) -> None:
    status, body, _ = await env.call(
        "POST", "/ha/api/services/light/turn_on", {"entity_id": "light.kitchen"}
    )
    assert (status, body) == (200, [])
    [call] = _service_calls(env)
    assert call["target"] == {"entity_id": ["light.kitchen"]}
    [row] = await env.audit()
    assert (row["tool"], row["origin"], row["machine"], row["status"]) == (
        "ha.call_service",
        None,
        1,
        "ok",
    )
    assert row["code_read"] == 0


async def test_history_holds_only_the_read_scope(env: Env) -> None:
    # The fake sends the history of every entity; the channel filters.
    status, body, _ = await env.call(
        "GET", "/ha/api/history/period/2026-12-09T00:00:00Z"
    )
    assert status == 200
    assert sorted(rows[0]["entity_id"] for rows in body) == KITCHEN_IDS
    # The app reads the period in pages (TASK-188): each page has the scope.
    pages = env.h.ha.commands_of("history/history_during_period")
    assert pages
    assert all(page["entity_ids"] == KITCHEN_IDS for page in pages)
    status, body, _ = await env.call(
        "GET",
        "/ha/api/history/period/2026-12-09T00:00:00Z"
        "?filter_entity_id=light.lounge,light.kitchen",
    )
    assert [rows[0]["entity_id"] for rows in body] == ["light.kitchen"]
    env.h.ha.commands.clear()
    status, body, _ = await env.call(
        "GET", "/ha/api/history/period/2026-12-09T00:00:00Z?filter_entity_id=lock.front"
    )
    assert (status, body) == (200, [])
    assert env.h.ha.commands_of("history/history_during_period") == []


async def test_history_and_logbook_without_a_time_start_one_day_ago(
    env: Env,
) -> None:
    """N4: HA reads the last day when the path has no time."""
    env.h.ha.handlers["logbook/get_events"] = lambda _ha, _msg: []
    before = datetime.now(UTC) - timedelta(days=1, minutes=1)
    status, _, _ = await env.call("GET", "/ha/api/history/period")
    assert status == 200
    status, _, _ = await env.call("GET", "/ha/api/logbook")
    assert status == 200
    # The first page starts at the start of the period.
    history = env.h.ha.commands_of("history/history_during_period")[0]
    logbook = env.h.ha.commands_of("logbook/get_events")[0]
    for command in (history, logbook):
        start = datetime.fromisoformat(command["start_time"])
        assert before < start < datetime.now(UTC) - timedelta(hours=23)


async def test_a_logbook_with_no_filter_asks_ha_only_for_the_scope(
    env: Env,
) -> None:
    """TASK-188: HA filters the logbook by the scope, so that the answer does
    not hold the events of the whole home. A scope of all entities sends no
    filter."""
    env.h.ha.handlers["logbook/get_events"] = lambda _ha, _msg: []
    status, _, _ = await env.call("GET", "/ha/api/logbook/2026-12-09T00:00:00Z")
    assert status == 200
    pages = env.h.ha.commands_of("logbook/get_events")
    assert pages
    assert all(page["entity_ids"] == KITCHEN_IDS for page in pages)
    # An entity that the scope lists by ID stays in the filter when HA no
    # longer has it: its old rows count (review m1).
    await env.rescope(
        {"level": "read", "scope": {"entities": ["light.kitchen", "light.gone"]}}
    )
    env.h.ha.commands.clear()
    status, _, _ = await env.call("GET", "/ha/api/logbook/2026-12-09T00:00:00Z")
    assert status == 200
    pages = env.h.ha.commands_of("logbook/get_events")
    assert pages
    assert all(page["entity_ids"] == ["light.gone", "light.kitchen"] for page in pages)
    await env.rescope({"level": "read", "scope": {"all": True}})
    env.h.ha.commands.clear()
    status, _, _ = await env.call("GET", "/ha/api/logbook/2026-12-09T00:00:00Z")
    assert status == 200
    pages = env.h.ha.commands_of("logbook/get_events")
    assert pages
    assert all("entity_ids" not in page for page in pages)
    await env.rescope({"read": {"all": True, "except": {"domains": ["light"]}}})
    env.h.ha.commands.clear()
    status, _, _ = await env.call("GET", "/ha/api/logbook/2026-12-09T00:00:00Z")
    assert status == 200
    pages = env.h.ha.commands_of("logbook/get_events")
    assert pages
    for page in pages:
        assert "switch.kettle" in page["entity_ids"]
        assert not any(e.startswith("light.") for e in page["entity_ids"])


async def test_a_history_above_the_inline_limit_is_refused(env: Env) -> None:
    """TASK-188: the answer goes back in one HTTP answer, so the app reads at
    most 4 MiB of HA frames for it."""
    big = [{"s": "x" * 1000, "lu": 1_796_774_401.0 + i} for i in range(5000)]
    env.h.ha.handlers["history/history_during_period"] = lambda _ha, _m: {
        "light.kitchen": big
    }
    status, body, _ = await env.call(
        "GET", "/ha/api/history/period/2026-12-09T00:00:00Z"
    )
    assert status == 413
    assert "shorter period" in json.dumps(body)


async def test_the_logbook_hides_a_cause_outside_the_scope(env: Env) -> None:
    """S3: a logbook row names its cause in the context_* keys. A cause
    outside the read scope, and each user ID, never reach the machine."""
    # 2026-12-09T01:00:00Z: the edge of the first page of the logbook.
    when = 1796778000.0
    cause = {
        "context_entity_id": "binary_sensor.front_door",
        "context_entity_id_name": "Front Door",
        "context_state": "on",
        "context_event_type": "state_changed",
        "context_user_id": "u1",
    }
    env.h.ha.handlers["logbook/get_events"] = lambda _ha, _msg: [
        {"entity_id": "light.kitchen", "state": "on", "when": when, **cause},
        {
            "entity_id": "switch.kettle",
            "state": "on",
            "when": when,
            "context_entity_id": "light.kitchen",
            "context_state": "on",
            "context_user_id": "u1",
        },
        {"entity_id": "light.lounge", "state": "on", "when": when},
    ]
    status, body, _ = await env.call("GET", "/ha/api/logbook/2026-12-09T00:00:00Z")
    assert status == 200
    assert [row["entity_id"] for row in body] == ["light.kitchen", "switch.kettle"]
    assert not [k for k in body[0] if k.startswith("context_")]
    assert body[1]["context_entity_id"] == "light.kitchen"
    assert "context_user_id" not in body[1]
    text = json.dumps(body)
    assert "front_door" not in text
    assert "Front Door" not in text


async def test_config_hides_the_home_location_and_urls(env: Env) -> None:
    env.h.ha.handlers["get_config"] = lambda _ha, _m: {
        "version": "2026.12.1",
        "time_zone": "Europe/London",
        "latitude": 51.5,
        "longitude": -0.1,
        "elevation": 10,
        "external_url": "https://home.example",
        "internal_url": "http://192.0.2.1:8123",
        "allowlist_external_dirs": ["/config"],
        "config_dir": "/config",
        "location_name": "Home",
        "unit_system": {"temperature": "°C"},
    }
    status, body, _ = await env.call("GET", "/ha/api/config")
    assert status == 200
    assert body == {
        "version": "2026.12.1",
        "time_zone": "Europe/London",
        "unit_system": {"temperature": "°C"},
    }


async def test_level_none_refuses_reads(env: Env) -> None:
    await env.rescope({"level": "none"})
    status, body, _ = await env.call("GET", "/ha/api/states")
    assert (status, body["code"]) == (403, "scope_denied")
    status, _, _ = await env.call("GET", "/ha/api/")
    assert status == 200


async def test_paths_outside_the_subset_are_not_supported(env: Env) -> None:
    for method, path in (
        ("POST", "/ha/api/states/light.kitchen"),
        ("POST", "/ha/api/events/my_event"),
        ("POST", "/ha/api/template"),
        ("GET", "/ha/api/error_log"),
        ("GET", "/ha/api/camera_proxy/camera.door"),
    ):
        status, body, _ = await env.call(method, path, {})
        assert (status, body["code"]) == (404, "not_supported"), path
    assert env.h.ha.ha_commands() == []


async def test_the_registry_lists_hold_the_scope_and_its_devices(env: Env) -> None:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json({"id": 1, "type": "config/entity_registry/list"})
        entities = (await ws.receive_json())["result"]
        assert sorted(e["entity_id"] for e in entities) == KITCHEN_IDS
        await ws.send_json({"id": 2, "type": "config/area_registry/list"})
        areas = (await ws.receive_json())["result"]
        assert [a["area_id"] for a in areas] == ["kitchen"]


async def test_an_area_names_no_entity_outside_the_scope(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-292.33."""
    fields = {
        "temperature_entity_id": "switch.kettle",
        "humidity_entity_id": "light.kitchen_spot",
        "later_entity_id": "light.kitchen_spot",
        "none_entity_id": None,
    }
    env.h.ha.registry["area"][0].update(fields)
    make = await env.gateway.registry_list(env.agent.id, "area")
    answer = await make()
    (area,) = answer.data
    assert area["name"] == "Kitchen"
    assert {k: area[k] for k in fields} == {
        **dict.fromkeys(fields),
        "temperature_entity_id": "switch.kettle",
    }
    assert answer.permitted(answer.scoped)
    # The scope changes after the read, and again after the answer was made.
    await env.rescope({"level": "control", "scope": {"entities": ["light.kitchen"]}})
    now = await make()
    assert [a["temperature_entity_id"] for a in now.data] == [None]
    assert not answer.permitted(now.scoped)
    # A session of the UI sees them, because the raw list did not change.
    assert env.h.ha.registry["area"][0]["humidity_entity_id"] == "light.kitchen_spot"


async def test_the_runaway_limit_refuses_with_429(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_api, "HA_CALLS", 2)
    for _ in range(2):
        status, _, _ = await env.call("GET", "/ha/api/states")
        assert status == 200
    status, body, headers = await env.call("GET", "/ha/api/states")
    assert (status, body["code"]) == (429, "rate_limited")
    assert headers["retry-after"] == "1"


# -------------------------------------------------------------- WebSocket


async def _auth(ws: aiohttp.ClientWebSocketResponse) -> None:
    first = await ws.receive_json()
    assert first["type"] == "auth_required"
    await ws.send_json({"type": "auth", "access_token": "anything"})
    assert (await ws.receive_json())["type"] == "auth_ok"


async def _result(ws: aiohttp.ClientWebSocketResponse, msg_id: int) -> dict[str, Any]:
    while True:
        message: dict[str, Any] = await ws.receive_json()
        if message.get("id") == msg_id and message["type"] == "result":
            return message


async def test_websocket_reads_and_service_calls_keep_the_scope(env: Env) -> None:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json({"id": 1, "type": "ping"})
        assert await ws.receive_json() == {"id": 1, "type": "pong"}
        await ws.send_json({"id": 2, "type": "get_states"})
        states = (await _result(ws, 2))["result"]
        assert sorted(s["entity_id"] for s in states) == KITCHEN_IDS
        await ws.send_json(
            {
                "id": 3,
                "type": "call_service",
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.lounge"},
            }
        )
        denied = await _result(ws, 3)
        assert denied["success"] is False
        assert denied["error"]["code"] == "unauthorized"
        assert _service_calls(env) == []
        await ws.send_json(
            {
                "id": 4,
                "type": "call_service",
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.kitchen"},
            }
        )
        done = await _result(ws, 4)
        assert done["success"] is True
        assert "id" in done["result"]["context"]
        assert len(_service_calls(env)) == 1
        for msg_id, kind in (
            (5, "fire_event"),
            (6, "render_template"),
            (7, "subscribe_trigger"),
        ):
            await ws.send_json({"id": msg_id, "type": kind, "event_type": "x"})
            reply = await _result(ws, msg_id)
            assert reply["error"]["code"] == "unknown_command"
    assert env.h.ha.commands_of("fire_event") == []
    assert env.h.ha.commands_of("render_template") == []


@pytest.mark.parametrize("kind", ["subscribe_events", "subscribe_entities"])
async def test_subscription_ids_stay_unique_until_release(env: Env, kind: str) -> None:
    def listeners() -> int:
        return sum(len(feed.listeners) for feed in env.h.client._subs.values())

    before = listeners()
    async with _stream(env, "subscribe_events") as ws:
        env.h.reset()
        await ws.send_json({"id": 1, "type": kind})
        assert not (await _result(ws, 1))["success"]
        assert not env.h.ha.commands_of("subscribe_events")
        await ws.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
        assert (await _result(ws, 2))["success"]
        await ws.send_json({"id": 1, "type": kind})
        assert (await _result(ws, 1))["success"]
    await wait_until(lambda: listeners() == before)


async def test_websockets_share_subscriptions_and_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_routes, "MAX_SUBSCRIPTIONS", 2)
    async with (
        _stream(env, "subscribe_entities") as first,
        _stream(env, "subscribe_events") as second,
    ):
        await _change(first)
        await env.h.ha.set_state("light.kitchen", "on")
        assert await _change(first) == await _change(second) == {"light.kitchen": "on"}
        await second.send_json({"id": 2, "type": "subscribe_events"})
        assert not (await _result(second, 2))["success"]
        # The state cache already has this subscription.
        assert not env.h.ha.commands_of("subscribe_events")
    async with _stream(env, "subscribe_events"):
        pass


async def test_each_event_is_filtered_also_after_a_scope_change(env: Env) -> None:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json(
            {"id": 1, "type": "subscribe_events", "event_type": "state_changed"}
        )
        assert (await _result(ws, 1))["success"] is True
        assert not env.h.ha.commands_of("subscribe_events")
        await env.h.ha.set_state("light.lounge", "on")
        await env.h.ha.set_state("light.kitchen", "on")
        event = await ws.receive_json()
        assert event["event"]["data"]["entity_id"] == "light.kitchen"
        # The operator moves the scope to the lounge.
        await env.rescope({"level": "control", "scope": {"areas": ["lounge"]}})
        await env.h.ha.set_state("light.kitchen", "off")
        await env.h.ha.set_state("light.lounge", "off")
        event = await ws.receive_json()
        assert event["event"]["data"]["entity_id"] == "light.lounge"
        # A foreign subscription cannot be removed.
        await ws.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 99})
        assert (await _result(ws, 2))["error"]["code"] == "not_found"
        await ws.send_json({"id": 3, "type": "unsubscribe_events", "subscription": 1})
        assert (await _result(ws, 3))["success"] is True


async def test_subscribe_entities_sends_the_scope_in_compressed_form(env: Env) -> None:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json({"id": 1, "type": "subscribe_entities"})
        assert (await _result(ws, 1))["success"] is True
        first = await ws.receive_json()
        assert sorted(first["event"]["a"]) == KITCHEN_IDS
        assert "s" in first["event"]["a"]["light.kitchen"]
        assert not env.h.ha.commands_of("subscribe_events")
        await env.h.ha.set_state("light.lounge", "on")
        await env.h.ha.set_state("switch.kettle", "on")
        change = await asyncio.wait_for(ws.receive_json(), WAIT_SECONDS)
        assert change["event"] == {
            "a": {"switch.kettle": change["event"]["a"]["switch.kettle"]}
        }
        assert change["event"]["a"]["switch.kettle"]["s"] == "on"


# ------------------------------- events that wait for the registries (TASK-277)


@asynccontextmanager
async def _stream(
    env: Env, kind: str
) -> AsyncIterator[aiohttp.ClientWebSocketResponse]:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        command: dict[str, Any] = {"id": 1, "type": kind}
        if kind == "subscribe_events":
            command["event_type"] = "state_changed"
        await ws.send_json(command)
        assert (await _result(ws, 1))["success"] is True
        assert not env.h.ha.commands_of("subscribe_events")
        yield ws


async def _change(ws: aiohttp.ClientWebSocketResponse) -> dict[str, str | None]:
    """The next event, as entity ID to state."""
    event = (await asyncio.wait_for(ws.receive_json(), WAIT_SECONDS))["event"]
    if "data" in event:
        return {event["data"]["entity_id"]: event["data"]["new_state"]["state"]}
    return {k: v["s"] for k, v in event.get("a", {}).items()} | dict.fromkeys(
        event.get("r", ())
    )


@pytest.mark.parametrize("kind", ["subscribe_events", "subscribe_entities"])
@pytest.mark.parametrize("cause", ["doubt", "stale"])
async def test_an_event_that_waited_comes_after_the_load(
    env: Env, kind: str, cause: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent gets the newest state of each entity whose events waited."""
    monkeypatch.setattr(registry_module, "RETRY_FIRST_SECONDS", 0.05)
    ha, registry = env.h.ha, env.h.registry
    async with _stream(env, kind) as ws:
        if kind == "subscribe_entities":
            assert sorted(await _change(ws)) == KITCHEN_IDS
        gate = Gate(ha)
        if cause == "stale":

            def fail(_ha: Any, _msg: Any) -> None:
                raise FakeCommandError("unknown_error", "no")

            ha.handlers[LISTS[1]] = fail
            await ha.registry_changed("entity", "light.hall")
            await wait_until(lambda: registry.stale)
        else:
            gate.__enter__()
            await ha.registry_changed("entity", "light.kitchen")
            await wait_until(lambda: registry.state == "changing")
        for state in ("on", "off", "on"):
            await ha.set_state("light.kitchen", state)
        await ha.set_state("light.lounge", "on")
        if cause == "doubt":
            # The events of other entities do not wait.
            await ha.set_state("switch.kettle", "on")
            assert await _change(ws) == {"switch.kettle": "on"}
            gate.__exit__()
        else:
            del ha.handlers[LISTS[1]]
        assert await _change(ws) == {"light.kitchen": "on"}
        await wait_until(lambda: registry.settled() is not None)
        # Nothing old follows, and nothing outside the scope came.
        await ha.set_state("light.kitchen", "off")
        assert await _change(ws) == {"light.kitchen": "off"}


async def test_the_first_list_adds_an_entity_in_doubt_later(env: Env) -> None:
    ha, registry = env.h.ha, env.h.registry
    with Gate(ha):
        ha.entry("entity", "switch.kettle")["area_id"] = "lounge"
        await ha.registry_changed("entity", "switch.kettle")
        await ha.registry_changed("entity", "light.kitchen")
        ha.entry("entity", "light.hall")["area_id"] = "kitchen"
        await ha.registry_changed("entity", "light.hall")
        await wait_until(lambda: len(registry.current().doubt) == 3)
        async with _stream(env, "subscribe_entities") as ws:
            assert await _change(ws) == {}
            ha.handlers.pop(LISTS[0])
            await ha.registry_changed("entity", "lock.front")
            added = await _change(ws) | await _change(ws)
            assert sorted(added) == ["light.hall", "light.kitchen"]
            # The kettle left the scope: its state never comes.
            await ha.set_state("switch.kettle", "on")
            await ha.set_state("light.kitchen", "on")
            assert await _change(ws) == {"light.kitchen": "on"}


async def test_too_many_events_that_wait_end_the_subscriptions(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_routes, "MAX_HELD", 1)
    ha, registry = env.h.ha, env.h.registry
    async with _stream(env, "subscribe_events") as ws:
        with Gate(ha):
            for entity_id in KITCHEN_IDS:
                await ha.registry_changed("entity", entity_id)
            await wait_until(lambda: len(registry.current().doubt) == 2)
            for entity_id in KITCHEN_IDS:
                await ha.set_state(entity_id, "on")
            ended = await asyncio.wait_for(_result(ws, 1), WAIT_SECONDS)
            assert ended["success"] is False
            assert "wait for the HA registries" in ended["error"]["message"]


async def test_a_filter_keeps_other_events_out_of_the_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_routes, "MAX_HELD", 1)
    ha, registry = env.h.ha, env.h.registry
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        command = {"id": 1, "type": "subscribe_entities"}
        await ws.send_json({**command, "entity_ids": ["light.kitchen"]})
        assert (await _result(ws, 1))["success"] is True
        assert list(await _change(ws)) == ["light.kitchen"]
        others = ("switch.kettle", "light.hall", "light.lounge")
        with Gate(ha):
            for entity_id in (*others, "light.kitchen"):
                await ha.registry_changed("entity", entity_id)
            await wait_until(lambda: len(registry.current().doubt) == 4)
            for entity_id in (*others, "light.kitchen"):
                await ha.set_state(entity_id, "on")
        assert await _change(ws) == {"light.kitchen": "on"}


async def test_a_waiting_event_is_checked_just_before_it_goes_out(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scope permits both events. While the first one is on a slow
    socket, the kettle leaves the scope: its event must not follow."""
    ha, registry = env.h.ha, env.h.registry
    sending, release = asyncio.Event(), asyncio.Event()
    send = ha_routes._Session._send_unlocked

    async def slow(session: Any, message: Any) -> None:
        await send(session, message)
        if message.get("type") == "event":
            sending.set()
            await release.wait()

    async with _stream(env, "subscribe_events") as ws:
        with Gate(ha):
            for entity_id in KITCHEN_IDS:
                await ha.registry_changed("entity", entity_id)
            await wait_until(lambda: len(registry.current().doubt) == 2)
            for entity_id in ("light.kitchen", "switch.kettle"):
                await ha.set_state(entity_id, "on")
            monkeypatch.setattr(ha_routes._Session, "_send_unlocked", slow)
        async with asyncio.timeout(WAIT_SECONDS):
            await sending.wait()
        await wait_until(lambda: registry.settled() is not None)
        ha.entry("entity", "switch.kettle")["area_id"] = "lounge"
        await ha.registry_changed("entity", "switch.kettle")
        loads = registry.reload_count
        await wait_until(lambda: registry.reload_count > loads)
        await wait_until(lambda: registry.settled() is not None)
        release.set()
        assert await _change(ws) == {"light.kitchen": "on"}
        await ha.set_state("light.kitchen", "off")
        assert await _change(ws) == {"light.kitchen": "off"}


@pytest.mark.parametrize("offline", ["changed", "removed", "left the scope"])
async def test_a_lost_link_gives_the_present_states_not_the_waiting_ones(
    env: Env, offline: str
) -> None:
    ha, registry = env.h.ha, env.h.registry
    async with _stream(env, "subscribe_entities") as ws:
        assert sorted(await _change(ws)) == KITCHEN_IDS
        with Gate(ha):
            await ha.registry_changed("entity", "light.kitchen")
            await wait_until(lambda: registry.state == "changing")
            await ha.set_state("light.kitchen", "on")
            await ha.set_state("switch.kettle", "on")
            # The sender passed the light: its event waits.
            assert await _change(ws) == {"switch.kettle": "on"}
            await ha.restart()
        await wait_until(lambda: not env.h.client.connected)
        if offline == "changed":
            await ha.set_state("light.kitchen", "off")
        elif offline == "removed":
            await ha.remove_state("light.kitchen")
        else:
            ha.entry("device", DEV_KITCHEN)["area_id"] = "lounge"
        ha.up()
        expected = "off" if offline == "changed" else None
        assert await _change(ws) == {"light.kitchen": expected, "switch.kettle": "on"}
        # The stream works, and nothing old follows.
        await ha.set_state("switch.kettle", "off")
        assert await _change(ws) == {"switch.kettle": "off"}


async def test_a_lost_link_ends_a_raw_subscription_with_waiting_events(
    env: Env,
) -> None:
    ha, registry = env.h.ha, env.h.registry
    async with _stream(env, "subscribe_events") as ws:
        with Gate(ha):
            await ha.registry_changed("entity", "light.kitchen")
            await wait_until(lambda: registry.state == "changing")
            await ha.set_state("light.kitchen", "on")
            await ha.set_state("switch.kettle", "on")
            assert await _change(ws) == {"switch.kettle": "on"}
            await ha.restart()
        ended = await asyncio.wait_for(ws.receive_json(), WAIT_SECONDS)
        assert (ended["id"], ended["success"]) == (1, False)
        assert ended["error"]["code"] == "home_assistant_error"
        assert "subscribe again" in ended["error"]["message"]
        ha.up()
        await wait_until(lambda: registry.settled() is not None)
        await ha.set_state("light.kitchen", "off")
        await ws.send_json({"id": 2, "type": "ping"})
        assert await ws.receive_json() == {"id": 2, "type": "pong"}


async def test_a_lost_link_keeps_a_raw_subscription_with_nothing_waiting(
    env: Env,
) -> None:
    async with _stream(env, "subscribe_events") as ws:
        link = env.h.client.link
        await env.h.ha.restart()
        env.h.ha.up()
        # The link can be back at once, so the test looks at its number.
        await wait_until(lambda: env.h.client.link > link)
        await wait_until(lambda: env.h.registry.settled() is not None)
        await env.h.ha.set_state("light.kitchen", "on")
        assert await _change(ws) == {"light.kitchen": "on"}


async def test_an_entity_that_leaves_the_scope_gets_one_removal(env: Env) -> None:
    ha, registry = env.h.ha, env.h.registry
    async with _stream(env, "subscribe_entities") as ws:
        assert sorted(await _change(ws)) == KITCHEN_IDS
        with Gate(ha):
            ha.entry("entity", "switch.kettle")["area_id"] = "lounge"
            await ha.registry_changed("entity", "switch.kettle")
            await wait_until(lambda: registry.state == "changing")
            await ha.set_state("switch.kettle", "on")
        assert await _change(ws) == {"switch.kettle": None}
        await ha.set_state("switch.kettle", "off")
        await ha.set_state("light.kitchen", "on")
        assert await _change(ws) == {"light.kitchen": "on"}


@pytest.mark.parametrize("bad", [[], {}, ["light.kitchen"], None, 7])
async def test_an_event_with_a_bad_field_does_not_stop_the_stream(
    env: Env, bad: Any
) -> None:
    stream = ha_routes._Stream(1, True, frozenset({"light.kitchen"}))
    assert not stream.wants({"data": {"entity_id": bad}})
    scope = (await env.gateway.scoped(env.agent.id)).scope
    assert event_fate(scope, {"event_type": bad, "data": {}}) == "drop"


class _Sink:
    """A socket that keeps the messages."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send_str(self, text: str) -> None:
        self.messages.append(json.loads(text))

    async def close(self) -> None:
        """Nothing to close."""


async def _session(env: Env, sink: _Sink, agent_id: str = "") -> ha_routes._Session:
    session = ha_routes._Session(
        env.gateway,
        env.h.client,
        agent_id or env.agent.id,
        sink,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        env.gate,
    )
    await session._subscribe(1, None, entities=True)
    return session


async def test_the_lists_after_a_reconnect_let_the_event_loop_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many machines need all their states at the same time. In one turn of
    the event loop, the app builds one part of one list."""
    monkeypatch.setattr(ha_routes, "LIST_PART", 2)
    sinks = [_Sink() for _ in range(8)]
    sessions = [await _session(env, sink) for sink in sinks]
    built = most = 0
    compress = ha_api.compressed_state

    def count(state: Any) -> Any:
        nonlocal built
        built += 1
        return compress(state)

    async def watch() -> None:
        nonlocal most
        while True:
            before = built
            await asyncio.sleep(0)
            most = max(most, built - before)

    monkeypatch.setattr(ha_routes, "compressed_state", count)
    watcher = asyncio.create_task(watch())
    streams = [next(iter(s._streams.values())) for s in sessions]
    await asyncio.gather(
        *(s._send_states(st) for s, st in zip(sessions, streams, strict=True))
    )
    watcher.cancel()
    assert built == len(KITCHEN_IDS) * len(sessions)
    assert most <= 2
    for sink in sinks:
        assert sorted(sink.messages[-1]["event"]["a"]) == KITCHEN_IDS
    for session in sessions:
        await session.close()


@pytest.mark.parametrize("change", ["scope", "stream", "link"])
async def test_a_list_of_states_is_checked_again_after_each_part(
    env: Env, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setattr(ha_routes, "LIST_PART", 1)
    sink = _Sink()
    session = await _session(env, sink)
    stream = session._streams[1]
    sent = len(sink.messages)
    compress = ha_api.compressed_state
    reached = asyncio.get_running_loop().create_future()

    def note(state: Any) -> Any:
        if not reached.done():
            reached.set_result(None)
        return compress(state)

    monkeypatch.setattr(ha_routes, "compressed_state", note)
    work = asyncio.create_task(session._send_states(stream))
    await reached
    if change == "scope":
        env.h.grounds.definitions._newest[env.agent.id] = 2
        read = env.h.agents.reader.get

        async def narrow(_self: Any, agent_id: str) -> Any:
            found = await read(agent_id)
            assert found is not None
            data = json.loads(found.definition.model_dump_json())
            data["tools"]["ha"] = {"level": "read", "scope": {"areas": ["lounge"]}}
            new = AgentDefinition.from_json(json.dumps(data))
            return replace(found, version=2, definition=new)

        monkeypatch.setattr(type(env.h.agents.reader), "get", narrow)
    elif change == "stream":
        del session._streams[1]
    else:
        env.h.client.link += 1
    await work
    new = sink.messages[sent:]
    if change == "scope":
        [message] = new
        assert "light.kitchen" not in message["event"]["a"]
        assert "light.lounge" in message["event"]["a"]
        assert message["event"]["r"] == KITCHEN_IDS
    elif change == "stream":
        assert new == []
        assert stream not in session._behind
    else:
        # A new list, all with the new link.
        [message] = new
        assert sorted(message["event"]["a"]) == KITCHEN_IDS
    await session.close()


async def test_an_ended_stream_gets_no_list(env: Env) -> None:
    sink = _Sink()
    session = await _session(env, sink)
    stream = session._streams[1]
    sent = len(sink.messages)
    env.gateway.invalidate(env.agent.id)
    with Pause(env.gateway, "_load") as pause:
        work = asyncio.create_task(session._send_states(stream))
        async with asyncio.timeout(WAIT_SECONDS):
            await pause.waiting.wait()
        await session._unsubscribe(2, 1)
        pause.open.set()
        await work
    assert [m["type"] for m in sink.messages[sent:]] == ["result"]
    assert not session._held
    assert not session._behind
    await session.close()


async def test_an_event_waits_when_the_definition_changes_again_and_again(
    env: Env,
) -> None:
    sink = _Sink()
    session = await _session(env, sink)
    reads = 0

    async def known(_agent_id: str) -> bool:
        nonlocal reads
        reads += 1
        return True

    gateway: Any = env.gateway
    gateway.fate, gateway.known = lambda *_a: None, known
    event = {"event_type": "state_changed", "data": {"entity_id": "light.kitchen"}}
    item = ha_routes._Item(session._streams[1], event, env.h.client.link)
    assert await session._deliver(item) == "hold"
    assert reads == ha_api.MAX_READS
    await session.close()


async def test_an_ha_failure_in_subscribe_keeps_the_connection(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S6: an HA error while HA reconnects is an error result, not the end
    of the WebSocket."""

    async def broken(*_a: Any, **_k: Any) -> Any:
        msg = "HA reconnects"
        raise HAError(msg)

    monkeypatch.setattr(env.h.client, "subscribe_events", broken)
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json(
            {"id": 1, "type": "subscribe_events", "event_type": "state_changed"}
        )
        result = await _result(ws, 1)
        assert result["success"] is False
        assert result["error"]["code"] == "home_assistant_error"
        await ws.send_json({"id": 2, "type": "ping"})
        assert await ws.receive_json() == {"id": 2, "type": "pong"}


async def test_a_subscription_that_ha_refuses_later_ends_with_an_error(
    env: Env,
) -> None:
    """B1: the agent had ``success: true`` and got no events."""

    def refuse(_ha: Any, msg: dict[str, Any]) -> None:
        if msg.get("event_type") == "timer.finished":
            raise FakeCommandError("unauthorized", "Unauthorized")

    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        for msg_id, event_type in ((1, "timer.finished"), (2, "state_changed")):
            command = {"id": msg_id, "type": "subscribe_events"}
            await ws.send_json({**command, "event_type": event_type})
            assert (await _result(ws, msg_id))["success"] is True
        env.h.ha.handlers["subscribe_events"] = refuse
        count = env.h.client.connect_count
        await env.h.ha.restart()
        env.h.ha.up()
        ended = await asyncio.wait_for(_result(ws, 1), WAIT_SECONDS)
        assert ended["success"] is False
        assert ended["error"]["code"] == "home_assistant_error"
        assert "HA refused the subscription: unauthorized" in ended["error"]["message"]
        # The other subscription works, and HA is back for all agents.
        await wait_until(lambda: env.h.client.connect_count == count + 1)
        await wait_until(lambda: not env.h.registry.stale)
    del env.h.ha.handlers["subscribe_events"]


async def test_a_subscription_that_ha_never_accepts_does_not_reach_ha(
    env: Env,
) -> None:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        for msg_id, bad in enumerate(("state_reported", 7, 0, False, {}, ["a"]), 1):
            command = {"id": msg_id, "type": "subscribe_events", "event_type": bad}
            await ws.send_json(command)
            result = await _result(ws, msg_id)
            assert result["success"] is False
            assert result["error"]["code"] == "invalid_format"
    assert env.h.ha.commands_of("subscribe_events") == []


async def test_a_slow_reader_loses_its_subscriptions_once(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """S5: past MAX_QUEUED waiting events, the channel ends each
    subscription with a result message success false and logs once."""
    monkeypatch.setattr(ha_routes, "MAX_QUEUED", 2)
    release = asyncio.Event()
    write = ha_routes._Session._write

    async def slow(session: Any, item: Any, *, removed: bool) -> None:
        if item.stream.msg_id == 1:
            await release.wait()
        await write(session, item, removed=removed)

    monkeypatch.setattr(ha_routes._Session, "_write", slow)
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
        session.ws_connect(f"{URL}/ha/api/websocket") as fast,
    ):
        await _auth(ws)
        await _auth(fast)
        await fast.send_json(
            {"id": 3, "type": "subscribe_events", "event_type": "state_changed"}
        )
        assert (await _result(fast, 3))["success"]
        await ws.send_json(
            {"id": 1, "type": "subscribe_events", "event_type": "state_changed"}
        )
        assert (await _result(ws, 1))["success"] is True
        assert not env.h.ha.commands_of("subscribe_events")
        for state in ("on", "off", "on", "off", "on", "off"):
            await env.h.ha.set_state("light.kitchen", state)
            assert await _change(fast) == {"light.kitchen": state}
        await wait_until(lambda: "too slow" in caplog.text)
        release.set()
        ended = await asyncio.wait_for(_result(ws, 1), WAIT_SECONDS)
        assert ended["success"] is False
        assert ended["error"]["code"] == "home_assistant_error"
        assert not env.h.ha.commands_of("unsubscribe_events")
        # The subscription is gone: a new event does not reach the machine.
        await env.h.ha.set_state("light.kitchen", "on")
        await ws.send_json({"id": 2, "type": "ping"})
        assert await asyncio.wait_for(ws.receive_json(), WAIT_SECONDS) == {
            "id": 2,
            "type": "pong",
        }
    warnings = [r for r in caplog.records if "too slow" in r.getMessage()]
    assert len(warnings) == 1


# ---------------------------------------------------------- event filter


async def test_the_event_filter_rules(env: Env) -> None:
    agent = await env.h.agents.get(env.agent.id)
    scope = agent_scope(agent.definition, env.h.registry.current())

    def passes(event: dict[str, Any]) -> bool:
        fate = event_fate(scope, event)
        assert fate != "hold"  # nothing is in doubt
        return fate == "pass"

    inside = {"entity_id": "light.kitchen"}
    outside = {"entity_id": "light.lounge"}
    assert passes({"event_type": "state_changed", "data": inside})
    assert not passes({"event_type": "state_changed", "data": outside})
    # Each named entity must be in the scope.
    mixed = {"entity_id": ["light.kitchen", "light.lounge"]}
    assert not passes({"event_type": "call_service", "data": mixed})
    hidden = {"entity_id": "light.kitchen", "new_state": {"entity_id": "light.lounge"}}
    assert not passes({"event_type": "x", "data": hidden})
    # An event that names no entity passes only for three types.
    assert passes({"event_type": "homeassistant_started", "data": {}})
    assert not passes({"event_type": "call_service", "data": {}})


def _reference_seconds() -> float:
    """The CPU time of a fixed work of the same kind as a scope check: about
    5 ms."""
    start = time.thread_time()
    for _ in range(6_000):
        ENTITY_ID.fullmatch("light.kitchen".strip().lower())
    return time.thread_time() - start


@pytest.mark.parametrize(
    ("shape", "size", "status"),
    [
        ("text", 4096, 200),
        ("text", 262144, 200),
        ("text", 262145, 413),
        ("pieces", 32768, 200),
        ("pieces", 32769, 413),
        ("pieces", 4 * 1024 * 1024 - 100, 413),
        ("values", 6144, 200),
        ("values", 6145, 413),
    ],
)
async def test_service_data_work_on_the_channel(
    env: Env, shape: str, size: int, status: int
) -> None:
    target = "light.kitchen"
    effect: str | list[int]
    if shape == "values":
        # Two objects, two keys, the entity ID and the list itself.
        effect = [1] * (size - 6)
    elif shape == "pieces":
        # Each of the two keys and the entity ID counts as one piece.
        effect = "," * (size - 4)
    else:
        effect = "x" * (size - len("entity_id" + target + "effect"))
    raw = json.dumps({"entity_id": target, "effect": effect}).encode()
    connector = aiohttp.UnixConnector(path=str(env.sock))
    pauses, references = [], []
    async with aiohttp.ClientSession(connector=connector) as session:
        for _ in range(3):
            env.h.reset()
            references.append(_reference_seconds())
            post = asyncio.create_task(
                session.post(URL + "/ha/api/services/light/turn_on", data=raw)
            )
            # Measure the longest interval between turns on the loop thread.
            longest = 0.0
            while not post.done():
                start = time.thread_time()
                await asyncio.sleep(0)
                longest = max(longest, time.thread_time() - start)
            pauses.append(longest)
            async with await post as response:
                assert response.status == status
                if status == 413:
                    assert (await response.json())["code"] == "too_large"
                    assert _service_calls(env) == []
                else:
                    [command] = _service_calls(env)
                    assert command["service_data"]["effect"] == effect
    logging.getLogger(__name__).info(
        "Longest pauses in seconds for %s %d: %s, references: %s",
        shape,
        size,
        pauses,
        references,
    )
    # The same run gives the speed of the machine, so a slow one has more time.
    # The largest accepted call takes about 4 references, and a call with no
    # bound more than 200.
    assert min(pauses) < 20 * max(references)


@pytest.mark.parametrize("limit", [4096, 4 * 1024 * 1024])
async def test_a_service_call_too_large_for_ha_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    """A text just below 4 MiB on the channel passes the limit of HA with the
    fields that the app adds. Such a call closed the HA connection of all agents
    (TASK-210.31)."""
    monkeypatch.setattr("hagent_app.ha.client.MAX_MESSAGE_BYTES", limit)
    await env.rescope({"level": "control", "scope": {"entities": ["light.kitchen"]}})
    path = "/ha/api/services/light/turn_on"
    body = {"entity_id": "light.kitchen", "effect": "\x7f" * (limit - 100)}
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        raw = json.dumps(body, ensure_ascii=False).encode()
        async with session.post(URL + path, data=raw) as response:
            assert response.status == 413
            assert (await response.json())["code"] == "too_large"
            assert response.headers["x-should-retry"] == "false"
        async with session.ws_connect(f"{URL}/ha/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": "x"})
            await ws.receive_json()
            # The app writes a space after each comma and colon.
            head = '{"id":1,"type":"subscribe_events","event_type":"'
            await ws.send_str(head + "\x7f" * (limit - len(head) - 3) + '"}')
            answer = await ws.receive_json()
            assert answer["success"] is False
            assert answer["error"]["code"] == "invalid_format"
    assert _service_calls(env) == []
    rows = [r for r in await env.audit() if r["tool"] == "ha.call_service"]
    assert [r["status"] for r in rows] == ["error" if limit == 4096 else "denied"]
    status, _, _ = await env.call("POST", path, {"entity_id": "light.kitchen"})
    assert status == 200
    assert env.h.client.connected
    assert env.h.client.connect_count == 1


# ------------------------------------------------------ statistics (241.3)

STATS = "recorder/statistics_during_period"


async def _ws_commands(
    env: Env, messages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Send each message on one WebSocket. Return the result of each."""
    connector = aiohttp.UnixConnector(path=str(env.sock))
    replies = []
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        for msg_id, message in enumerate(messages, start=1):
            await ws.send_json({"id": msg_id, **message})
            replies.append(await _result(ws, msg_id))
    return replies


async def test_statistics_have_the_form_of_the_code_harness(env: Env) -> None:
    # The fake answers for each entity of the home; the channel keeps the
    # IDs of the request, as ha.get_statistics of the code harness does.
    [reply] = await _ws_commands(
        env,
        [
            {
                "type": STATS,
                "statistic_ids": ["switch.kettle", "light.kitchen", "light.kitchen"],
                "start_time": "2026-12-09T00:00:00+00:00",
                "end_time": "2026-12-10T00:00:00+00:00",
                "period": "day",
            }
        ],
    )
    assert reply["success"] is True
    assert reply["result"] == {
        "light.kitchen": [{"mean": 1.0}],
        "switch.kettle": [{"mean": 1.0}],
    }
    [command] = env.h.ha.commands_of(STATS)
    assert command["statistic_ids"] == KITCHEN_IDS
    assert command["period"] == "day"
    assert command["start_time"] == "2026-12-09T00:00:00+00:00"
    assert command["end_time"] == "2026-12-10T00:00:00+00:00"
    assert "types" not in command
    rows = [r for r in await env.audit() if r["tool"] == "ha.get_statistics"]
    assert [r["status"] for r in rows] == ["ok"]
    assert all(r["machine"] for r in rows)


async def test_a_statistic_outside_the_read_scope_never_reaches_ha(env: Env) -> None:
    replies = await _ws_commands(
        env,
        [
            # One ID outside the scope refuses the whole call.
            {
                "type": STATS,
                "statistic_ids": ["light.kitchen", "light.lounge"],
                "start_time": "2026-12-09T00:00:00Z",
            },
            # An unknown entity is outside the scope too.
            {
                "type": STATS,
                "statistic_ids": ["sensor.nothing_here"],
                "start_time": "2026-12-09T00:00:00Z",
            },
        ],
    )
    for reply in replies:
        assert reply["success"] is False
        assert reply["error"]["code"] == "unauthorized"
        assert "light.kitchen" not in reply["error"]["message"]
    assert env.h.ha.commands_of(STATS) == []
    rows = [r for r in await env.audit() if r["tool"] == "ha.get_statistics"]
    assert [r["status"] for r in rows] == ["denied", "denied"]


async def test_statistics_refuse_bad_arguments_before_ha(env: Env) -> None:
    base = {"type": STATS, "start_time": "2026-12-09T00:00:00Z"}
    replies = await _ws_commands(
        env,
        [
            # An external statistic has a colon: the code harness refuses it.
            {**base, "statistic_ids": ["sensor:energy"]},
            {**base, "statistic_ids": []},
            {**base, "statistic_ids": [f"light.l{i}" for i in range(51)]},
            {**base, "statistic_ids": ["light.kitchen"], "period": "year"},
            {**base, "statistic_ids": ["light.kitchen"], "start_time": "soon"},
            # HA takes units and types; the channel keeps the code-harness form.
            {
                **base,
                "statistic_ids": ["light.kitchen"],
                "units": {"energy": "Wh"},
            },
            {**base, "statistic_ids": ["light.kitchen"], "types": ["mean"]},
        ],
    )
    for reply in replies:
        assert reply["success"] is False
        assert reply["error"]["code"] == "invalid_format", reply
    assert env.h.ha.commands_of(STATS) == []


async def test_statistics_at_level_none_are_refused(env: Env) -> None:
    await env.rescope({"level": "none"})
    [reply] = await _ws_commands(
        env,
        [
            {
                "type": STATS,
                "statistic_ids": ["light.kitchen"],
                "start_time": "2026-12-09T00:00:00Z",
            }
        ],
    )
    assert reply["error"]["code"] == "unauthorized"
    assert env.h.ha.commands_of(STATS) == []
    rows = [r for r in await env.audit() if r["tool"] == "ha.get_statistics"]
    assert [r["status"] for r in rows] == ["denied"]


def _slow_statistics(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Event, list[dict[str, Any]]]:
    """A paged statistics read that waits for the returned event."""
    go = asyncio.Event()
    started: list[dict[str, Any]] = []

    async def slow(_ha: Any, command: dict[str, Any], **_kw: Any) -> Any:
        started.append(command)
        await go.wait()
        return {e: [{"mean": 2.0}] for e in command["statistic_ids"]}

    monkeypatch.setattr(paging, "statistics", slow)
    return go, started


async def test_a_service_call_is_answered_during_a_slow_statistics_read(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review finding 1 of TASK-241.3: a long read must not hold the other
    # commands of the connection.
    go, started = _slow_statistics(monkeypatch)
    stats = {
        "type": STATS,
        "statistic_ids": ["light.kitchen"],
        "start_time": "2026-12-09T00:00:00Z",
    }
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json({"id": 1, **stats})
        await wait_until(lambda: len(started) == 1)
        await ws.send_json(
            {
                "id": 2,
                "type": "call_service",
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.kitchen"},
            }
        )
        first = await asyncio.wait_for(ws.receive_json(), WAIT_SECONDS)
        assert first["id"] == 2
        assert first["success"] is True
        assert len(_service_calls(env)) == 1
        # The cap of reads that run at the same time on one connection.
        await ws.send_json({"id": 3, **stats})
        await wait_until(lambda: len(started) == 2)
        await ws.send_json({"id": 4, **stats})
        refused = await _result(ws, 4)
        assert refused["success"] is False
        assert refused["error"]["code"] == "home_assistant_error"
        assert "at the same time" in refused["error"]["message"]
        go.set()
        # The two reads end at the same time: their answers have no order.
        done = [
            await asyncio.wait_for(ws.receive_json(), WAIT_SECONDS) for _ in range(2)
        ]
        assert {d["id"] for d in done} == {1, 3}
        for one in done:
            assert one["result"] == {"light.kitchen": [{"mean": 2.0}]}
    assert len(started) == 2


async def test_a_statistics_read_has_a_time_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slow_statistics(monkeypatch)
    monkeypatch.setattr(ha_api, "STATISTICS_LIMIT", 0.05)
    [reply] = await _ws_commands(
        env,
        [
            {
                "type": STATS,
                "statistic_ids": ["light.kitchen"],
                "start_time": "2026-12-09T00:00:00Z",
            }
        ],
    )
    assert reply["success"] is False
    assert reply["error"]["code"] == "home_assistant_error"
    assert "took more than" in reply["error"]["message"]


async def test_a_message_type_that_is_not_a_text_is_refused(env: Env) -> None:
    # Review finding 4 of TASK-241.3: HA answers invalid_format, and the
    # connection stays open.
    *replies, states = await _ws_commands(
        env, [{"type": ["x"]}, {"type": {"a": 1}}, {"type": "get_states"}]
    )
    for reply in replies:
        assert reply["success"] is False
        assert reply["error"]["code"] == "invalid_format"
    assert states["success"] is True


RESPONSE_ONLY = {"response": {"optional": False}}


@pytest.mark.parametrize(
    ("ha", "name", "info", "shown"),
    [
        # TASK-248.1 review, F4: no control target. The default services
        # (any false, empty allow) do not hide a READ_ALLOWLIST service.
        ({"read": {"all": True}}, "weather.get_forecasts", RESPONSE_ONLY, True),
        # A response-only service beyond READ_ALLOWLIST needs its name.
        ({"read": {"all": True}}, "weather.other", RESPONSE_ONLY, False),
        # A service that can change HA never takes the read path.
        ({"read": {"all": True}}, "light.turn_on", {}, False),
        # An indirect name never takes the read path.
        (
            {"read": {"all": True}, "services": {"allow": ["script.get_data"]}},
            "script.get_data",
            RESPONSE_ONLY,
            False,
        ),
        # With a control target, the services must permit it too.
        (
            {
                "read": {"all": True},
                "control": {"entities": ["light.hall"]},
                "services": {"allow": ["light.turn_on"]},
            },
            "weather.get_forecasts",
            RESPONSE_ONLY,
            False,
        ),
        (
            {
                "read": {"all": True},
                "control": {"entities": ["light.hall"]},
                "services": {"allow": ["light.turn_on"]},
            },
            "light.turn_on",
            {},
            True,
        ),
    ],
)
def test_the_service_list_follows_the_read_path(
    ha: dict[str, Any], name: str, info: dict[str, Any], shown: bool
) -> None:
    """``GET /ha/api/services`` lists a service exactly when the scope check
    can permit a call of it (``tools/scope.py``)."""
    loaded = AgentDefinition.from_json(json.dumps(definition(tools__ha=ha)))
    scope = agent_scope(loaded, None)
    domain, service = name.split(".", 1)
    domains = ha_api.control_domains(scope)
    assert HAGateway._may_call(scope, domains, domain, service, info) is shown


def test_the_statistics_limit_is_under_the_wait_of_the_clients() -> None:
    """The runtime copies of the live agents wait 75 s for a statistics read.
    The channel must give up first, so that they get its error."""
    assert ha_api.STATISTICS_LIMIT + 10 <= 75


# ------------------------------------------------ TASK-188: no long stop


async def test_the_loop_runs_while_a_machine_reads_all_states(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_api, "LIST_PART", 1)
    data, runs = ha_api.state_data, list[int]()
    parts = 0

    def part(state: Any) -> dict[str, Any]:
        nonlocal parts
        parts += 1
        asyncio.get_running_loop().call_soon(lambda: runs.append(parts))
        return data(state)

    monkeypatch.setattr(ha_api, "state_data", part)
    found = await taken(env.gateway.states(env.agent.id))
    assert sorted(s["entity_id"] for s in found) == KITCHEN_IDS
    # The loop ran after each part.
    assert runs == list(range(1, len(KITCHEN_IDS) + 1))


async def test_large_answers_become_text_off_the_loop(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.h.ha.handlers["logbook/get_events"] = lambda _ha, _msg: []
    dumps, threads = json_text.dumps_large, list[int]()

    def record(value: Any) -> str:
        threads.append(threading.get_ident())
        return dumps(value)

    monkeypatch.setattr(json_text, "dumps_large", record)
    for path in ("states", "services", "history/period", "logbook"):
        status, _, _ = await env.call("GET", f"/ha/api/{path}")
        assert status == 200, path
    assert len(threads) == 4
    assert threading.get_ident() not in threads


async def test_the_streams_of_two_machines_take_turns_in_a_burst() -> None:
    """A queue with events and a socket with room do not wait. A machine must
    not send its whole queue before another one can run."""
    sent: list[str] = []

    class Socket:
        def __init__(self, name: str) -> None:
            self.name = name

        async def send_str(self, _text: str) -> None:
            sent.append(self.name)

    gateway = SimpleNamespace(fate=lambda _agent, _event: "pass")
    link = SimpleNamespace(link=1)
    tasks = []
    for name in ("a", "b"):
        session = ha_routes._Session(
            cast("Any", gateway),
            cast("Any", link),
            name,
            cast("Any", Socket(name)),
            cast("Any", None),
            RunGate(),
        )
        stream = session._streams[1] = ha_routes._Stream(1, entities=False)
        for _ in range(20):
            session._queue.put_nowait(ha_routes._Item(stream, {}, 1))
        tasks.append(asyncio.create_task(session._send_events()))
    await wait_until(lambda: len(sent) == 40)
    for task in tasks:
        task.cancel()
    assert sent == ["a", "b"] * 20


# ----------------------------- TASK-188: the last check of a large answer

# This light has no device and no area. (The lounge has a light on the device of
# the kitchen, so its scope would show that device.)
HALL = {"level": "read", "scope": {"entities": ["light.hall"]}}
_LIGHT = '"light.kitchen"'
# Each path of a large answer, with a text that only ``KITCHEN`` permits.
LARGE_REST = {
    "states": _LIGHT,
    "services": '"turn_on"',
    "history/period?filter_entity_id=light.kitchen": _LIGHT,
    "history/period": _LIGHT,
    "logbook?entity=light.kitchen": _LIGHT,
    "logbook": _LIGHT,
}
LARGE_WS: dict[str, tuple[dict[str, Any], str]] = {
    "get_states": ({}, _LIGHT),
    "get_services": ({}, '"turn_on"'),
    STATS: (
        {"statistic_ids": ["light.kitchen"], "start_time": "2026-12-09T00:00:00Z"},
        _LIGHT,
    ),
    "config/entity_registry/list": ({}, _LIGHT),
    "config/device_registry/list": ({}, f'"{DEV_KITCHEN}"'),
    "config/area_registry/list": ({}, '"kitchen"'),
}


@pytest.fixture
def rows(env: Env) -> None:
    """HA has history and logbook rows of the entities that a read names."""

    def history(_ha: Any, message: dict[str, Any]) -> Any:
        row = {"s": "on", "a": {}, "lu": 1_797_000_000.0}
        return {e: [row] for e in message["entity_ids"]}

    def logbook(_ha: Any, message: dict[str, Any]) -> Any:
        when = datetime.now(UTC).timestamp() - 3600  # in the default period
        row = {"when": when, "state": "on"}
        return [{**row, "entity_id": e} for e in message["entity_ids"]]

    env.h.ha.handlers["history/history_during_period"] = history
    env.h.ha.handlers["logbook/get_events"] = logbook


class Texts:
    """The texts that the app makes for large answers. ``during`` runs in the
    loop while the thread makes the first one, or each one."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        during: Callable[[], Awaitable[object]] | None = None,
        *,
        each: bool = False,
    ) -> None:
        self.made: list[str] = []
        dumps, loop = json_text.dumps_large, asyncio.get_running_loop()

        def make(value: Any) -> str:
            text = dumps(value)
            if during is not None and (each or not self.made):

                async def run() -> None:
                    await during()

                asyncio.run_coroutine_threadsafe(run(), loop).result(WAIT_SECONDS)
            self.made.append(text)
            return text

        monkeypatch.setattr(json_text, "dumps_large", make)


@pytest.mark.usefixtures("rows")
@pytest.mark.parametrize("path", LARGE_REST)
async def test_a_rest_answer_does_not_leave_after_its_scope_ended(
    env: Env, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    texts = Texts(monkeypatch, lambda: env.rescope(HALL))
    status, body, _ = await env.call("GET", f"/ha/api/{path}")
    marker = LARGE_REST[path]
    assert marker in texts.made[0]  # else the test proves nothing
    assert marker not in json.dumps(body)
    if "light.kitchen" in path:  # The request names it.
        assert (status, body["code"], len(texts.made)) == (503, "ha_unavailable", 1)
    else:
        assert (status, len(texts.made)) == (200, 2)


@asynccontextmanager
async def _socket(
    env: Env, monkeypatch: pytest.MonkeyPatch, **options: Any
) -> AsyncIterator[tuple[aiohttp.ClientWebSocketResponse, ha_routes._Session]]:
    """A WebSocket of the machine, and its session in the app."""
    sessions: list[ha_routes._Session] = []
    run = ha_routes._Session.run

    async def record(session: ha_routes._Session) -> None:
        sessions.append(session)
        await run(session)

    monkeypatch.setattr(ha_routes._Session, "run", record)
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as client,
        client.ws_connect(f"{URL}/ha/api/websocket", **options) as ws,
    ):
        await _auth(ws)
        yield ws, sessions[0]


@pytest.mark.parametrize("wait", ["text", "lock"])
@pytest.mark.parametrize("kind", LARGE_WS)
async def test_a_websocket_answer_does_not_leave_after_its_scope_ended(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, wait: str
) -> None:
    """The scope ends while a thread makes the text, or while the answer waits
    for another message to go out."""
    fields, marker = LARGE_WS[kind]
    during = (lambda: env.rescope(HALL)) if wait == "text" else None
    texts = Texts(monkeypatch, during)
    async with _socket(env, monkeypatch) as (ws, session):
        if wait == "lock":
            await session._send_lock.acquire()
        await ws.send_json({"id": 1, "type": kind, **fields})
        if wait == "lock":
            await wait_until(lambda: bool(session._send_lock._waiters))
            await env.rescope(HALL)
            session._send_lock.release()
        reply = await asyncio.wait_for(_result(ws, 1), WAIT_SECONDS)
    assert marker in texts.made[0]  # else the test proves nothing
    assert marker not in json.dumps(reply.get("result"))
    # The statistics name the light, so the new scope refuses them.
    assert reply["success"] is (kind != STATS)


async def test_the_state_list_takes_the_scope_after_the_wait_for_its_turn(
    env: Env,
) -> None:
    """One machine at a time builds its list."""
    async with env.gateway.builds:
        work = asyncio.create_task(taken(env.gateway.states(env.agent.id)))
        await wait_until(lambda: bool(env.gateway.builds._waiters))
        await env.rescope(HALL)
    found = {s["entity_id"] for s in await work}
    assert found
    assert not found & set(KITCHEN_IDS)


async def test_a_large_answer_gives_up_after_the_second_loss(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    scopes = iter([HALL, KITCHEN])  # Each one loses what the other permits.
    texts = Texts(monkeypatch, lambda: env.rescope(next(scopes)), each=True)
    status, body, _ = await env.call("GET", "/ha/api/states")
    assert (status, body["code"]) == (503, "ha_unavailable")
    assert len(texts.made) == 2


async def _edited(env: Env, _patch: pytest.MonkeyPatch) -> None:
    await env.rescope(
        {**KITCHEN, "scope": {"areas": ["kitchen"], "entities": ["light.hall"]}}
    )


async def _expired(env: Env, patch: pytest.MonkeyPatch) -> None:
    later = env.gateway._clock() + 2 * ha_api.SCOPE_TTL
    patch.setattr(env.gateway, "_clock", lambda: later)
    env.h.registry._new_view()


async def _other_entity(env: Env, _patch: pytest.MonkeyPatch) -> None:
    """HA changes an entity outside the scope, and the app loads it."""
    loads = env.h.registry.reload_count
    env.h.ha.entry("entity", "light.hall")["name"] = "Other"
    await env.h.ha.registry_changed("entity", "light.hall")
    await wait_until(
        lambda: (
            env.h.registry.reload_count > loads and env.h.registry.settled() is not None
        )
    )


async def _other_doubt(env: Env, _patch: pytest.MonkeyPatch) -> None:
    """As above, but the app has not loaded it yet (``Gate``)."""
    await env.h.ha.registry_changed("entity", "light.hall")
    await wait_until(lambda: env.h.registry.state == "changing")


@pytest.mark.usefixtures("rows")
@pytest.mark.parametrize("change", [_edited, _expired, _other_entity, _other_doubt])
@pytest.mark.parametrize("path", [*LARGE_REST, *LARGE_WS])
async def test_a_change_that_keeps_the_access_costs_no_read(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    change: Callable[[Env, pytest.MonkeyPatch], Awaitable[None]],
) -> None:
    """A heating controller reads all the time. It must get its answer, and HA
    must get each read one time."""
    sent: list[int] = []
    gate = Gate(env.h.ha)

    async def during() -> None:
        if change is _other_doubt:
            gate.__enter__()
        await change(env, monkeypatch)
        sent.append(len(env.h.ha.commands))

    texts = Texts(monkeypatch, during, each=True)
    try:
        if path in LARGE_REST:
            marker = LARGE_REST[path]
            status, body, _ = await env.call("GET", f"/ha/api/{path}")
            assert status == 200, body
        else:
            fields, marker = LARGE_WS[path]
            [reply] = await _ws_commands(env, [{"type": path, **fields}])
            assert reply["success"], reply
            body = reply["result"]
    finally:
        gate.open.set()
        env.h.ha.handlers.pop(LISTS[0], None)
    assert marker in json.dumps(body)
    assert len(texts.made) == 1
    assert sent == [sent[0]]
    if change is not _other_doubt:  # There, the app now loads its lists.
        assert len(env.h.ha.commands) == sent[0]


async def test_an_entity_in_doubt_leaves_the_list_of_states(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other entities of the machine still arrive."""
    gate = Gate(env.h.ha)

    async def doubt() -> None:
        gate.__enter__()
        await env.h.ha.registry_changed("entity", "light.kitchen")
        await wait_until(lambda: env.h.registry.state == "changing")

    texts = Texts(monkeypatch, doubt)
    try:
        status, body, _ = await env.call("GET", "/ha/api/states")
    finally:
        gate.__exit__()
    assert _LIGHT in texts.made[0]
    assert (status, [s["entity_id"] for s in body]) == (200, ["switch.kettle"])


async def test_a_deleted_agent_gets_no_large_answer(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = Texts(monkeypatch, lambda: env.h.agents.delete(env.agent.id))
    status, body, _ = await env.call("GET", "/ha/api/states")
    assert _LIGHT in texts.made[0]
    assert (status, body["code"]) == (404, "not_found")


async def test_the_websocket_has_no_compression(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """aiohttp compresses a large message in a thread, after the last check."""
    async with _socket(env, monkeypatch, compress=15) as (ws, session):
        assert not ws.compress
        assert not session._ws.compress


# ------------------------------------------------- the close (TASK-292.31)


@pytest.mark.parametrize("reads", [True, False])
async def test_an_open_websocket_does_not_hold_the_close_of_the_channel(
    env: Env, monkeypatch: pytest.MonkeyPatch, reads: bool
) -> None:
    """The delete of an agent and the stop of the app close the channel. A
    machine that never answers the close frame does not hold them either."""
    server = env.server

    def listeners() -> int:
        return sum(len(feed.listeners) for feed in env.h.client._subs.values())

    before = listeners()
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        await ws.send_json({"id": 1, "type": "subscribe_events"})
        assert (await _result(ws, 1))["success"]
        reader = asyncio.create_task(ws.receive()) if reads else None
        with jump_clock(monkeypatch) as waited:
            await server.close(env.agent.id)
        assert waited() < 2
        if reader is not None:
            message = await asyncio.wait_for(reader, WAIT_SECONDS)
            assert message.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED}
    # The subscription in HA ended too.
    assert listeners() == before


async def test_control_limit_is_shared_across_the_channel(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 10.0
    data = env.agent.definition.to_data()
    data["guardrails"]["max_ha_changes"] = 1
    data["tools"]["ha"]["read"] = {"entities": ["weather.home"]}
    agent = await env.h.agents.update(
        env.agent.id, AgentDefinition.from_json(json.dumps(data))
    )
    env.gateway.invalidate(agent.id)
    monkeypatch.setattr("hagent_app.tools.executor.monotonic", lambda: now)
    path = "/ha/api/services/light/turn_on"
    target = {"entity_id": "light.kitchen"}
    call = {"domain": "light", "service": "turn_on", "target": target}
    # A refusal, a read service and a dry run each leave the slot open.
    assert (await env.call("POST", path, {"entity_id": "light.lounge"}))[0] == 403
    assert (await env.h.call(agent, "ha.call_service", call, dry_run=True)).ok
    read = {
        "domain": "weather",
        "service": "get_forecasts",
        "target": {"entity_id": "weather.home"},
        "return_response": True,
    }
    assert (await env.h.call(agent, "ha.call_service", read)).ok
    env.h.reset()
    assert (await env.call("POST", path, target))[0] == 200
    now += 59
    [reply] = await _ws_commands(env, [{"type": "call_service", **call}])
    assert reply["error"]["code"] == "home_assistant_error"
    assert "max_ha_changes" in reply["error"]["message"]
    status, body, _ = await env.call("POST", path, target)
    assert (status, body["code"]) == (429, "rate_limited")
    denied = await env.h.call(agent, "ha.call_service", call)
    assert denied.error_code == "rate_limited"
    assert len(_service_calls(env)) == 1
    assert (await env.audit())[-1]["decision"] == "denied"
    assert (await env.call("GET", "/ha/api/states"))[0] == 200
    assert (await env.h.call(agent, "ha.call_service", read)).ok
    other = await env.h.agent(
        name="Second", tools__ha=KITCHEN, guardrails__max_ha_changes=1
    )
    assert (await env.h.call(other, "ha.call_service", call)).ok
    now += 1
    assert (await env.call("POST", path, target))[0] == 200


async def test_concurrent_control_limit_and_default(env: Env) -> None:
    assert env.agent.definition.guardrails.max_ha_changes is None
    agent = await env.h.agent(
        name="Limited", tools__ha=KITCHEN, guardrails__max_ha_changes=2
    )
    call = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen"},
    }
    results = await asyncio.gather(
        *(env.h.call(agent, "ha.call_service", call) for _ in range(5))
    )
    assert sum(result.ok for result in results) == 2
    assert sum(result.error_code == "rate_limited" for result in results) == 3
    assert len(_service_calls(env)) == 2
