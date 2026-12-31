"""Calls to the ``api`` port of a peer (TASK-268.4, design-machine section
5.15).

``Machine`` is a raw TCP server that stands in for the machine of the receiver.
It counts each connection and each byte. So a refusal test proves that nothing
reaches the machine, and not only that no request parses there.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.machine import apis, port_proxy
from hagent_app.machine.apis import PeerApis
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.ports import PortError, parse
from helpers.wait import polls, wait_until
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


# --------------------------------------------------------------- the call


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
        ("http://127.0.0.1:{port}/v1/y?a=1", "/v1/y?a=1"),
        ("z", "/v1/z"),
        ("/ha/api/services/lock/unlock", None),
        ("/v1/%2e%2e/ha", None),
        ("//127.0.0.1:3180/self", None),
        ("https://example.com/v1/x", None),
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
        "/v1/x%2f..%2f..%2fsecret",
        "/v1//x",
        "/v1/x\\..\\y",
        "/v10/x",
        "/http://127.0.0.1:3180/v1/x",
    ],
)
async def test_a_path_outside_the_declared_path_reaches_nothing(
    env: Env, machine: Machine, tail: str
) -> None:
    sender, receiver = await _open(env, machine, path="/v1")
    status, found = await _line(env, sender, f"/apis/{receiver.id}/data{tail}")
    assert (status, found["error"]["code"]) == (400, "bad_request"), found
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


# --------------------------------------------------------------- the list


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


# ---------------------------------------------------------- the migration
