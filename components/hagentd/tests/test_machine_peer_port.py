"""Peer messages of code and pipeline agents to a machine agent with an
``a2a`` port (TASK-210.44, design-machine section 5.5, "Senders of other
kinds").

The peer service checks the message (both peer lists, the depth and the
hourly limit of the pair) and submits a peer invocation. The router checks
the link again at the start. The machine harness then sends the message to
the ``a2a`` port as A2A ``SendMessage``, with the trusted ``Hagent-Sender``
header. A receiver with no ``a2a`` port gets an inbox item.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import web
from hagent_app.agents import Agent
from hagent_app.peers.service import PeerError, PeerService
from helpers.wait import polls
from test_machine_a2a import Port, _calls, _peers
from test_machine_a2a import a2a_port as a2a_port  # noqa: PLC0414 - the fixture
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

_ITEMS = "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ? AND kind = 'peer'"


async def _code_pair(env: Env, *, port: int | None) -> tuple[Agent, Agent, PeerService]:
    """A code sender and a machine receiver that allow the link, and the peer
    service of the sender. The receiver declares an a2a port on ``port``."""
    receiver = await env.machine_agent(name="Receiver")
    sender = await env.h.agent(
        name="Coder", tools={"peer": True}, peers={"send_to": [receiver.id]}
    )
    receiver = await _peers(env, receiver, accept_from=[sender.id])
    if port is not None:
        status, found = await env.call(
            receiver.id, "PUT", "/ports/calls", {"port": port, "mode": "a2a"}
        )
        assert status == 201, found
    service = PeerService()
    service.bind(env.h.db, env.h.agents.reader)
    service.use_router(env.router)
    return sender, receiver, service


async def _ended(env: Env, invocation_id: str) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for _ in polls():
        (found,) = await env.db(
            "SELECT status, error_code, error, machine_path, result FROM invocations"
            " WHERE id = ?",
            invocation_id,
        )
        row = dict(found)
        if row["status"] not in {"queued", "running"}:
            return row
        await asyncio.sleep(0.05)
    return row


def _sends(port: Port) -> list[Any]:
    return [r for r in port.requests if r[1] == "/message:send"]


async def test_a_peer_message_reaches_the_a2a_port_as_send_message(
    env: Env, a2a_port: Port
) -> None:
    sender, receiver, service = await _code_pair(env, port=a2a_port.port)
    sent = await service.send(sender, receiver.id, "Is it cold?", None)
    row = await _ended(env, sent["invocation_id"])
    assert (row["status"], row["machine_path"]) == ("ok", 1), row
    # Only the ID and the state of the task of the receiver stay.
    assert json.loads(row["result"]) == {
        "a2a": {"id": "t1", "state": "TASK_STATE_COMPLETED"}
    }
    ((method, _, body, headers),) = _sends(a2a_port)
    assert method == "POST"
    assert headers["Hagent-Sender"] == sender.id
    message = body["message"]
    assert message["messageId"] == sent["invocation_id"]
    assert message["role"] == "ROLE_USER"
    assert message["parts"] == [{"text": "Is it cold?"}]
    assert message["metadata"]["hagent.sender"] == {
        "agent_id": sender.id,
        "name": "Coder",
    }
    assert body["configuration"] == {"returnImmediately": True}
    # No inbox item. The record of the call does not count again for the
    # hourly limit: the invocation row counts.
    assert (await env.db(_ITEMS, receiver.id))[0][0] == 0
    (call,) = await _calls(env)
    assert (call["sender_id"], call["agent_id"]) == (sender.id, receiver.id)
    assert (call["status"], call["counted"]) == (200, 0)


async def test_without_an_a2a_port_a_peer_message_is_an_inbox_item(
    env: Env,
) -> None:
    sender, receiver, service = await _code_pair(env, port=None)
    sent = await service.send(sender, receiver.id, "Hello", None)
    items = [i for i in await env.read(receiver.id, wait=25) if i["kind"] == "peer"]
    (item,) = items
    assert item["invocation_id"] == sent["invocation_id"]
    assert item["data"]["sender"] == {"agent_id": sender.id, "name": "Coder"}
    assert await _calls(env) == []


@pytest.mark.parametrize("cut", ["send_to", "accept_from", "rate"])
async def test_a_refused_peer_message_reaches_neither_port_nor_inbox(
    env: Env, a2a_port: Port, cut: str
) -> None:
    sender, receiver, service = await _code_pair(env, port=a2a_port.port)
    if cut == "rate":
        await _peers(env, receiver, max_per_hour=1)
        first = await service.send(sender, receiver.id, "one", None)
        await _ended(env, first["invocation_id"])
        code = "peer_rate_limit"
    elif cut == "send_to":
        sender = await _peers(env, sender, send_to=[])
        code = "peer_not_allowed"
    else:
        await _peers(env, receiver, accept_from=[])
        code = "peer_not_accepted"
    a2a = env.machine.a2a
    assert a2a is not None
    started: list[str] = []
    real = a2a._parts.ensure

    async def ensure(agent_id: str) -> None:
        started.append(agent_id)
        await real(agent_id)

    a2a._parts = dataclasses.replace(a2a._parts, ensure=ensure)
    before = await env.db("SELECT COUNT(*) FROM invocations")
    requests = list(a2a_port.requests)
    calls = await _calls(env)
    items = (await env.db(_ITEMS, receiver.id))[0][0]
    with pytest.raises(PeerError) as raised:
        await service.send(sender, receiver.id, "two", None)
    assert raised.value.code == code
    # Nothing reached the port, the router or the inbox. No record, and the
    # machine did not start: the message costs nothing.
    await asyncio.sleep(0.1)
    assert a2a_port.requests == requests
    assert await env.db("SELECT COUNT(*) FROM invocations") == before
    assert (await env.db(_ITEMS, receiver.id))[0][0] == items == 0
    assert await _calls(env) == calls
    assert started == []


async def test_a_link_cut_while_the_message_waits_reaches_no_port(
    env: Env, a2a_port: Port
) -> None:
    """The router checks the link again when a queued message starts."""
    sender, receiver, service = await _code_pair(env, port=a2a_port.port)
    # The link goes away after the checks of the peer service and before the
    # router starts the job.
    real_submit = env.router.submit
    gate = asyncio.Event()

    async def held(request: Any) -> Any:
        await _peers(env, receiver, accept_from=[])
        gate.set()
        return await real_submit(request)

    service.use_router(_Router(held, env.router.get))
    sent = await service.send(sender, receiver.id, "late", None)
    await gate.wait()
    row = await _ended(env, sent["invocation_id"])
    assert row["error_code"] == "peer_not_accepted", row
    assert a2a_port.requests == []
    assert (await env.db(_ITEMS, receiver.id))[0][0] == 0
    assert await _calls(env) == []


@dataclasses.dataclass
class _Router:
    submit: Any
    get: Any


async def test_a_port_that_does_not_answer_ends_with_machine_busy(
    env: Env, closed_port: int
) -> None:
    sender, receiver, service = await _code_pair(env, port=closed_port)
    assert env.machine.a2a is not None
    env.machine.a2a.port_seconds = 0.3
    sent = await service.send(sender, receiver.id, "Hello", None)
    row = await _ended(env, sent["invocation_id"])
    assert (row["status"], row["error_code"]) == ("error", "machine_busy"), row
    # No fallback to the inbox: a message never arrives two times.
    assert (await env.db(_ITEMS, receiver.id))[0][0] == 0
    (call,) = await _calls(env)
    assert call["code"] == "machine_busy"


# ------------------------------------------------ review of TASK-210.44


@dataclasses.dataclass
class Slow:
    """An a2a port with a status, a body and a delay that a test sets."""

    port: int
    status: int = 200
    body: bytes = b'{"task": {"id": "t1", "status": {"state": "TASK_STATE_WORKING"}}}'
    delay: float = 0.0
    # The send with this text waits for ``go``.
    held: str | None = None
    go: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    # (text, time of the request, time of the answer) of each send.
    sends: list[tuple[str, float, float]] = dataclasses.field(default_factory=list)


@pytest.fixture
async def slow_port() -> AsyncIterator[Slow]:
    found = Slow(0)
    loop = asyncio.get_running_loop()

    async def handle(request: web.Request) -> web.StreamResponse:
        if request.path == "/.well-known/agent-card.json":
            return web.json_response({"name": "Receiver"})
        start = loop.time()
        body = await request.json()
        text = body["message"]["parts"][0]["text"]
        await asyncio.sleep(found.delay)
        if text == found.held:
            await found.go.wait()
        found.sends.append((text, start, loop.time()))
        return web.Response(
            status=found.status, body=found.body, content_type="application/json"
        )

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        found.port = int(runner.addresses[0][1])
        yield found
    finally:
        found.go.set()
        await runner.cleanup()


async def _send_and_end(
    env: Env, service: PeerService, sender: Agent, receiver: Agent, text: str = "x"
) -> dict[str, Any]:
    sent = await service.send(sender, receiver.id, text, None)
    return await _ended(env, sent["invocation_id"])


@pytest.mark.parametrize(
    ("status", "body"),
    [(500, b"{}"), (200, b" " * (1024 * 1024 + 10))],
    ids=["status-500", "over-1-mib"],
)
async def test_a_bad_answer_ends_with_upstream_error(
    env: Env, slow_port: Slow, status: int, body: bytes
) -> None:
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    slow_port.status, slow_port.body = status, body
    row = await _send_and_end(env, service, sender, receiver)
    assert (row["status"], row["error_code"]) == ("error", "upstream_error"), row
    assert (await env.db(_ITEMS, receiver.id))[0][0] == 0


async def test_the_result_keeps_short_fields_only(env: Env, slow_port: Slow) -> None:
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    task = {"id": "i" * 5000, "status": {"state": "s" * 1100}, "history": ["x"]}
    slow_port.body = json.dumps({"task": task}).encode()
    row = await _send_and_end(env, service, sender, receiver)
    assert json.loads(row["result"]) == {"a2a": {"id": "i" * 200, "state": "s" * 64}}


async def test_a_slow_port_does_not_hold_the_lane(env: Env, slow_port: Slow) -> None:
    """A message of another sender reaches the port while the first waits."""
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    other = await env.h.agent(
        name="Other", tools={"peer": True}, peers={"send_to": [receiver.id]}
    )
    receiver = await _peers(env, receiver, accept_from=[sender.id, other.id])
    slow_port.held = "first"
    first = await service.send(sender, receiver.id, "first", None)
    second = await service.send(other, receiver.id, "second", None)
    # The first send has no answer until the second one ended.
    assert (await _ended(env, second["invocation_id"]))["status"] == "ok"
    slow_port.go.set()
    assert (await _ended(env, first["invocation_id"]))["status"] == "ok"
    assert [text for text, _, _ in slow_port.sends] == ["second", "first"]


async def test_the_messages_of_one_sender_keep_their_order(
    env: Env, slow_port: Slow
) -> None:
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    slow_port.delay = 0.2
    sent = [await service.send(sender, receiver.id, t, None) for t in "abc"]
    for one in sent:
        assert (await _ended(env, one["invocation_id"]))["status"] == "ok"
    assert [t for t, _, _ in slow_port.sends] == ["a", "b", "c"]
    # One send at a time: each starts after the answer to the one before.
    for (_, _, end), (_, start, _) in itertools.pairwise(slow_port.sends):
        assert start >= end


def _count_starts(env: Env) -> list[str]:
    a2a = env.machine.a2a
    assert a2a is not None
    started: list[str] = []
    real = a2a._parts.ensure

    async def ensure(agent_id: str) -> None:
        started.append(agent_id)
        await real(agent_id)

    a2a._parts = dataclasses.replace(a2a._parts, ensure=ensure)
    return started


async def test_a_stopped_machine_starts_once(env: Env, closed_port: int) -> None:
    sender, receiver, service = await _code_pair(env, port=closed_port)
    assert env.machine.a2a is not None
    env.machine.a2a.port_seconds = 0.3
    started = _count_starts(env)
    row = await _send_and_end(env, service, sender, receiver)
    assert row["error_code"] == "machine_busy", row
    assert started == [receiver.id]


async def test_a_held_machine_gets_an_inbox_item_at_once(
    env: Env, slow_port: Slow
) -> None:
    """The operator stopped the machine: the message waits in the inbox, and
    nothing starts the machine or calls the port."""
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    a2a = env.machine.a2a
    assert a2a is not None
    started = _count_starts(env)

    async def held(agent_id: str) -> bool:
        return agent_id == receiver.id

    a2a._parts = dataclasses.replace(a2a._parts, held=held)
    sent = await service.send(sender, receiver.id, "wait", None)
    # A long poll returns at the first item of any kind. Under load another
    # item can come first, so read until the peer item is there.
    peers: list[dict[str, Any]] = []
    async with asyncio.timeout(25):
        while not peers:
            peers = [
                i for i in await env.read(receiver.id, wait=5) if i["kind"] == "peer"
            ]
    (item,) = peers
    assert item["invocation_id"] == sent["invocation_id"]
    assert slow_port.sends == []
    assert started == []
    assert await _calls(env) == []


@pytest.mark.parametrize("when", ["before_start", "after_start"])
async def test_a_link_cut_in_deliver_reaches_no_port(
    env: Env, slow_port: Slow, when: str
) -> None:
    """The router started the job. Then the receiver drops the sender: before
    the start of the machine, or while it starts. deliver reads the agents
    again and sends nothing."""
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    a2a = env.machine.a2a
    assert a2a is not None

    async def cut() -> None:
        await _peers(env, receiver, accept_from=[])

    if when == "before_start":
        real_has = a2a.has_port

        async def has_port(agent: Agent) -> bool:
            found = await real_has(agent)
            await cut()
            return found

        a2a.has_port = has_port  # type: ignore[method-assign]
    else:
        real_ready = a2a._ready

        async def ready(
            receiver_id: str, socket: str, port: int, sender: Agent
        ) -> None:
            await real_ready(receiver_id, socket, port, sender)
            await cut()

        a2a._ready = ready  # type: ignore[method-assign]
    row = await _send_and_end(env, service, sender, receiver)
    assert (row["status"], row["error_code"]) == ("error", "peer_not_accepted"), row
    assert slow_port.sends == []
    assert (await env.db(_ITEMS, receiver.id))[0][0] == 0


async def test_a_link_cut_before_the_start_starts_no_machine(
    env: Env, closed_port: int
) -> None:
    """deliver checks both lists before the start of the machine, so a
    refused message costs no start."""
    sender, receiver, service = await _code_pair(env, port=closed_port)
    a2a = env.machine.a2a
    assert a2a is not None
    a2a.port_seconds = 0.3
    started = _count_starts(env)
    real_has = a2a.has_port

    async def has_port(agent: Agent) -> bool:
        found = await real_has(agent)
        await _peers(env, receiver, accept_from=[])
        return found

    a2a.has_port = has_port  # type: ignore[method-assign]
    row = await _send_and_end(env, service, sender, receiver)
    assert row["error_code"] == "peer_not_accepted", row
    assert started == []


async def test_peer_result_keeps_the_valid_fields(env: Env, slow_port: Slow) -> None:
    sender, receiver, service = await _code_pair(env, port=slow_port.port)
    task = {"id": "a\ud800b", "status": {"state": "working"}}
    slow_port.body = json.dumps({"task": task}).encode()
    row = await _send_and_end(env, service, sender, receiver)
    assert row["status"] == "ok"
    assert json.loads(row["result"]) == {"a2a": {"state": "working"}}
