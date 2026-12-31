"""TASK-210.4: the HA paths of the machine channel (design-machine 5.2).

Each test runs the channel on a UNIX socket against the fake HA with the
sample home (``helpers.home``). The safety rule of AGENTS.md: an HA call
outside the scope never reaches HA, on each path.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app import json_text
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.machine import ha_api, ha_routes
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.directory import Directory
from hagent_app.machine.ha_api import HAGateway, HAServices
from hagent_app.maintenance import RunGate
from hagent_app.tools import registry as registry_module
from helpers.fake_ha import FakeCommandError
from helpers.fake_incus import short_dir
from helpers.gate import LISTS, Gate
from helpers.home import DEV_KITCHEN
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


# ---------------------------------------------------------- event filter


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
async def test_service_data_limits_on_the_channel(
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
    env.h.reset()
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.post(URL + "/ha/api/services/light/turn_on", data=raw) as response,
    ):
        assert response.status == status
        if status == 413:
            assert (await response.json())["code"] == "too_large"
            assert _service_calls(env) == []
        else:
            [command] = _service_calls(env)
            assert command["service_data"]["effect"] == effect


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


# ------------------------------------------------ TASK-188: no long stop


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


# ------------------------------------------------- the close (TASK-292.31)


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


async def test_level_none_refuses_reads(env: Env) -> None:
    await env.rescope({"level": "none"})
    history = (
        "/ha/api/history/period/2026-12-09T00:00:00Z?filter_entity_id=light.kitchen"
    )
    for path in ("/ha/api/states", history):
        status, body, _ = await env.call("GET", path)
        assert (status, body["code"]) == (403, "scope_denied"), path
