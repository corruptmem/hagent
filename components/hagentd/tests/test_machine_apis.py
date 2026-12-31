"""Calls to the ``api`` port of a peer (TASK-268.4, design-machine section
5.15).

``Machine`` is a raw TCP server that stands in for the machine of the receiver.
It counts each connection and each byte. So a refusal test proves that nothing
reaches the machine, and not only that no request parses there.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.app import App
from hagent_app.machine import apis, port_proxy, traffic
from hagent_app.machine.apis import PeerApis
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.ports import PortError, parse
from hagent_app.machine.traffic import ApiCall, Traffic
from hagent_app.machine.traffic_text import Raw, plain_url_text
from hagent_app.redact import forms
from hagent_app.storage import connect, migrate
from helpers.migrations import before
from helpers.wait import WAIT_SECONDS, polls, wait_until
from test_machine_a2a import _pair, _peers
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_traffic import SECRET, Box
from test_machine_traffic import box as box  # noqa: PLC0414 - the fixture

type Script = Callable[[str, asyncio.StreamWriter], Awaitable[None]]


def _answer(body: bytes = b"ok", *headers: str, status: int = 200) -> bytes:
    lines = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}", *headers]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


@dataclass
class Machine:
    port: int
    connections: int = 0
    heads: list[str] = field(default_factory=list)
    bodies: list[bytes] = field(default_factory=list)
    script: Script | None = None
    answer: bytes = field(default_factory=_answer)

    @property
    def quiet(self) -> bool:
        return self.connections == 0

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            length = next(
                (
                    int(line.split(":")[1])
                    for line in head.split("\r\n")
                    if line.lower().startswith("content-length:")
                ),
                0,
            )
            self.bodies.append(await reader.readexactly(length))
            self.heads.append(head)
            if self.script is not None:
                await self.script(head, writer)
            else:
                writer.write(self.answer)
            await writer.drain()
        except ConnectionError, asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    def headers(self, index: int = -1) -> dict[str, str]:
        lines = self.heads[index].split("\r\n")[1:]
        return {
            k.lower(): v.strip() for k, _, v in (x.partition(":") for x in lines) if k
        }


@pytest.fixture
async def machine() -> AsyncIterator[Machine]:
    found = Machine(0)
    server = await asyncio.start_server(found.handle, "127.0.0.1", 0)
    try:
        found.port = int(server.sockets[0].getsockname()[1])
        yield found
    finally:
        server.close()


async def _open(
    env: Env, machine: Machine, *, peers: bool = True, path: str = "/"
) -> tuple[Agent, Agent]:
    """A caller and a receiver with a link, and the api port ``data``."""
    sender, receiver = await _pair(env, port=None)
    await _declare(env, receiver, machine.port, peers=peers, path=path)
    return sender, receiver


async def _declare(env: Env, agent: Agent, port: int, **fields: Any) -> None:
    body = {"port": port, "mode": "api", **fields}
    status, found = await env.call(agent.id, "PUT", "/ports/data", body)
    assert status in {200, 201}, found


@asynccontextmanager
async def _raw(
    env: Env, agent: Agent, request: str
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    """Send the bytes as they are: a client library would change the path."""
    reader, writer = await asyncio.open_unix_connection(str(env.sock(agent.id)))
    try:
        writer.write(request.encode())
        yield reader, writer
    finally:
        writer.close()


async def _line(env: Env, agent: Agent, target: str) -> tuple[int, Any]:
    text = f"GET {target} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
    async with _raw(env, agent, text) as (reader, _):
        found = await asyncio.wait_for(reader.read(), 20)
    head, _, body = found.partition(b"\r\n\r\n")
    status = int(head.split()[1])
    try:
        return status, json.loads(body)
    except ValueError:
        return status, body


def _apis(env: Env) -> PeerApis:
    assert env.machine.apis is not None
    return env.machine.apis


async def _refused(
    env: Env, sender: Agent, path: str, status: int, code: str
) -> dict[str, Any]:
    got, found = await env.call(sender.id, "GET", path)
    assert (got, found["error"]["code"]) == (status, code), found
    error: dict[str, Any] = found["error"]
    return error


# --------------------------------------------------------- the declaration


def test_a_port_is_closed_to_peers_until_it_says_so() -> None:
    assert parse("data", {"port": 8080, "mode": "api"}).peers is False
    found = parse("data", {"port": 8080, "mode": "api", "peers": True})
    assert found.to_json()["peers"] is True
    for mode in ("ui", "a2a", "webhook", "mcp"):
        for value in (True, False):
            with pytest.raises(PortError, match="only an api port") as err:
                parse("data", {"port": 8080, "mode": mode, "peers": value})
            assert err.value.code == "bad_request"
        assert "peers" not in parse("data", {"port": 8080, "mode": mode}).to_json()
    for bad in (1, "true", None):
        with pytest.raises(PortError, match="true or false"):
            parse("data", {"port": 8080, "mode": "api", "peers": bad})


async def test_a_new_declaration_closes_the_port_again(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    await _declare(env, receiver, machine.port)
    await _refused(env, sender, f"/apis/{receiver.id}/data/x", 403, "port_closed")
    assert machine.quiet


# --------------------------------------------------------------- the call


async def test_a_call_returns_the_status_the_headers_and_the_body(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    machine.answer = _answer(b'{"t": 18}', "X-Own: yes", status=207)
    text = (
        f"PATCH /apis/{receiver.id}/data/rooms/1?a=b%20c HTTP/1.1\r\nHost: x\r\n"
        "Connection: close\r\nContent-Length: 5\r\n\r\nhello"
    )
    async with _raw(env, sender, text) as (reader, _):
        found = (await asyncio.wait_for(reader.read(), 20)).decode()
    assert found.startswith("HTTP/1.1 207 ")
    assert "X-Own: yes" in found
    assert f"Hagent-Peer: {receiver.id}" in found
    assert found.endswith('{"t": 18}')
    assert machine.heads[0].startswith("PATCH /rooms/1?a=b%20c HTTP/1.1\r\n")
    assert machine.bodies == [b"hello"]
    # No turn, no inbox item, no count for the hourly limit.
    assert await env.db("SELECT id FROM invocations WHERE source = 'peer'") == []
    assert await env.db("SELECT id FROM machine_port_calls") == []


async def test_the_port_gets_the_trusted_sender_and_no_cookie(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    status, _ = await env.call(
        sender.id,
        "POST",
        f"/apis/{receiver.id}/data/x",
        data=b"x",
        headers={
            "Hagent-Sender": receiver.id,
            "Hagent_Sender": receiver.id,
            "X-Hagent-Role": "operator",
            "Hagent-Peer": "x",
            "Cookie": "a=b",
            "Connection": "close, X-Hop",
            "X-Hop": "1",
            "Proxy-Authorization": "Basic x",
            "X-Forwarded-For": "1.2.3.4",
            "Authorization": "Bearer own",
            "Expect": "100-continue",
        },
    )
    assert status == 200
    got = machine.headers()
    assert got["hagent-sender"] == sender.id
    assert [k for k in got if "hagent" in k] == ["hagent-sender"]
    for gone in (
        "cookie",
        "x-hop",
        "proxy-authorization",
        "x-forwarded-for",
        "expect",
    ):
        assert gone not in got
    assert got["authorization"] == "Bearer own"
    assert got["host"] == f"127.0.0.1:{machine.port}"


async def test_a_caller_that_names_no_encoding_gets_plain_bytes(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    await _line(env, sender, f"/apis/{receiver.id}/data/x")
    assert machine.headers()["accept-encoding"] == "identity"


async def test_an_unpacked_body_loses_its_encoding(env: Env, machine: Machine) -> None:
    sender, receiver = await _open(env, machine)
    status, _ = await env.call(
        sender.id,
        "POST",
        f"/apis/{receiver.id}/data/x",
        data=gzip.compress(b"hello"),
        headers={"Content-Encoding": "gzip"},
    )
    assert (status, machine.bodies) == (200, [b"hello"])
    assert "content-encoding" not in machine.headers()


async def test_the_answer_has_no_cookie_and_no_forged_header(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    machine.answer = _answer(
        b"x",
        "Set-Cookie: a=b",
        "Hagent-Peer: forged",
        "Hagent-Request: forged",
        "X-Hagent-Y: z",
        "Connection: X-Hop",
        "X-Hop: 1",
    )
    text = f"GET /apis/{receiver.id}/data/x HTTP/1.1\r\nHost: x\r\nConnection: close"
    async with _raw(env, sender, text + "\r\n\r\n") as (reader, _):
        found = (await asyncio.wait_for(reader.read(), 20)).decode().lower()
    assert "set-cookie" not in found
    assert "forged" not in found
    assert "x-h" not in found
    assert f"hagent-peer: {receiver.id}" in found


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("/v1/y/", "/v1/y/"),
        ("http://127.0.0.1:{port}/v1/y?a=1", "/v1/y?a=1"),
        ("z", "/v1/z"),
        ("/other", None),
        ("/ha/api/services/lock/unlock", None),
        ("../../../../ha/api/services/lock/unlock", None),
        ("/v1/%2e%2e/ha", None),
        ("/v1/..%2fha", None),
        ("//127.0.0.1:3180/self", None),
        ("http://127.0.0.1:3180/v1/x", None),
        ("https://example.com/v1/x", None),
        ("/v1\\..\\x", None),
        ("http://[bad/v1", None),
    ],
)
async def test_a_redirect_stays_on_the_port(
    env: Env, machine: Machine, value: str, kept: str | None
) -> None:
    """A client can follow a redirect with the same method and body. So a peer
    must not send it to another route of its own channel."""
    sender, receiver = await _open(env, machine, path="/v1")
    value = value.format(port=machine.port)
    machine.answer = _answer(b"", f"Location: {value}", status=307)
    text = f"GET /apis/{receiver.id}/data/v1/x HTTP/1.1\r\nHost: x\r\nConnection: close"
    async with _raw(env, sender, text + "\r\n\r\n") as (reader, _):
        found = (await asyncio.wait_for(reader.read(), 20)).decode()
    lines = [x for x in found.split("\r\n") if x.lower().startswith("location:")]
    want = [] if kept is None else [f"Location: /apis/{receiver.id}/data{kept}"]
    assert found.startswith("HTTP/1.1 307")
    assert lines == want


# ----------------------------------------------------------- the refusals


async def test_with_no_link_each_refusal_is_the_same(
    env: Env, machine: Machine
) -> None:
    """The caller must not learn that an agent or a port exists."""
    sender, receiver = await _open(env, machine)
    seen = []
    paths = (f"/apis/{receiver.id}/data/x", f"/apis/{receiver.id}/none/x")
    await _peers(env, sender, send_to=[])
    seen += [await _refused(env, sender, p, 403, "peer_not_allowed") for p in paths]
    path = f"/apis/{'0' * 32}/data/x"
    seen.append(await _refused(env, sender, path, 403, "peer_not_allowed"))
    await _peers(env, sender, send_to=[receiver.id])
    await _peers(env, receiver, accept_from=[])
    seen += [await _refused(env, sender, p, 403, "peer_not_allowed") for p in paths]
    await env.h.agents.set_enabled(receiver.id, False)
    path = f"/apis/{receiver.id}/data/x"
    seen.append(await _refused(env, sender, path, 403, "peer_not_allowed"))
    assert all(found == seen[0] for found in seen)
    assert machine.quiet
    assert await env.db("SELECT id FROM machine_api_calls") == []


async def test_a_link_in_one_direction_gives_no_access_back(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    await _declare(env, sender, machine.port, peers=True)
    path = f"/apis/{sender.id}/data/x"
    await _refused(env, receiver, path, 403, "peer_not_allowed")
    assert machine.quiet


async def test_a_link_alone_gives_no_access(env: Env, machine: Machine) -> None:
    sender, receiver = await _open(env, machine, peers=False)
    await _refused(env, sender, f"/apis/{receiver.id}/data/x", 403, "port_closed")
    await _refused(env, sender, f"/apis/{receiver.id}/none/x", 404, "port_not_found")
    body = {"port": machine.port, "mode": "ui"}
    status, _ = await env.call(receiver.id, "PUT", "/ports/page", body)
    assert status == 201
    await _refused(env, sender, f"/apis/{receiver.id}/page/x", 404, "port_not_found")
    assert machine.quiet
    assert await env.db("SELECT id FROM machine_api_calls") == []


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ("link", 403, "peer_not_allowed"),
        ("receiver_off", 409, "peer_off"),
        ("held", 503, "machine_busy"),
        ("port", 404, "port_not_found"),
    ],
)
async def test_each_change_stops_the_next_call(
    env: Env, machine: Machine, change: str, status: int, code: str
) -> None:
    sender, receiver = await _open(env, machine)
    path = f"/apis/{receiver.id}/data/x"
    assert (await env.call(sender.id, "GET", path))[0] == 200
    before = machine.connections
    await _change(env, sender, receiver, change)
    await _refused(env, sender, path, status, code)
    assert machine.connections == before
    listed = (await env.call(sender.id, "GET", "/apis"))[1]["apis"]
    assert len(listed) == (1 if change == "held" else 0)


async def _change(env: Env, sender: Agent, receiver: Agent, change: str) -> None:
    if change == "link":
        await _peers(env, receiver, accept_from=[])
    elif change == "receiver_off":
        await env.h.agents.set_enabled(receiver.id, False)
    elif change == "held":
        now = datetime.now(UTC).isoformat()
        await env.db("INSERT INTO machine_holds VALUES (?, ?)", receiver.id, now)
    else:
        assert (await env.call(receiver.id, "DELETE", "/ports/data"))[0] == 204
    del sender


@pytest.mark.parametrize(
    "tail",
    [
        "/v1/../secret",
        "/v1/%2e%2e/secret",
        "/v1/%2E./secret",
        "/v1/x%2f..%2f..%2fsecret",
        "/v1/x%2Fy",
        "/v1//x",
        "//v1/x",
        "/v1/x\\..\\y",
        "/v1/x%5c..%5cy",
        "/v1/./x",
        "/v10/x",
        "/secret",
        "/",
        "/http://127.0.0.1:3180/v1/x",
        "/http:%2f%2fexample.com/v1",
    ],
)
async def test_a_path_outside_the_declared_path_reaches_nothing(
    env: Env, machine: Machine, tail: str
) -> None:
    sender, receiver = await _open(env, machine, path="/v1")
    status, found = await _line(env, sender, f"/apis/{receiver.id}/data{tail}")
    assert (status, found["error"]["code"]) == (400, "bad_request"), found
    assert machine.quiet


async def test_an_absolute_url_reaches_only_the_port(
    env: Env, machine: Machine
) -> None:
    """The host of an absolute request target has no effect."""
    sender, receiver = await _open(env, machine, path="/v1")
    target = f"http://example.com/apis/{receiver.id}/data/v1/x"
    status, _ = await _line(env, sender, target)
    assert (status, machine.heads[0].split("\r\n")[0]) == (200, "GET /v1/x HTTP/1.1")
    status, found = await _line(env, sender, f"http://example.com/{receiver.id}/v1")
    assert (status, found["error"]["code"]) == (404, "not_supported")
    assert machine.connections == 1


async def test_no_websocket_and_no_other_method(env: Env, machine: Machine) -> None:
    sender, receiver = await _open(env, machine)
    path = f"/apis/{receiver.id}/data/x"
    headers = {"Upgrade": "websocket", "Connection": "Upgrade"}
    status, found = await env.call(sender.id, "GET", path, headers=headers)
    assert (status, found["error"]["code"]) == (404, "not_supported")
    status, found = await env.call(sender.id, "OPTIONS", path)
    assert (status, found["error"]["code"]) == (404, "not_supported")
    assert machine.quiet


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("Content-Length: 2\r\n\r\na", b"b"),
        # A body that comes slowly can also be empty.
        ("Transfer-Encoding: chunked\r\n\r\n", b"0\r\n\r\n"),
    ],
)
async def test_a_link_that_ends_while_the_body_comes(
    env: Env, machine: Machine, start: str, end: bytes
) -> None:
    sender, receiver = await _open(env, machine)
    text = (
        f"POST /apis/{receiver.id}/data/x HTTP/1.1\r\nHost: x\r\n"
        f"Connection: close\r\n{start}"
    )
    async with _raw(env, sender, text) as (reader, writer):
        await writer.drain()
        await wait_until(lambda: bool(_apis(env).gate._open))
        await _peers(env, receiver, accept_from=[])
        writer.write(end)
        found = await asyncio.wait_for(reader.read(), 20)
    assert found.startswith(b"HTTP/1.1 403 ")
    assert b"peer_not_allowed" in found
    assert machine.quiet


# ------------------------------------------------------------- the faults


async def test_a_body_above_the_limit(
    env: Env, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(apis, "MAX_BODY", 1024 * 1024)
    sender, receiver = await _open(env, machine)
    status, found = await env.call(
        sender.id, "POST", f"/apis/{receiver.id}/data/x", data=b"x" * 1024 * 1025
    )
    assert (status, found["error"]["code"]) == (413, "too_large")
    assert machine.quiet


async def test_the_fault_of_the_port_has_its_code(
    env: Env, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender, receiver = await _open(env, machine)
    path = f"/apis/{receiver.id}/data/x"
    # ``_open`` changed the definition of the receiver. The app then saves a
    # version of its machine in the background: a write of the test setup.
    name = machine_name(env.machine._machines().config, receiver.id)
    step = env.machine._agent_lock(receiver.id)
    await wait_until(lambda: bool(env.fake.snaps.get(name)) and not step.locked())

    async def close(_: str, writer: asyncio.StreamWriter) -> None:
        writer.close()

    async def wait(_: str, writer: asyncio.StreamWriter) -> None:
        # No answer at all: only the limit of the app can end the call.
        await asyncio.Event().wait()

    machine.script = close
    await _refused(env, sender, path, 502, "port_down")
    machine.script = wait
    monkeypatch.setattr(port_proxy, "READ_SECONDS", 0.2)
    await _refused(env, sender, path, 504, "port_timeout")
    starts = len(env.fake.writes())
    env.fake.close_forwarders()
    await _refused(env, sender, path, 503, "machine_busy")
    # A call starts no machine.
    assert len(env.fake.writes()) == starts


async def test_an_error_of_the_peer_is_not_a_refusal(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine)
    machine.answer = _answer(b'{"error": {"code": "peer_off"}}', status=403)
    text = f"GET /apis/{receiver.id}/data/x HTTP/1.1\r\nHost: x\r\nConnection: close"
    async with _raw(env, sender, text + "\r\n\r\n") as (reader, _):
        theirs = await asyncio.wait_for(reader.read(), 20)
    await _peers(env, receiver, accept_from=[])
    async with _raw(env, sender, text + "\r\n\r\n") as (reader, _):
        ours = await asyncio.wait_for(reader.read(), 20)
    assert theirs.startswith(b"HTTP/1.1 403 ")
    assert ours.startswith(b"HTTP/1.1 403 ")
    assert b"Hagent-Peer: " in theirs
    assert b"Hagent-Peer" not in ours


# ------------------------------------------------------------- the limits


async def test_the_rate_of_a_pair(
    env: Env, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(apis, "MAX_CALLS", 2)
    sender, receiver = await _open(env, machine)
    path = f"/apis/{receiver.id}/data/x"
    for _ in range(2):
        assert (await env.call(sender.id, "GET", path))[0] == 200
    found = await _refused(env, sender, path, 429, "rate_limited")
    assert found["retry_after"] == 60
    assert machine.connections == 2
    assert not _apis(env)._rate((sender.id, receiver.id))
    assert _apis(env)._rate(("another", receiver.id))


async def test_a_caller_cannot_take_each_place_of_the_port(
    env: Env, machine: Machine
) -> None:
    """The operator and another peer still reach the port."""
    sender, receiver = await _open(env, machine)
    other = await env.machine_agent(name="Other", peers={"send_to": [receiver.id]})
    await _peers(env, receiver, accept_from=[sender.id, other.id])
    go = asyncio.Event()

    async def wait(_: str, writer: asyncio.StreamWriter) -> None:
        await go.wait()
        writer.write(_answer())

    machine.script = wait
    path = f"/apis/{receiver.id}/data/x"
    calls = [
        asyncio.create_task(env.call(sender.id, "GET", path))
        for _ in range(apis.MAX_OPEN)
    ]
    try:
        await wait_until(lambda: machine.connections == apis.MAX_OPEN)
        await _refused(env, sender, path, 429, "rate_limited")
        assert machine.connections == apis.MAX_OPEN
        calls.append(asyncio.create_task(env.call(other.id, "GET", path)))
        await wait_until(lambda: machine.connections == apis.MAX_OPEN + 1)
        assert env.machine.origins is not None
        assert env.machine.origins.gate._open == {}
    finally:
        go.set()
    assert [status for status, _ in await asyncio.gather(*calls)] == [200] * len(calls)
    await wait_until(lambda: _apis(env).gate._open == {})


async def test_a_loop_of_two_agents_ends(env: Env, machine: Machine) -> None:
    """The code of each agent calls the other one before it answers."""
    sender, receiver = await _open(env, machine)
    await _peers(env, sender, accept_from=[receiver.id])
    await _peers(env, receiver, send_to=[sender.id])
    await _declare(env, sender, machine.port, peers=True)
    found = []

    async def again(head: str, writer: asyncio.StreamWriter) -> None:
        caller = next(
            line.split(": ")[1]
            for line in head.split("\r\n")
            if line.lower().startswith("hagent-sender: ")
        )
        me = receiver.id if caller == sender.id else sender.id
        status, _ = await env.call(me, "GET", f"/apis/{caller}/data/x")
        found.append(status)
        writer.write(_answer(status=status))

    machine.script = again
    status, _ = await env.call(sender.id, "GET", f"/apis/{receiver.id}/data/x")
    assert status == 429
    assert machine.connections == 2 * apis.MAX_OPEN
    assert set(found) == {429}


# --------------------------------------------------------- the open answer


async def _events(_: str, writer: asyncio.StreamWriter) -> None:
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n8\r\ndata: 1\n\r\n"
    )
    await writer.drain()
    await asyncio.sleep(30)


async def test_a_stream_passes_as_it_comes_and_ends_with_the_link(
    env: Env, machine: Machine
) -> None:
    _apis(env).check_seconds = 0.1
    sender, receiver = await _open(env, machine)
    machine.script = _events
    text = f"GET /apis/{receiver.id}/data/x HTTP/1.1\r\nHost: x\r\n\r\n"
    async with _raw(env, sender, text) as (reader, _):
        first = await asyncio.wait_for(reader.readuntil(b"data: 1\n\r\n"), 20)
        assert first.startswith(b"HTTP/1.1 200 ")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reader.read(3), 0.5)
        await _peers(env, receiver, accept_from=[])
        rest = await asyncio.wait_for(reader.read(), 20)
    # No end chunk: the caller sees that the answer is not whole.
    assert b"0\r\n\r\n" not in rest
    rows = await _rows(env)
    assert [(r["status"], r["code"]) for r in rows] == [(200, "peer_not_allowed")]


async def test_a_call_with_no_answer_yet_ends_with_the_link(
    env: Env, machine: Machine
) -> None:
    _apis(env).check_seconds = 0.1
    sender, receiver = await _open(env, machine)

    async def wait(_: str, writer: asyncio.StreamWriter) -> None:
        await _peers(env, receiver, accept_from=[])
        await asyncio.sleep(30)

    machine.script = wait
    path = f"/apis/{receiver.id}/data/x"
    await _refused(env, sender, path, 403, "peer_not_allowed")


async def test_a_caller_that_is_gone_frees_its_place(
    env: Env, machine: Machine
) -> None:
    _apis(env).check_seconds = 0.1
    sender, receiver = await _open(env, machine)

    async def wait(_: str, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)

    machine.script = wait
    text = f"GET /apis/{receiver.id}/data/x HTTP/1.1\r\nHost: x\r\n\r\n"
    async with _raw(env, sender, text):
        await wait_until(lambda: machine.connections == 1)
    await wait_until(lambda: _apis(env).gate._open == {})
    (row,) = await _rows(env)
    assert row["code"] == "caller_gone"


# --------------------------------------------------------------- the list


async def test_the_list_has_only_the_ports_that_the_agent_can_call(
    env: Env, machine: Machine
) -> None:
    sender, receiver = await _open(env, machine, path="/v1")
    body = {"port": machine.port, "mode": "api"}
    assert (await env.call(receiver.id, "PUT", "/ports/shut", body))[0] == 201
    status, found = await env.call(sender.id, "GET", "/apis")
    assert (status, found["apis"]) == (
        200,
        [
            {
                "agent_id": receiver.id,
                "agent_name": "Receiver",
                "port": "data",
                "title": None,
                "path": "/v1",
                "url": f"http://127.0.0.1:3180/apis/{receiver.id}/data/v1",
            }
        ],
    )
    assert (await env.call(receiver.id, "GET", "/apis"))[1] == {"apis": []}


# ------------------------------------------------------------- the record


async def _rows(env: Env) -> list[Any]:
    """The call rows, after each open call has its end."""
    for _ in polls():
        rows = await env.db("SELECT * FROM machine_api_calls ORDER BY at")
        task = env.machine.traffic._task if env.machine.traffic else None
        if rows and all(r["status"] for r in rows) and (task is None or task.done()):
            return rows
        await asyncio.sleep(0.02)
    pytest.fail("a call has no end")


async def test_the_traffic_shows_the_call_with_its_bodies(
    box: Box, machine: Machine
) -> None:
    env = box.env
    sender, receiver = await _open(env, machine)
    # It looks like an A2A message, but it is none.
    body = b'{"message": {"parts": [{"text": "x"}]}}'
    machine.answer = _answer(b'{"t": 18}', "Content-Type: application/json", status=404)
    path = f"/apis/{receiver.id}/data/a%20b?q=1"
    await env.call(
        sender.id,
        "POST",
        path,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    await _rows(env)
    (item,) = (await box.thread(sender, receiver))["items"]
    api = item["api"]
    assert api.pop("duration_ms") >= 0
    assert api == {"port": "data", "method": "POST", "path": "/a b", "query": "q=1"}
    assert (item["direction"], item["state"], item["status"]) == ("out", "failed", 404)
    assert (await box.raw(sender, receiver, item["request"]))["body"] == body.decode()
    assert (await box.raw(receiver, sender, item["answer"]))["body"] == '{"t": 18}'
    assert (item["request"]["parsed"], item["request"]["parts"]) == (False, [])
    (peer,) = (await box.get(f"/api/agents/{receiver.id}/machine/traffic"))["items"]
    assert (peer["agent_id"], peer["count"], peer["api_count"]) == (sender.id, 0, 1)


async def test_the_pages_hold_calls_of_the_same_time_once(
    box: Box, machine: Machine
) -> None:
    sender, receiver = await _open(box.env, machine)
    at = datetime.now(UTC).isoformat()
    for n in range(5):
        await box.env.db(
            "INSERT INTO machine_api_calls VALUES (?, ?, ?, 'data', ?, 'GET', '/',"
            " NULL, 200, NULL, 1, 0)",
            f"{n}",
            receiver.id,
            sender.id,
            at,
        )
    seen, cursor = [], ""
    while True:
        page = await box.thread(sender, receiver, f"?limit=2{cursor}")
        seen += [i["ref"] for i in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = f"&before={page['next_cursor'].replace('+', '%2B')}"
    assert seen == [f"api:{n}" for n in (4, 3, 2, 1, 0)]


async def test_no_secret_of_the_address_or_a_form_is_stored(
    box: Box, machine: Machine
) -> None:
    sender, receiver = await _open(box.env, machine)
    box.secrets.append("top secret+value/1")
    # Each character as an escape: no fixed list of forms has it.
    odd = "".join(f"%{b:02x}" for b in SECRET.encode())
    for secret in (odd, "top+secret%2Bvalue/1"):
        text = (
            f"POST /apis/{receiver.id}/data/{odd}?k={secret} HTTP/1.1\r\nHost: x\r\n"
            "Content-Type: application/x-www-form-urlencoded\r\nConnection: close\r\n"
            f"Content-Length: {len(secret) + 2}\r\n\r\nk={secret}"
        )
        async with _raw(box.env, sender, text) as (reader, _):
            got = await asyncio.wait_for(reader.read(), 20)
        assert got.startswith(b"HTTP/1.1 200 "), got
    rows = await _rows(box.env)
    assert [r["path"] for r in rows] == ["/[redacted]"] * 2
    assert [r["query"] for r in rows] == ["k=[redacted]"] * 2
    bodies = await box.env.db(
        "SELECT body FROM machine_call_bodies WHERE side = 'request'"
    )
    assert [r[0] for r in bodies] == ["k=[redacted]"] * 2


def test_both_readings_of_a_plus_are_clean() -> None:
    found = forms(["one+secret", "two secret"])
    assert "secret" not in plain_url_text("a=one+secret&b=two+secret", found)
    assert plain_url_text("a=1+2", found) == "a=1+2"


async def test_a_fault_of_the_record_does_not_fail_the_call(
    box: Box, machine: Machine
) -> None:
    class Broken:
        async def run(self, _: Any) -> Any:
            raise RuntimeError

    sender, receiver = await _open(box.env, machine)
    box.traffic._db = Broken()  # type: ignore[assignment]
    path = f"/apis/{receiver.id}/data/x"
    assert (await box.env.call(sender.id, "GET", path)) == (200, "ok")


async def test_a_slow_record_does_not_slow_the_call(box: Box, machine: Machine) -> None:
    go = asyncio.Event()

    class Slow:
        async def run(self, _: Any) -> Any:
            await go.wait()

    sender, receiver = await _open(box.env, machine)
    box.traffic._db = Slow()  # type: ignore[assignment]
    path = f"/apis/{receiver.id}/data/x"
    try:
        for _ in range(3):
            found = await asyncio.wait_for(box.env.call(sender.id, "GET", path), 10)
            assert found == (200, "ok")
    finally:
        go.set()


async def test_only_the_start_of_an_endless_answer_is_stored(
    box: Box, machine: Machine
) -> None:
    sender, receiver = await _open(box.env, machine)
    machine.answer = _answer(b"x" * 2 * 1024 * 1024)
    path = f"/apis/{receiver.id}/data/x"
    status, found = await box.env.call(sender.id, "GET", path)
    assert (status, len(found)) == (200, 2 * 1024 * 1024)
    await _rows(box.env)
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["answer"]["cut"], item["answer"]["size"]) == (True, 2 * 1024 * 1024)
    raw = await box.raw(sender, receiver, item["answer"])
    assert len(raw["body"]) == 64 * 1024


def _call(n: int, agent_id: str = "r") -> ApiCall:
    at = datetime.fromtimestamp(n, UTC).isoformat()
    return ApiCall(f"c{n}", agent_id, "s", "data", at, "GET", "/", "")


def _end(found: Traffic, call: ApiCall, body: bytes | None) -> None:
    raw = None if body is None else Raw(body, len(body))
    found.api_end(call, status=200, code=None, duration_ms=1, request=raw, answer=None)


async def test_the_bodies_of_one_agent_have_a_total(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest go first: the API calls, then the messages."""
    monkeypatch.setattr(traffic, "MAX_AGENT_BYTES", 100)
    monkeypatch.setattr(traffic, "KEEP_PART", 1.0)
    found = Traffic(env.h.db)
    found.put("call:1", "request", "r", "s", Raw(b"m" * 40, 40))
    for n in range(4):
        _end(found, _call(n), b"x" * 20)
    _end(found, _call(9, "other"), b"x" * 90)
    await found.close()

    async def refs() -> list[str]:
        rows = await env.db("SELECT ref FROM machine_call_bodies ORDER BY id")
        return [r[0] for r in rows]

    assert await refs() == ["call:1", "api:c1", "api:c2", "api:c3", "api:c9"]
    # The calls stay in the list, with no body.
    assert len(await env.db("SELECT id FROM machine_api_calls")) == 5
    # With no body of a call left, the oldest message goes.
    found = Traffic(env.h.db)
    found.put("call:2", "request", "r", "s", Raw(b"m" * 80, 80))
    await found.close()
    assert await refs() == ["api:c9", "call:2"]


async def test_the_queries_count_in_the_total(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call with no body still stores its query."""
    monkeypatch.setattr(traffic, "MAX_AGENT_BYTES", 100)
    monkeypatch.setattr(traffic, "KEEP_PART", 1.0)
    found = Traffic(env.h.db)
    found.put("call:1", "request", "r", "s", Raw(b"m" * 40, 40))
    for n in range(4):
        _end(found, replace(_call(n), query="q" * 25), None)
    await found.close()
    rows = await env.db("SELECT query, stored FROM machine_api_calls ORDER BY at")
    assert [tuple(r) for r in rows] == [(None, 0)] * 2 + [("q" * 25, 25)] * 2
    assert len(await env.db("SELECT id FROM machine_call_bodies")) == 1


async def test_an_agent_keeps_a_bounded_number_of_calls(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traffic, "MAX_AGENT_CALLS", 3)
    monkeypatch.setattr(traffic, "KEEP_PART", 1.0)
    found = Traffic(env.h.db)
    for n in range(5):
        found.api_open(_call(n))
        _end(found, _call(n), b"x")
    await found.close()
    rows = await env.db("SELECT id FROM machine_api_calls ORDER BY at")
    assert [r[0] for r in rows] == ["c2", "c3", "c4"]
    rows = await env.db("SELECT ref FROM machine_call_bodies ORDER BY id")
    assert [r[0] for r in rows] == ["api:c2", "api:c3", "api:c4"]


async def test_calls_with_no_body_count_as_waiting(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traffic, "MAX_WAITING", 2 * traffic.ITEM_BYTES)
    found = Traffic(env.h.db)
    _end(found, _call(0), b"x" * 5000)
    for n in range(1, 5):
        _end(found, _call(n), None)
    await found.close()
    rows = await env.db("SELECT id, status FROM machine_api_calls ORDER BY at")
    # The first one keeps its status and loses its body.
    assert [tuple(r) for r in rows] == [("c0", 200), ("c1", 200)]
    assert await env.db("SELECT ref FROM machine_call_bodies") == []
    assert found._waiting == 0


async def test_a_call_that_the_app_left_open_ends_at_the_next_start(env: Env) -> None:
    found = Traffic(env.h.db)
    found.api_open(_call(0))
    await found.close()
    await Traffic(env.h.db).start()
    (row,) = await env.db("SELECT status, code FROM machine_api_calls")
    assert tuple(row) == (502, "app_restart")


async def test_the_sum_of_the_bodies_reads_no_body(env: Env) -> None:
    for table in ("machine_call_bodies", "machine_api_calls"):
        rows = await env.db(
            f"EXPLAIN QUERY PLAN SELECT SUM(stored) FROM {table} WHERE agent_id = ?",  # noqa: S608
            "r",
        )
        assert f"COVERING INDEX {table}_stored" in rows[0]["detail"]


# ---------------------------------------------------------- the migration


def test_the_migration_closes_each_port_and_counts_each_body(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, 20261225054353))
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO machine_ports (agent_id, name, mode, port, path, created_at,"
        " updated_at) VALUES ('a', 'data', 'api', 8080, '/', 't', 't')"
    )
    conn.execute(
        "INSERT INTO machine_call_bodies (ref, side, agent_id, sender_id, at, size,"
        " cut, ended, summary, body)"
        " VALUES ('call:1', 'request', 'a', 'b', 't', 3, 0, 'whole', 'xy', 'é')"
    )
    old = [tuple(r) for r in conn.execute("SELECT * FROM machine_call_bodies")]
    conn.commit()
    migrate(conn)
    assert conn.execute("SELECT peers FROM machine_ports").fetchone()[0] == 0
    (row,) = conn.execute("SELECT * FROM machine_call_bodies").fetchall()
    assert tuple(row)[:-1] == old[0]
    assert row["stored"] == 4
    conn.close()


async def test_the_app_stop_writes_the_records_with_an_open_ha_websocket(
    env: Env, machine: Machine
) -> None:
    """TASK-292.31: the channel closes before the records are written. So a
    connection that holds the close would take the time of the records."""
    channel = env.machine.channel
    assert channel is not None
    # This machine component has no tools, so its channel would serve no HA.
    channel._services = replace(channel._services, ha=env.machine.ha)
    sender, receiver = await _open(env, machine)
    asked = asyncio.Event()

    async def wait(_head: str, _writer: asyncio.StreamWriter) -> None:
        asked.set()
        await asyncio.Event().wait()

    machine.script = wait
    connector = aiohttp.UnixConnector(path=str(env.sock(sender.id)))
    base = "http://127.0.0.1:3180"
    app = App(env.ctx.config, [])
    app._started = [env.machine]
    async with aiohttp.ClientSession(connector=connector) as session:
        ws = await session.ws_connect(f"{base}/ha/api/websocket")
        assert (await ws.receive_json())["type"] == "auth_required"
        await ws.send_json({"type": "auth", "access_token": "x"})
        assert (await ws.receive_json())["type"] == "auth_ok"
        call = asyncio.create_task(
            session.get(f"{base}/apis/{receiver.id}/data/slow?a=1")
        )
        await asyncio.wait_for(asked.wait(), WAIT_SECONDS)
        await app.stop()
        with pytest.raises(aiohttp.ClientError):
            await call
        await ws.close()
    (row,) = await env.db("SELECT path, query, status, code FROM machine_api_calls")
    assert tuple(row) == ("/slow", "a=1", 502, "app_restart")
    # The stop ran to its end.
    assert env.machine.origins is None
