"""Agent calls over A2A from a machine (TASK-210.6, design-machine section
5.5).

A test HTTP server on the loopback stands in for the ``a2a`` port of a
receiver machine: the fake Incus forwards the host socket of the port to it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from hagent_app import json_text
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.machine import a2a, bodies, port_proxy
from hagent_app.machine.traffic import Tap
from hagent_app.peers.rules import sender_refusal
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from yarl import URL

CARD = {
    "name": "Receiver",
    "description": "x",
    "version": "1",
    "supportedInterfaces": [
        {
            "url": "http://127.0.0.1:9000",
            "protocolBinding": "HTTP+JSON",
            "protocolVersion": "1.0",
        },
        {"url": "grpc://127.0.0.1:9001", "protocolBinding": "GRPC"},
    ],
    "signatures": [{"protected": "x", "signature": "y"}],
    "capabilities": {"streaming": True},
    "skills": [],
}


@dataclass
class Port:
    """The a2a port of the receiver machine."""

    port: int
    requests: list[tuple[str, str, Any, dict[str, str]]] = field(default_factory=list)


@pytest.fixture
async def a2a_port() -> AsyncIterator[Port]:
    found = Port(0)

    async def handle(request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        body = json.loads(raw) if raw else None
        found.requests.append(
            (request.method, request.path_qs, body, dict(request.headers))
        )
        if request.path == "/.well-known/agent-card.json":
            return web.json_response(CARD)
        if request.path == "/message:send":
            task = {
                "id": "t1",
                "contextId": "c1",
                "status": {"state": "TASK_STATE_COMPLETED"},
            }
            response = web.json_response({"task": task})
            response.set_cookie("session", "secret")
            return response
        if request.path == "/message:stream":
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            for state in ("TASK_STATE_WORKING", "TASK_STATE_COMPLETED"):
                event = {"statusUpdate": {"taskId": "t1", "status": {"state": state}}}
                await stream.write(f"data: {json.dumps(event)}\n\n".encode())
            await stream.write_eof()
            return stream
        if request.path == "/tasks/t1":
            return web.json_response({"id": "t1"})
        return web.json_response({"error": "no"}, status=404)

    app = web.Application(client_max_size=16 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        found.port = int(runner.addresses[0][1])
        yield found
    finally:
        await runner.cleanup()


def _card_requests(port: Port) -> list[Any]:
    return [r for r in port.requests if r[1] != "/.well-known/agent-card.json"]


async def _peers(env: Env, agent: Agent, **peers: Any) -> Agent:
    data = (await env.h.agents.get(agent.id)).definition.to_data()
    data["peers"].update(peers)
    return await env.h.agents.update(
        agent.id, AgentDefinition.from_json(json.dumps(data))
    )


async def _pair(env: Env, *, port: int | None) -> tuple[Agent, Agent]:
    """A sender machine and a receiver machine that allow the link. The
    receiver declares an a2a port on ``port``."""
    env.machine.submit = env.router.submit
    receiver = await env.machine_agent(name="Receiver")
    sender = await env.machine_agent(name="Sender", peers={"send_to": [receiver.id]})
    receiver = await _peers(env, receiver, accept_from=[sender.id])
    if port is not None:
        status, found = await env.call(
            receiver.id, "PUT", "/ports/calls", {"port": port, "mode": "a2a"}
        )
        assert status == 201, found
    return sender, receiver


CUTS = {
    "send_to": ("peer_not_allowed", 403),
    "accept_from": ("peer_not_accepted", 403),
    "receiver_off": ("peer_off", 409),
}


async def _cut(env: Env, sender: Agent, receiver: Agent, cut: str) -> tuple[str, int]:
    """End the link. Return the code and the status of a call from now on."""
    if cut == "send_to":
        await _peers(env, sender, send_to=[])
    elif cut == "accept_from":
        await _peers(env, receiver, accept_from=[])
    else:
        await env.h.agents.set_enabled(receiver.id, False)
    return CUTS[cut]


def _send(
    text: str = "hello", metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"text": text}],
            "metadata": metadata or {},
        }
    }


async def _calls(env: Env) -> list[Any]:
    """The call records, once each has its status: the app writes the status
    after the answer."""
    rows: list[Any] = []
    for _ in range(200):
        rows = [
            dict(r)
            for r in await env.db("SELECT * FROM machine_port_calls ORDER BY id")
        ]
        if all(r["status"] for r in rows):
            break
        await asyncio.sleep(0.02)
    return rows


def _code(body: Any) -> str:
    (detail,) = body["error"]["details"]
    assert detail["@type"] == "type.googleapis.com/google.rpc.ErrorInfo"
    assert detail["domain"] == "a2a-protocol.org"
    return str(detail["metadata"]["hagent_code"])


# --------------------------------------------------------------- refusals


@pytest.mark.parametrize("cut", ["send_to", "accept_from", "receiver_off"])
async def test_a_refused_call_reaches_no_agent_and_costs_nothing(
    env: Env, a2a_port: Port, cut: str
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    code, status = await _cut(env, sender, receiver, cut)
    invocations = await env.db("SELECT COUNT(*) FROM invocations")
    items = "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ? AND kind != 'wake'"
    for method, path, body in (
        ("POST", "message:send", _send()),
        ("POST", "message:stream", _send()),
        ("GET", ".well-known/agent-card.json", None),
        ("GET", "tasks/t1", None),
        ("POST", "tasks/t1:cancel", {}),
        ("DELETE", "tasks/t1", None),
    ):
        got, found = await env.call(
            sender.id, method, f"/a2a/{receiver.id}/{path}", body
        )
        assert (got, _code(found)) == (status, code), (path, found)
        assert found["error"]["details"][0]["reason"] == "INVALID_REQUEST"
    # Nothing reached the port, the router or the inbox, and no record
    # counts for the hourly limit.
    assert a2a_port.requests == []
    assert await env.db("SELECT COUNT(*) FROM invocations") == invocations
    assert (await env.db(items, receiver.id))[0][0] == 0
    assert await _calls(env) == []


async def test_a_refused_call_to_an_agent_of_another_kind_submits_nothing(
    env: Env,
) -> None:
    env.machine.submit = env.router.submit
    code = await env.h.agent(name="Code")
    sender = await env.machine_agent(name="Sender", peers={"send_to": [code.id]})
    before = await env.db("SELECT COUNT(*) FROM invocations")
    got, found = await env.call(
        sender.id, "POST", f"/a2a/{code.id}/message:send", _send()
    )
    assert (got, _code(found)) == (403, "peer_not_accepted")
    assert await env.db("SELECT COUNT(*) FROM invocations") == before


async def test_an_unknown_agent_and_a_path_without_an_agent(env: Env) -> None:
    sender = await env.machine_agent(name="Sender")
    got, found = await env.call(sender.id, "POST", "/a2a/nobody/message:send", _send())
    assert (got, _code(found)) == (403, "peer_not_allowed")
    got, found = await env.call(sender.id, "GET", "/a2a")
    assert _code(found) == "not_supported"


# --------------------------------------------------------- machine receiver


async def test_the_card_names_only_the_channel(env: Env, a2a_port: Port) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    got, card = await env.call(
        sender.id, "GET", f"/a2a/{receiver.id}/.well-known/agent-card.json"
    )
    assert got == 200, card
    assert card["supportedInterfaces"] == [
        {
            "url": f"http://127.0.0.1:3180/a2a/{receiver.id}",
            "protocolBinding": "HTTP+JSON",
            "protocolVersion": "1.0",
        }
    ]
    assert "signatures" not in card
    assert card["name"] == "Receiver"


async def test_send_message_reaches_the_port_with_the_sender(
    env: Env, a2a_port: Port
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    forged = {"agent_id": receiver.id, "name": "Someone else"}
    got, found = await env.call(
        sender.id,
        "POST",
        f"/a2a/{receiver.id}/message:send",
        _send(metadata={"hagent.sender": forged, "keep": 1}),
        headers={"Hagent-Agent": "forged", "Cookie": "a=b"},
    )
    assert got == 200, found
    assert found["task"]["id"] == "t1"
    (request,) = _card_requests(a2a_port)
    method, path, body, headers = request
    assert (method, path) == ("POST", "/message:send")
    metadata = body["message"]["metadata"]
    assert metadata["hagent.sender"] == {"agent_id": sender.id, "name": "Sender"}
    assert metadata["keep"] == 1
    assert "Hagent-Agent" not in headers
    assert "Cookie" not in headers
    (call,) = await _calls(env)
    assert call["kind"] == "a2a"
    assert (call["sender_id"], call["agent_id"]) == (sender.id, receiver.id)
    assert (call["status"], call["counted"]) == (200, 1)


async def test_the_answer_passes_without_cookies(env: Env, a2a_port: Port) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    connector = aiohttp.UnixConnector(path=str(env.sock(sender.id)))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.post(
            f"http://127.0.0.1:3180/a2a/{receiver.id}/message:send", json=_send()
        ) as response,
    ):
        assert response.status == 200
        assert "Set-Cookie" not in response.headers


async def test_a_stream_passes_event_by_event(env: Env, a2a_port: Port) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    got, text = await env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:stream", _send()
    )
    assert got == 200
    assert text.count("data: ") == 2
    assert "TASK_STATE_COMPLETED" in text


async def test_get_task_passes(env: Env, a2a_port: Port) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    got, found = await env.call(sender.id, "GET", f"/a2a/{receiver.id}/tasks/t1")
    assert (got, found) == (200, {"id": "t1"})
    # A read does not count for the hourly limit.
    assert await _calls(env) == []


async def test_the_hourly_limit_of_the_pair(env: Env, a2a_port: Port) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    await _peers(env, receiver, max_per_hour=1)
    url = f"/a2a/{receiver.id}/message:send"
    got, _ = await env.call(sender.id, "POST", url, _send())
    assert got == 200
    got, found = await env.call(sender.id, "POST", url, _send())
    assert (got, _code(found)) == (429, "peer_rate_limit")
    assert len(_card_requests(a2a_port)) == 1
    # Reads still pass.
    got, _ = await env.call(sender.id, "GET", f"/a2a/{receiver.id}/tasks/t1")
    assert got == 200


async def test_a_port_that_does_not_answer_gives_machine_busy(
    env: Env, closed_port: int
) -> None:
    sender, receiver = await _pair(env, port=closed_port)
    assert env.machine.a2a is not None
    env.machine.a2a.port_seconds = 0.3
    got, found = await env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send()
    )
    assert (got, _code(found)) == (503, "machine_busy")
    (call,) = await _calls(env)
    assert call["code"] == "machine_busy"


# ----------------------------------------------------- peer message receivers


async def test_send_message_to_a_machine_without_an_a2a_port_is_a_peer_item(
    env: Env,
) -> None:
    sender, receiver = await _pair(env, port=None)
    got, found = await env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send("Is it cold?")
    )
    assert got == 200, found
    task = found["task"]
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
    (item,) = [i for i in await env.read(receiver.id, wait=25) if i["kind"] == "peer"]
    assert item["invocation_id"] == task["id"]
    assert item["data"]["text"] == "Is it cold?"
    assert item["data"]["sender"] == {"agent_id": sender.id, "name": "Sender"}
    # The other methods answer not_supported.
    got, found = await env.call(sender.id, "GET", f"/a2a/{receiver.id}/tasks/x")
    assert (got, _code(found)) == (400, "not_supported")
    got, card = await env.call(
        sender.id, "GET", f"/a2a/{receiver.id}/.well-known/agent-card.json"
    )
    assert card["supportedInterfaces"][0]["url"].endswith(f"/a2a/{receiver.id}")
    assert card["skills"][0]["id"] == "message"


async def test_send_message_to_a_pipeline_agent_is_a_peer_invocation(
    env: Env,
) -> None:
    env.machine.submit = env.router.submit
    code = await env.h.agent(name="Code")
    sender = await env.machine_agent(name="Sender", peers={"send_to": [code.id]})
    await _peers(env, code, accept_from=[sender.id])
    got, found = await env.call(
        sender.id, "POST", f"/a2a/{code.id}/message:send", _send("x" * 4000)
    )
    assert got == 200, found
    invocation = found["task"]["id"]
    (row,) = await env.db(
        "SELECT source, request FROM invocations WHERE id = ?", invocation
    )
    assert row["source"] == "peer"
    block = json.loads(row["request"])["caller"]["peer"]
    assert block == {"agent_id": sender.id, "agent_name": "Sender", "depth": 1}

    # More than 4000 characters is refused.
    got, found = await env.call(
        sender.id, "POST", f"/a2a/{code.id}/message:send", _send("x" * 4001)
    )
    assert (got, _code(found)) == (400, "bad_request")


def test_a_machine_sender_needs_no_peer_tool_group() -> None:
    """The router checks the sender again when a queued peer message starts:
    a machine agent has no tool groups (TASK-210.6)."""

    @dataclass
    class _Agent:
        definition: Any
        enabled: bool = True
        parent_agent_id: str | None = None
        name: str = "Sender"

    @dataclass
    class _Tools:
        peer: bool = False

    @dataclass
    class _Definition:
        kind: str
        tools: _Tools = field(default_factory=_Tools)

    assert sender_refusal(_Agent(_Definition("machine"))) is None  # type: ignore[arg-type]
    refusal = sender_refusal(_Agent(_Definition("pipeline")))  # type: ignore[arg-type]
    assert refusal is not None
    assert refusal[0] == "tool_off"


# ------------------------------------------------------------------ /agents


async def test_agents_lists_send_to(env: Env) -> None:
    sender, receiver = await _pair(env, port=None)
    got, found = await env.call(sender.id, "GET", "/agents")
    assert got == 200
    (entry,) = found["agents"]
    assert entry["agent_id"] == receiver.id
    assert entry["kind"] == "machine"
    assert entry["a2a"] is True
    got, one = await env.call(sender.id, "GET", f"/agents/{receiver.id}")
    assert one == entry
    # The receiver does not list the sender in send_to.
    got, found = await env.call(receiver.id, "GET", f"/agents/{sender.id}")
    assert got == 404
    await _peers(env, receiver, accept_from=[])
    got, found = await env.call(sender.id, "GET", "/agents")
    assert found["agents"][0]["a2a"] is False


async def test_a_queued_peer_message_of_a_machine_starts(env: Env) -> None:
    """The router does not refuse the message at its start with tool_off."""
    sender, receiver = await _pair(env, port=None)
    _, found = await env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send()
    )
    invocation = found["task"]["id"]
    items = [i for i in await env.read(receiver.id, wait=25) if i["kind"] == "peer"]
    await env.ack(receiver.id, items[0]["id"])

    async def ended() -> bool:
        rows = await env.db(
            "SELECT status, error_code FROM invocations WHERE id = ?", invocation
        )
        return rows[0]["status"] not in {"queued", "running"}

    for _ in range(100):
        if await ended():
            break
        await asyncio.sleep(0.05)
    (row,) = await env.db(
        "SELECT status, error_code FROM invocations WHERE id = ?", invocation
    )
    assert row["status"] == "ok", dict(row)


# ------------------------------------------------- review fixes (TASK-210.6)


async def test_a_read_never_starts_the_machine(env: Env, closed_port: int) -> None:
    """The card, get and cancel answer machine_busy at once when the port is
    down. Only a send starts the machine, after the rate check."""
    sender, receiver = await _pair(env, port=closed_port)
    await _peers(env, receiver, max_per_hour=1)
    a2a = env.machine.a2a
    assert a2a is not None
    a2a.port_seconds = 0.2
    started: list[str] = []
    real = a2a._parts.ensure

    async def ensure(agent_id: str) -> None:
        started.append(agent_id)
        await real(agent_id)

    a2a._parts = dataclasses.replace(a2a._parts, ensure=ensure)
    for method, tail in (
        ("GET", ".well-known/agent-card.json"),
        ("GET", "tasks/x"),
        ("POST", "tasks/x:cancel"),
    ):
        got, found = await env.call(sender.id, method, f"/a2a/{receiver.id}/{tail}")
        assert (got, _code(found)) == (503, "machine_busy"), tail
    assert started == []
    url = f"/a2a/{receiver.id}/message:send"
    got, found = await env.call(sender.id, "POST", url, _send())
    assert (got, _code(found)) == (503, "machine_busy")
    assert started == [receiver.id]
    # Above the hourly limit, a send starts nothing.
    got, found = await env.call(sender.id, "POST", url, _send())
    assert (got, _code(found)) == (429, "peer_rate_limit")
    assert started == [receiver.id]


async def test_each_forwarded_call_names_its_sender(env: Env, a2a_port: Port) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    forged = {"Hagent-Sender": receiver.id}
    base = f"/a2a/{receiver.id}"
    await env.call(
        sender.id, "GET", f"{base}/.well-known/agent-card.json", headers=forged
    )
    await env.call(sender.id, "GET", f"{base}/tasks/t1", headers=forged)
    await env.call(sender.id, "POST", f"{base}/tasks/t1:cancel", headers=forged)
    await env.call(sender.id, "POST", f"{base}/message:send", _send(), headers=forged)
    paths = [r[1] for r in a2a_port.requests]
    assert "/tasks/t1" in paths
    assert "/tasks/t1:cancel" in paths
    assert "/message:send" in paths
    for _method, path, _body, headers in a2a_port.requests:
        assert headers.get("Hagent-Sender") == sender.id, path


async def test_the_hourly_limit_holds_for_a_pipeline_receiver(env: Env) -> None:
    """Each passed send starts a model invocation of the receiver."""
    env.machine.submit = env.router.submit
    code = await env.h.agent(name="Code")
    sender = await env.machine_agent(name="Sender", peers={"send_to": [code.id]})
    await _peers(env, code, accept_from=[sender.id], max_per_hour=1)
    url = f"/a2a/{code.id}/message:send"
    got, found = await env.call(sender.id, "POST", url, _send())
    assert got == 200, found
    got, found = await env.call(sender.id, "POST", url, _send())
    assert (got, _code(found)) == (429, "peer_rate_limit")
    rows = await env.db(
        "SELECT id FROM invocations WHERE agent_id = ? AND source = 'peer'", code.id
    )
    assert len(rows) == 1


@pytest.mark.parametrize("task", ["..", ".", "%2e%2e", "%2E"])
async def test_a_dot_task_id_reaches_no_port(
    env: Env, a2a_port: Port, task: str
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    connector = aiohttp.UnixConnector(path=str(env.sock(sender.id)))
    for tail in (f"tasks/{task}", f"tasks/{task}:cancel"):
        url = URL(f"http://127.0.0.1:3180/a2a/{receiver.id}/{tail}", encoded=True)
        method = "POST" if tail.endswith(":cancel") else "GET"
        async with (
            aiohttp.ClientSession(connector=connector, connector_owner=False) as s,
            s.request(method, url) as response,
        ):
            assert response.status == 400, tail
            assert _code(await response.json(content_type=None)) == "not_supported"
    await connector.close()
    assert _card_requests(a2a_port) == []


async def test_agents_lists_no_agent_that_is_off_and_no_sub_agent(env: Env) -> None:
    sender, receiver = await _pair(env, port=None)
    child = await env.machine_agent(name="Child")
    await _peers(env, sender, send_to=[receiver.id, child.id])
    # The definition refuses a sub-agent in send_to. An agent that becomes a
    # sub-agent later stays in the list.
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE agents SET parent_agent_id = ? WHERE id = ?",
            (receiver.id, child.id),
        )
    )
    _, found = await env.call(sender.id, "GET", "/agents")
    assert [a["agent_id"] for a in found["agents"]] == [receiver.id]
    got, _ = await env.call(sender.id, "GET", f"/agents/{child.id}")
    assert got == 404
    await env.h.agents.set_enabled(receiver.id, False)
    _, found = await env.call(sender.id, "GET", "/agents")
    assert found["agents"] == []


# ------------------------------------------- second review fixes (TASK-210.6)


async def test_an_a2a_body_follows_the_channel_body_rules(
    env: Env, a2a_port: Port
) -> None:
    """At most 100,000 values, as each other JSON route of the channel. The
    refusal has the A2A shape, and nothing reaches the port."""
    sender, receiver = await _pair(env, port=a2a_port.port)
    body = _send()
    body["message"]["metadata"]["x"] = [0] * 100_001
    url = f"/a2a/{receiver.id}/message:send"
    got, found = await env.call(sender.id, "POST", url, body)
    assert (got, _code(found)) == (400, "bad_request")
    got, found = await env.call(
        sender.id,
        "POST",
        url,
        data=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert (got, _code(found)) == (400, "bad_request")
    assert a2a_port.requests == []
    assert await _calls(env) == []


async def test_a_large_a2a_body_parses_off_the_event_loop(
    env: Env, a2a_port: Port, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An accepted body near both limits: about 99,000 values and close to
    4 MiB. Its parse and its write for the port run off the event loop."""
    sender, receiver = await _pair(env, port=a2a_port.port)
    body = _send(metadata={"values": [0] * 98_900, "text": ""})
    room = bodies.MAX_COMMAND_BYTES - 48 * 1024 - len(json.dumps(body))
    body["message"]["metadata"]["text"] = "a" * room
    raw = json.dumps(body).encode()
    assert bodies.MAX_COMMAND_BYTES - 64 * 1024 < len(raw) < bodies.MAX_COMMAND_BYTES
    loop_thread = threading.get_ident()
    parse_threads: list[int] = []
    dump_threads: list[int] = []
    load = json_text.loads_counted
    dump = a2a._dumps

    def observed_load(
        text: json_text.Raw,
        max_values: int = json_text.MAX_VALUES,
        parse_constant: Callable[[str], Any] | None = json_text.refuse_constant,
    ) -> tuple[Any, int]:
        if len(text) == len(raw):
            parse_threads.append(threading.get_ident())
        return load(text, max_values, parse_constant)

    def observed_dump(value: Any) -> bytes:
        dump_threads.append(threading.get_ident())
        return dump(value)

    monkeypatch.setattr(json_text, "loads_counted", observed_load)
    monkeypatch.setattr(a2a, "_dumps", observed_dump)
    got, found = await env.call(
        sender.id,
        "POST",
        f"/a2a/{receiver.id}/message:send",
        data=raw,
        headers={"Content-Type": "application/json"},
    )
    assert got == 200, found
    (request,) = [r for r in a2a_port.requests if r[0] == "POST"]
    sent = request[2]
    assert len(sent["message"]["metadata"]["values"]) == 98_900
    assert len(sent["message"]["metadata"]["text"]) == room
    [parse_thread] = parse_threads
    [dump_thread] = dump_threads
    assert parse_thread != loop_thread, "the request body parsed on the loop thread"
    assert dump_thread != loop_thread, (
        "the forwarded body serialized on the loop thread"
    )


async def test_card_reads_share_the_encoded_bytes(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender, receiver = await _pair(env, port=None)
    service = env.machine.a2a
    assert service is not None
    calls = 0
    data = (
        json.dumps(dict(CARD, skills=[{"name": "x"}] * 58000))
        .encode()
        .ljust(a2a.MAX_CARD)
    )
    assert len(data) == a2a.MAX_CARD

    async def fetch(*args: Any, **kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        nonlocal calls
        calls += 1
        return 200, {}, data

    monkeypatch.setattr(port_proxy, "fetch", fetch)
    samples = []
    for n in range(3):
        start = time.thread_time()
        for _ in range(100):
            response = await service._card(receiver, str(n), 8000, sender, Tap())
            assert response.status == 200
        samples.append(time.thread_time() - start)
        assert calls == n + 1
    assert min(samples) < 0.050, samples


async def test_card_parse_error_status(
    env: Env, a2a_port: Port, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)

    async def fetch(*args: Any, **kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        return 200, {}, b"[" * 100000 + b"]" * 100000

    monkeypatch.setattr(port_proxy, "fetch", fetch)
    status, _ = await env.call(sender.id, "GET", f"/a2a/{receiver.id}/{a2a.CARD_PATH}")
    assert status == 502


async def test_card_readers_share_only_their_own_fetch(
    env: Env, a2a_port: Port, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    service = env.machine.a2a
    assert service is not None
    started = []
    release = asyncio.Event()

    async def fetch(
        socket: str, *_args: Any, **_kwargs: Any
    ) -> tuple[int, dict[str, str], bytes]:
        started.append(socket)
        await release.wait()
        return 503, {}, b""

    monkeypatch.setattr(port_proxy, "fetch", fetch)
    addresses = [str(i) for i in range(9)]
    calls = [
        asyncio.create_task(service._card(receiver, sock, 8000, sender, Tap()))
        for sock in [*addresses, *addresses]
    ]
    # Each fetch has reached the same gate, even if other ports wait.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    concurrent = set(started)
    release.set()
    answers = await asyncio.gather(*calls, return_exceptions=True)
    assert all(isinstance(err, a2a.A2aError) for err in answers)
    assert concurrent == set(addresses)
    assert sorted(started) == addresses


# ---------------------------------------- the link during a call (TASK-292.32)


@pytest.mark.parametrize("cut", CUTS)
@pytest.mark.parametrize(
    ("operation", "with_port"), [("send", True), ("stream", True), ("send", False)]
)
async def test_a_link_that_ends_while_the_body_comes(
    env: Env, a2a_port: Port, operation: str, cut: str, with_port: bool
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port if with_port else None)
    data = json.dumps(_send()).encode()
    reader, writer = await asyncio.open_unix_connection(str(env.sock(sender.id)))
    try:
        writer.write(
            f"POST /a2a/{receiver.id}/message:{operation} HTTP/1.1\r\nHost: x\r\n"
            "Content-Type: application/json\r\nConnection: close\r\n"
            f"Content-Length: {len(data)}\r\n\r\n".encode()
            + data[:-1]
        )
        await writer.drain()
        channel = env.machine.channel
        assert channel is not None
        await wait_until(lambda: channel._total.held > 0)
        code, _ = await _cut(env, sender, receiver, cut)
        writer.write(data[-1:])
        found = await asyncio.wait_for(reader.read(), WAIT_SECONDS)
    finally:
        writer.close()
    assert code.encode() in found
    assert a2a_port.requests == []
    assert await env.db("SELECT id FROM invocations WHERE source = 'peer'") == []
    assert await env.db("SELECT id FROM machine_port_calls") == []


async def test_a_link_that_ends_while_the_machine_starts(
    env: Env, a2a_port: Port, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender, receiver = await _pair(env, port=a2a_port.port)
    service = env.machine.a2a
    assert service is not None

    async def ready(*_: Any) -> None:
        await _cut(env, sender, receiver, "accept_from")

    monkeypatch.setattr(service, "_ready", ready)
    status, body = await env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send()
    )
    assert (status, _code(body)) == (403, "peer_not_accepted")
    assert a2a_port.requests == []
    (row,) = await _calls(env)
    assert row["code"] == "peer_not_accepted"
