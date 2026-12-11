"""TASK-210.39: the egress proxy. The client of each test is the hostile
machine: it can send any bytes to its socket.

No test needs DNS or a network: ``Web`` is the resolver, and it sends each
connection to a local server. It keeps the address that the proxy asked for.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.common.egress_hosts import IPAddress, IPNetwork
from hagent_app.machine import egress, egress_log
from hagent_app.machine.egress import Egress, EgressLimits, HostNetworks, Stream
from hagent_app.machine.egress_http import read_head
from hagent_app.machine.egress_log import Recorder, Row
from helpers.fake_incus import short_dir
from helpers.tools import Harness, harness
from helpers.wait import HANG_SECONDS, wait_until

PUBLIC = "8.8.8.8"
OTHER = "8.8.4.4"
HOST_NETWORK = ip_network("2600:1:2:3::/64")
CONNECTED = b"HTTP/1.1 200 Connection established\r\n\r\n"

type Serve = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@dataclass
class Web:
    """The resolver, the connector and the one server of all hosts."""

    names: dict[str, list[str]] = field(default_factory=dict)
    lookups: list[str] = field(default_factory=list)
    connects: list[tuple[str, int]] = field(default_factory=list)
    # The addresses that do not answer.
    down: set[str] = field(default_factory=set)
    # A lookup of the name waits for the event.
    slow: dict[str, threading.Event] = field(default_factory=dict)
    # Each connect waits for the event.
    gate: asyncio.Event | None = None
    serve: Serve | None = None
    # The heads and the bytes that reached the server.
    heads: list[bytes] = field(default_factory=list)
    port: int = 0

    def lookup(self, name: str) -> Collection[IPAddress]:
        self.lookups.append(name)
        if name in self.slow:
            self.slow[name].wait(HANG_SECONDS)
        if name not in self.names:
            raise OSError
        return [ip_address(a) for a in self.names[name]]

    async def connect(self, address: IPAddress, port: int, head: int) -> Stream:
        self.connects.append((str(address), port))
        if self.gate is not None:
            await self.gate.wait()
        if str(address) in self.down:
            raise ConnectionRefusedError
        return await egress.connect(ip_address("127.0.0.1"), self.port, head)

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await (self.serve or self._echo)(reader, writer)
        except OSError:
            pass
        finally:
            writer.close()

    @staticmethod
    async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()

    def answer(self, data: bytes) -> None:
        """Answer each plain request with ``data``, then close."""

        async def serve(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            head = await read_head(reader)
            assert head is not None
            self.heads.append(head)
            writer.write(data)
            await writer.drain()

        self.serve = serve


@dataclass
class Rig:
    h: Harness
    web: Web
    egress: Egress
    folder: Path
    day: list[str]

    def path(self, agent: Agent) -> Path:
        return self.folder / f"{agent.id}.sock"

    async def agent(self, *hosts: str) -> Agent:
        agent = await self.h.agent(kind="machine", machine={"egress": list(hosts)})
        await self.egress.open(agent.id, self.path(agent), None)
        return agent

    async def allow(self, agent: Agent, *hosts: str) -> None:
        """Change the list as the operator does."""
        now = await self.h.agents.get(agent.id)
        data = now.definition.to_data()
        data["machine"]["egress"] = list(hosts)
        await self.h.agents.update(
            agent.id, AgentDefinition.from_json(json.dumps(data))
        )
        await self.egress.apply(agent.id)

    async def open(self, agent: Agent, data: bytes = b"") -> Stream:
        reader, writer = await asyncio.open_unix_connection(self.path(agent))
        writer.write(data)
        await writer.drain()
        return reader, writer

    async def ask(self, agent: Agent, data: bytes) -> bytes:
        """Send ``data`` and return all bytes up to the end."""
        reader, writer = await self.open(agent, data)
        try:
            return await reader.read()
        except ConnectionResetError:
            return b""
        finally:
            writer.close()

    async def tunnel(self, agent: Agent, target: str) -> Stream:
        """An open tunnel, with a first echo."""
        stream = await self.open(agent, _connect(target))
        assert await stream[0].readexactly(len(CONNECTED)) == CONNECTED
        stream[1].write(b"ping")
        assert await stream[0].readexactly(4) == b"ping"
        return stream

    async def records(self, agent: Agent) -> list[dict[str, Any]]:
        """The records, oldest first."""
        await self.egress.flush()
        rows = await self.h.db.run(lambda c: egress_log.records(c, agent.id, 500))
        return rows[::-1]

    async def results(self, agent: Agent) -> list[tuple[str, str | None, int | None]]:
        return [(r["result"], r["host"], r["port"]) for r in await self.records(agent)]


async def _networks() -> Collection[IPNetwork]:
    return [HOST_NETWORK]


@asynccontextmanager
async def _rig(tmp_path: Path, **limits: Any) -> AsyncIterator[Rig]:
    async with short_dir() as folder, harness(tmp_path) as h:
        web = Web(names={"a.example": [PUBLIC], "b.example": [PUBLIC]})
        server = await asyncio.start_server(web.handle, "127.0.0.1", 0)
        web.port = server.sockets[0].getsockname()[1]
        day = ["2026-12-11"]
        proxy = Egress(
            h.db,
            _networks,
            lambda: day[0],
            EgressLimits(**limits),
            lookup=web.lookup,
            connect=web.connect,
        )
        try:
            yield Rig(h, web, proxy, folder, day)
        finally:
            for event in web.slow.values():
                event.set()
            await proxy.close_all()
            server.close()


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    async with _rig(tmp_path) as found:
        yield found


def _connect(target: str) -> bytes:
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()


def _get(host: str, path: str = "/", *headers: str, method: str = "GET") -> bytes:
    lines = [f"{method} http://{host}{path} HTTP/1.1", f"Host: {host}", *headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"


async def _answer(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """The status and the body of one answer with a length."""
    head = await read_head(reader)
    assert head is not None
    lines = head.lower().split(b"\r\n")
    length = next(int(x[16:]) for x in lines if x.startswith(b"content-length: "))
    return int(head.split(b" ")[1]), await reader.readexactly(length)


async def _ended(stream: Stream) -> bool:
    """The proxy closed the connection."""
    try:
        return await stream[0].read() == b""
    except ConnectionResetError:
        return True


# ------------------------------------------------------------------ the list


async def test_a_tunnel_to_a_listed_host(rig: Rig) -> None:
    agent = await rig.agent("a.example:443")
    reader, writer = await rig.tunnel(agent, "A.example.:443")
    # The client ends its half: the rest of the answer still comes.
    writer.write(b"last")
    writer.write_eof()
    assert await reader.read() == b"last"
    writer.close()
    assert rig.web.lookups == ["a.example"]
    assert rig.web.connects == [(PUBLIC, 443)]
    await wait_until(lambda: not rig.egress._sites[agent.id].tasks)
    [row] = await rig.records(agent)
    assert (row["result"], row["host"], row["port"]) == ("allowed", "a.example", 443)
    assert (row["sent"], row["received"], row["count"]) == (8, 8, 1)


@pytest.mark.parametrize(
    ("hosts", "target"),
    [
        ((), "a.example:443"),
        (("a.example:443",), "b.example:443"),
        (("a.example:443",), "a.example:80"),
        (("*.a.example:443",), "a.example:443"),
        (("a.example:443",), f"{PUBLIC}:443"),
        (("a.example:443",), "127.0.0.1:443"),
        (("a.example:443",), "[::1]:443"),
    ],
)
async def test_a_host_that_is_not_listed(
    rig: Rig, hosts: tuple[str, ...], target: str
) -> None:
    """The refusal comes before the resolver: a name can carry data to a name
    server of somebody else."""
    agent = await rig.agent(*hosts)
    answer = await rig.ask(agent, _connect(target))
    assert answer.startswith(b"HTTP/1.1 403 ")
    assert answer.endswith(f"egress_denied: {target.rpartition(':')[0]}\n".encode())
    assert (rig.web.lookups, rig.web.connects) == ([], [])
    assert (await rig.results(agent))[0][0] == "not_listed"


async def test_the_socket_names_the_agent(rig: Rig) -> None:
    """AC #5: no header and no name in a request makes the machine another
    agent."""
    rich = await rig.agent("a.example:443", "a.example:80")
    poor = await rig.agent()
    claim = (
        f"X-Hagent-Agent: {rich.id}\r\nAuthorization: Bearer {rich.id}\r\n"
        f"Proxy-Authorization: Basic {rich.id}\r\nForwarded: for={rich.id}\r\n\r\n"
    ).encode()
    for data in (_connect("a.example:443"), _get("a.example")):
        answer = await rig.ask(poor, data[:-2] + claim)
        assert answer.startswith(b"HTTP/1.1 403 ")
    assert rig.web.connects == []
    assert await rig.records(rich) == []
    (_, writer) = await rig.tunnel(rich, "a.example:443")
    writer.close()


async def test_an_agent_that_is_off_has_no_list(rig: Rig) -> None:
    agent = await rig.agent("a.example:443")
    await rig.h.agents.set_enabled(agent.id, False)
    assert b" 403 " in await rig.ask(agent, _connect("a.example:443"))


# ------------------------------------------------------------- the addresses


@pytest.mark.parametrize(
    "found",
    [
        ["10.0.0.1"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["100.64.0.1"],
        ["224.0.0.1"],
        ["0.0.0.0"],  # noqa: S104 - a refused address
        ["::1"],
        ["::ffff:8.8.8.8"],
        ["fe80::1"],
        ["64:ff9b::808:808"],
        # A global address of the sandbox host, and a neighbour of it.
        ["2600:1:2:3::1"],
        ["2600:1:2:3::99"],
        # One wrong address refuses the name.
        [PUBLIC, "10.0.0.1"],
        ["10.0.0.1", PUBLIC],
    ],
)
async def test_an_address_that_is_not_permitted(rig: Rig, found: list[str]) -> None:
    """AC #2."""
    rig.web.names["a.example"] = found
    agent = await rig.agent("a.example:443")
    answer = await rig.ask(agent, _connect("a.example:443"))
    assert answer.startswith(b"HTTP/1.1 403 ")
    assert rig.web.connects == []
    assert await rig.results(agent) == [("address", "a.example", 443)]


async def test_a_dns_change_does_not_help(rig: Rig) -> None:
    """AC #2: one request resolves one time and uses that address. The next
    request on the same connection resolves and checks again."""
    answers = [[PUBLIC], ["127.0.0.1"], [OTHER]]
    real = rig.web.lookup

    def lookup(name: str) -> Collection[IPAddress]:
        rig.web.names[name] = answers[len(rig.web.lookups)]
        return real(name)

    rig.egress._lookup = lookup
    rig.web.answer(OK)
    agent = await rig.agent("a.example:80")
    stream = await rig.open(agent, _get("a.example"))
    assert await _answer(stream[0]) == (200, b"ok")
    stream[1].write(_get("a.example"))
    status, _ = await _answer(stream[0])
    assert status == 403
    assert len(rig.web.lookups) == 2
    assert rig.web.connects == [(PUBLIC, 80)]
    stream[1].close()


async def test_an_ip_literal_in_the_list_opens_that_address(rig: Rig) -> None:
    agent = await rig.agent("10.0.0.1:443", "a.example:443", "a.example:80")
    (_, writer) = await rig.tunnel(agent, "10.0.0.1:443")
    writer.close()
    assert rig.web.lookups == []
    # A listed name may give the listed address, with the listed port only.
    rig.web.names["a.example"] = ["10.0.0.1"]
    (_, writer) = await rig.tunnel(agent, "a.example:443")
    writer.close()
    assert b" 403 " in await rig.ask(agent, _connect("a.example:80"))
    assert rig.web.connects == [("10.0.0.1", 443)] * 2


async def test_no_name_works_before_the_host_networks_are_known(rig: Rig) -> None:
    async def nothing() -> None:
        return None

    rig.egress._networks = nothing
    agent = await rig.agent("a.example:443")
    answer = await rig.ask(agent, _connect("a.example:443"))
    assert answer.startswith(b"HTTP/1.1 503 ")
    assert (rig.web.lookups, rig.web.connects) == ([], [])


async def test_the_host_networks_stay_after_an_error() -> None:
    now = [0.0]
    answers: list[list[IPNetwork] | Exception] = [
        OSError(),
        [HOST_NETWORK],
        OSError(),
        [ip_network("2600:9::/64")],
    ]

    async def read() -> Collection[IPNetwork]:
        found = answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    networks = HostNetworks(read, lambda: now[0])
    assert await networks() is None
    assert await networks() is None
    now[0] += HostNetworks.RETRY_SECONDS
    assert await networks() == [HOST_NETWORK]
    assert len(answers) == 2
    now[0] += HostNetworks.FRESH_SECONDS
    assert await networks() == [HOST_NETWORK]
    now[0] += HostNetworks.RETRY_SECONDS
    assert await networks() == [ip_network("2600:9::/64")]


async def test_the_proxy_tries_the_next_address(rig: Rig) -> None:
    rig.web.names["a.example"] = [PUBLIC, OTHER]
    rig.web.down = {PUBLIC}
    agent = await rig.agent("a.example:443")
    (_, writer) = await rig.tunnel(agent, "a.example:443")
    writer.close()
    assert rig.web.connects == [(PUBLIC, 443), (OTHER, 443)]
    rig.web.down.add(OTHER)
    assert b" 502 " in await rig.ask(agent, _connect("a.example:443"))
    del rig.web.names["a.example"]
    assert b" 502 " in await rig.ask(agent, _connect("a.example:443"))


# --------------------------------------------------------------- plain HTTP


async def test_each_request_of_a_connection_gets_its_own_check(rig: Rig) -> None:
    rig.web.answer(OK)
    agent = await rig.agent("a.example:80")
    # All requests come at once. The third one ends the connection.
    data = _get("a.example", "/1") + _get("a.example", "/2") + _get("b.example")
    reader, writer = await rig.open(agent, data + _get("a.example", "/4"))
    assert await _answer(reader) == (200, b"ok")
    assert await _answer(reader) == (200, b"ok")
    assert await _answer(reader) == (403, b"egress_denied: b.example\n")
    writer.close()
    assert [h.split(b" ")[1] for h in rig.web.heads] == [b"/1", b"/2"]
    assert len(rig.web.connects) == 2


async def test_a_second_request_cannot_hide_in_a_body(rig: Rig) -> None:
    """The server sees the length that the proxy saw, and nothing after it."""
    seen: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await read_head(reader)
        assert head is not None
        assert head.lower().count(b"content-length") == 1
        seen.append(await reader.readexactly(5))
        writer.write(OK)
        await writer.drain()
        seen.append(await reader.read())

    rig.web.serve = serve
    agent = await rig.agent("a.example:80")
    hidden = _get("b.example", "/hidden")
    first = _get("a.example", "/", "Content-Length: 5", method="POST")
    reader, writer = await rig.open(agent, first + b"hello" + hidden)
    assert await _answer(reader) == (200, b"ok")
    status, _ = await _answer(reader)
    assert status == 403
    writer.close()
    await wait_until(lambda: len(seen) == 2)
    assert seen == [b"hello", b""]


async def test_chunks_are_written_again(rig: Rig) -> None:
    seen: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await read_head(reader)
        seen.append(await reader.readuntil(b"0\r\n\r\n"))
        writer.write(OK)
        await writer.drain()

    rig.web.serve = serve
    agent = await rig.agent("a.example:80")
    head = _get("a.example", "/", "Transfer-Encoding: chunked", method="POST")
    body = b"003;x=1\r\nabc\r\n0\r\nContent-Length: 9\r\n\r\n"
    reader, writer = await rig.open(agent, head + body)
    assert await _answer(reader) == (200, b"ok")
    writer.close()
    assert seen == [b"3\r\nabc\r\n0\r\n\r\n"]


@pytest.mark.parametrize(
    "data",
    [
        _get("a.example").replace(b"Host: a.example", b"Host: b.example"),
        _get("a.example", "/", "Host: a.example"),
        _get("a.example", "/", "Content-Length: 1", "Content-Length: 1"),
        _get("a.example", "/", "Content-Length: 1", "Transfer-Encoding: chunked"),
        b"GET / HTTP/1.1\r\nHost: a.example\r\n\r\n",
        b"\x16\x03\x01\x02\x00\x01\x00\r\n\r\n",
        b"GET http://a.example/ HTTP/1.1\r\nX: " + b"a" * 40_000 + b"\r\n\r\n",
    ],
)
async def test_a_wrong_request_reaches_nobody(rig: Rig, data: bytes) -> None:
    agent = await rig.agent("a.example:80")
    answer = await rig.ask(agent, data)
    assert answer.startswith(b"HTTP/1.1 400 ")
    assert (rig.web.lookups, rig.web.connects) == ([], [])
    assert await rig.results(agent) == [("bad_request", None, None)]


@pytest.mark.parametrize(
    ("data", "answer", "body"),
    [
        # The end of the connection is the end of the body: the client gets
        # chunks, so it knows a full answer.
        (
            _get("a.example"),
            b"HTTP/1.0 200 OK\r\n\r\nabc",
            b"3\r\nabc\r\n0\r\n\r\n",
        ),
        (
            _get("a.example"),
            b"HTTP/1.1 103 Early\r\n\r\nHTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n1;a\r\nx\r\n0\r\n\r\n",
            b"1\r\nx\r\n0\r\n\r\n",
        ),
        (
            _get("a.example", method="HEAD"),
            b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n",
            b"",
        ),
        # An HTTP/1.0 client knows no chunks.
        (
            b"GET http://a.example/ HTTP/1.0\r\n\r\n",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\nx\r\n0\r\n\r\n",
            b"x",
        ),
    ],
)
async def test_the_end_of_an_answer(
    rig: Rig, data: bytes, answer: bytes, body: bytes
) -> None:
    rig.web.answer(answer)
    agent = await rig.agent("a.example:80")
    reader, writer = await rig.open(agent, data)
    writer.write_eof()
    head, _, rest = (await reader.read()).partition(b"\r\n\r\n")
    writer.close()
    assert head.startswith(b"HTTP/1.1 200 OK")
    assert rest == body


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nab",
        b"HTTP/1.1 101 Switching\r\n\r\n",
        b"SSH-2.0\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nX: " + b"a" * 40_000 + b"\r\n\r\n",
    ],
)
async def test_a_wrong_answer_gets_502(rig: Rig, answer: bytes) -> None:
    rig.web.answer(answer)
    agent = await rig.agent("a.example:80")
    assert (await rig.ask(agent, _get("a.example"))).startswith(b"HTTP/1.1 502 ")


async def test_a_cut_answer_does_not_look_complete(rig: Rig) -> None:
    rig.web.answer(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n")
    agent = await rig.agent("a.example:80")
    assert not (await rig.ask(agent, _get("a.example"))).endswith(b"0\r\n\r\n")


async def test_the_proxy_answers_100_continue_after_its_check(rig: Rig) -> None:
    agent = await rig.agent("a.example:80")
    headers = ("Content-Length: 5", "Expect: 100-continue")

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await read_head(reader)
        assert head is not None
        assert b"expect" not in head.lower()
        assert await reader.readexactly(5) == b"hello"
        writer.write(OK)
        await writer.drain()

    rig.web.serve = serve
    reader, writer = await rig.open(
        agent, _get("a.example", "/", *headers, method="PUT")
    )
    assert await read_head(reader) == b"HTTP/1.1 100 Continue"
    writer.write(b"hello")
    assert await _answer(reader) == (200, b"ok")
    writer.write(_get("b.example", "/", *headers, method="PUT"))
    status, _ = await _answer(reader)
    assert status == 403
    writer.close()


async def test_an_early_answer_ends_the_connection(rig: Rig) -> None:
    """The rest of the body must not become the next request."""
    rig.web.answer(OK)
    agent = await rig.agent("a.example:80")
    head = _get("a.example", "/", "Content-Length: 500", method="POST")
    reader, writer = await rig.open(agent, head)
    assert await _answer(reader) == (200, b"ok")
    writer.write(_get("a.example", "/second"))
    assert await _ended((reader, writer))
    assert len(rig.web.connects) == 1
    writer.close()


# ------------------------------------------------------- changes of the list


async def test_a_change_closes_the_connections_to_a_removed_host(rig: Rig) -> None:
    """AC #3: the proxy compares the targets, not the texts of the entries."""
    agent = await rig.agent("a.example:443", "*.b.example:443", "10.0.0.1:443")
    other = await rig.agent("a.example:443")
    rig.web.names["x.b.example"] = [PUBLIC]
    rig.web.names["y.b.example"] = ["10.0.0.1"]
    gone = await rig.tunnel(agent, "a.example:443")
    stays = await rig.tunnel(agent, "x.b.example:443")
    # Its address was permitted only through the literal.
    literal = await rig.tunnel(agent, "y.b.example:443")
    foreign = await rig.tunnel(other, "a.example:443")

    await rig.allow(agent, "x.b.example:443", "y.b.example:443", "c.example:443")
    assert await _ended(gone)
    assert await _ended(literal)
    for reader, writer in (stays, foreign):
        writer.write(b"more")
        assert await reader.readexactly(4) == b"more"
        writer.close()
    # New connections use the new list at once.
    assert b" 403 " in await rig.ask(agent, _connect("a.example:443"))
    rig.web.names["c.example"] = [PUBLIC]
    (_, writer) = await rig.tunnel(agent, "c.example:443")
    writer.close()
    for stream in (gone, literal):
        stream[1].close()
    closed = {h for r, h, _ in await rig.results(agent) if r == "closed"}
    assert closed == {"a.example", "y.b.example"}


async def test_a_change_during_the_connect(rig: Rig) -> None:
    """A request that read the old list does not get its connection."""
    rig.web.gate = asyncio.Event()
    agent = await rig.agent("a.example:443", "b.example:443")
    removed = await rig.open(agent, _connect("a.example:443"))
    kept = await rig.open(agent, _connect("b.example:443"))
    await wait_until(lambda: len(rig.web.connects) == 2)
    await rig.allow(agent, "b.example:443")
    rig.web.gate.set()
    assert CONNECTED not in await removed[0].read()
    assert await kept[0].readexactly(len(CONNECTED)) == CONNECTED
    for stream in (removed, kept):
        stream[1].close()


async def test_a_change_that_the_sweep_did_not_see(rig: Rig) -> None:
    """The second look after the connect finds a change on its own: here the
    address of the flow was not known when the app applied the change."""
    rig.web.gate = asyncio.Event()
    rig.web.names["a.example"] = ["10.0.0.1"]
    agent = await rig.agent("a.example:443", "10.0.0.1:443")
    stream = await rig.open(agent, _connect("a.example:443"))
    await wait_until(lambda: len(rig.web.connects) == 1)
    await rig.allow(agent, "a.example:443")
    rig.web.gate.set()
    assert (await stream[0].read()).startswith(b"HTTP/1.1 403 ")
    stream[1].close()


async def test_a_stop_closes_all_and_a_delete_closes_the_socket(rig: Rig) -> None:
    agent = await rig.agent("a.example:443")
    other = await rig.agent("a.example:443")
    streams = [await rig.tunnel(agent, "a.example:443") for _ in range(2)]
    foreign = await rig.tunnel(other, "a.example:443")
    # A connection with no request yet.
    streams.append(await rig.open(agent))
    await wait_until(lambda: len(rig.egress._sites[agent.id].tasks) == 3)
    rig.egress.cut(agent.id)
    for stream in streams:
        assert await _ended(stream)
        stream[1].close()
    # The socket stays for the next start.
    last = await rig.tunnel(agent, "a.example:443")
    await rig.egress.close(agent.id)
    assert await _ended(last)
    last[1].close()
    assert not rig.path(agent).exists()
    with pytest.raises(OSError):
        await rig.open(agent)
    foreign[1].write(b"more")
    assert await foreign[0].readexactly(4) == b"more"
    foreign[1].close()


# ---------------------------------------------------------------- the limits


async def test_the_limit_of_a_day(tmp_path: Path) -> None:
    """Both directions count, also in the middle of a tunnel, also after a
    restart of the app. A new budget day starts at 0."""
    async with _rig(tmp_path, day_bytes=100) as rig:
        agent = await rig.agent("a.example:443")
        stream = await rig.tunnel(agent, "a.example:443")
        stream[1].write(b"x" * 60)
        # The limit is no clean end of the answer.
        data = b""
        try:
            while part := await stream[0].read(1000):
                data += part
        except ConnectionResetError:
            pass
        assert len(data) < 60
        stream[1].close()
        assert b" 429 " in await rig.ask(agent, _connect("a.example:443"))
        assert len(rig.web.connects) == 1
        await rig.egress.close(agent.id)
        await rig.egress.open(agent.id, rig.path(agent), None)
        assert b" 429 " in await rig.ask(agent, _connect("a.example:443"))
        other = await rig.agent("a.example:443")
        (_, writer) = await rig.tunnel(other, "a.example:443")
        writer.close()
        rig.day[0] = "2026-12-12"
        (_, writer) = await rig.tunnel(agent, "a.example:443")
        writer.close()
        results = [r for r, _, _ in await rig.results(agent)]
        assert results.count("limit") == 3


async def test_the_limit_of_open_connections(tmp_path: Path) -> None:
    async with _rig(tmp_path, connections=2) as rig:
        agent = await rig.agent("a.example:443")
        other = await rig.agent("a.example:443")
        open_ones = [await rig.tunnel(agent, "a.example:443") for _ in range(2)]
        # The answers stay open until the client ends them.
        busy = [await rig.open(agent, _connect("a.example:443")) for _ in range(2)]
        for reader, _ in busy:
            assert (await _answer(reader))[0] == 429
        (_, writer) = await rig.tunnel(other, "a.example:443")
        writer.close()
        assert len(rig.web.connects) == 3
        for _, writer in (*open_ones, *busy):
            writer.close()
        await wait_until(lambda: not rig.egress._sites[agent.id].tasks)
        (_, writer) = await rig.tunnel(agent, "a.example:443")
        writer.close()


async def test_a_flood_of_connections_gets_no_answer(tmp_path: Path) -> None:
    async with _rig(tmp_path, connections=1, linger_seconds=HANG_SECONDS) as rig:
        agent = await rig.agent("a.example:443")
        first = await rig.tunnel(agent, "a.example:443")
        second = await rig.open(agent)
        assert (await _answer(second[0]))[0] == 429
        third = await rig.open(agent)
        assert await _ended(third)
        for _, writer in (first, second, third):
            writer.close()


@pytest.mark.parametrize("data", [b"", b"CONNECT a.example:443 HTTP/1.1\r\nHost:"])
async def test_a_slow_head_ends(tmp_path: Path, data: bytes) -> None:
    async with _rig(tmp_path, head_seconds=0.01) as rig:
        agent = await rig.agent("a.example:443")
        assert await rig.ask(agent, data) == b""


async def test_an_idle_connection_ends(tmp_path: Path) -> None:
    async with _rig(tmp_path, idle_seconds=0.01) as rig:
        agent = await rig.agent("a.example:443", "a.example:80")
        answer = await rig.ask(agent, _connect("a.example:443"))
        assert answer == CONNECTED

        async def silent(reader: asyncio.StreamReader, _: asyncio.StreamWriter) -> None:
            await reader.read()

        rig.web.serve = silent
        assert b" 504 " in await rig.ask(agent, _get("a.example"))


async def test_a_host_that_does_not_connect_in_time(tmp_path: Path) -> None:
    async with _rig(tmp_path, connect_seconds=0.01, addresses=2) as rig:
        rig.web.gate = asyncio.Event()
        rig.web.names["a.example"] = ["8.8.8.1", "8.8.8.2", "8.8.8.3"]
        agent = await rig.agent("a.example:443")
        assert b" 502 " in await rig.ask(agent, _connect("a.example:443"))
        assert len(rig.web.connects) == 2


async def test_a_slow_name_server_stops_one_agent_only(tmp_path: Path) -> None:
    async with _rig(tmp_path, resolvers=1) as rig:
        rig.web.slow["slow.example"] = threading.Event()
        agent = await rig.agent("slow.example:443")
        other = await rig.agent("a.example:443")
        waits = [await rig.open(agent, _connect("slow.example:443")) for _ in range(3)]
        await wait_until(lambda: "slow.example" in rig.web.lookups)
        (_, writer) = await rig.tunnel(other, "a.example:443")
        writer.close()
        # The database and the app go on too.
        await wait_until(lambda: not rig.egress._sites[other.id].tasks)
        assert await rig.records(other)
        for _, writer in waits:
            writer.close()


def test_a_lookup_uses_no_search_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    """``intranet`` must not become ``intranet.home.example`` of the host."""
    asked: list[str] = []

    def getaddrinfo(name: str, *_: object, **__: object) -> list[Any]:
        asked.append(name)
        return [(2, 1, 6, "", (PUBLIC, 0)), (2, 1, 6, "", (PUBLIC, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    assert egress.lookup("intranet") == [ip_address(PUBLIC)]
    assert asked == ["intranet."]


async def test_a_lookup_has_a_time_limit(tmp_path: Path) -> None:
    async with _rig(tmp_path, resolve_seconds=0.01) as rig:
        rig.web.slow["a.example"] = threading.Event()
        agent = await rig.agent("a.example:443")
        assert b" 502 " in await rig.ask(agent, _connect("a.example:443"))


# --------------------------------------------------------------- the records


async def test_no_record_and_no_log_has_a_secret(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """AC #4: the path, the query, the headers and the body stay out."""
    caplog.set_level(logging.DEBUG)
    rig.web.answer(OK)
    agent = await rig.agent("a.example:80")
    secret = "s3cr3t-key"
    header = f"Authorization: {secret}"
    for data in (
        _get("a.example", f"/{secret}?q={secret}", header),
        _get("b.example", f"/{secret}", header),
        _get("a.example", "/", header, f"Bad {secret}"),
        _connect(f"{secret}@a.example:80"),
        f"{secret}\r\n\r\n".encode(),
        _get("a.example", f"/{secret}#"),
    ):
        reader, writer = await rig.open(agent, data)
        writer.write_eof()
        assert secret.encode() not in await reader.read()
        writer.close()
    await wait_until(lambda: not rig.egress._sites[agent.id].tasks)
    assert [r for r, _, _ in await rig.results(agent)] == [
        "allowed",
        "not_listed",
        *["bad_request"] * 4,
    ]
    assert secret not in "\n".join(await rig.h.db.run(lambda c: list(c.iterdump())))
    assert secret not in caplog.text


async def test_an_open_tunnel_gets_a_record(tmp_path: Path) -> None:
    async with _rig(tmp_path, open_seconds=0) as rig:
        agent = await rig.agent("a.example:443")
        (_, writer) = await rig.tunnel(agent, "a.example:443")
        for _ in range(2):
            assert await rig.results(agent) == [("open", "a.example", 443)]
        writer.close()
        await wait_until(lambda: not rig.egress._sites[agent.id].tasks)
        assert [r for r, _, _ in await rig.results(agent)] == ["open", "allowed"]


def _row(host: str | None, result: egress_log.Result = "not_listed") -> Row:
    return Row("2026-12-11T00:00:00", result, host, 443, sent=1, received=2)


def test_a_loop_fills_no_disk() -> None:
    """A minute of a loop gives a fixed number of rows, for each name and each
    number of requests. No request is lost from the counts."""
    now = [0.0]
    recorder = Recorder(single=3, hosts=2, clock=lambda: now[0])
    for i in range(1000):
        recorder.add(_row(f"h{i % 100}.example"))
    # The refused requests do not hide another one.
    recorder.add(_row("a.example", "allowed"))
    assert len(recorder.take()) == 4
    assert recorder.take() == []
    now[0] = 60.0
    rows = recorder.take()
    assert [(r.host, r.count) for r in rows] == [
        ("h3.example", 10),
        ("h4.example", 10),
        (None, 977),
    ]
    assert sum(r.sent for r in rows) == 997
    # A new minute starts again.
    recorder.add(_row("a.example"))
    assert [r.count for r in recorder.take()] == [1]


async def test_the_number_of_rows_has_a_limit(rig: Rig) -> None:
    agent = await rig.agent()
    other = await rig.agent()

    def write(
        agent_id: str, count: int, result: egress_log.Result = "not_listed"
    ) -> Awaitable[None]:
        rows = [_row(f"h{i}.example", result) for i in range(count)]
        return rig.h.db.run(lambda c: egress_log.write(c, agent_id, rows, {}, keep=5))

    await write(other.id, 2)
    await write(agent.id, 1, "allowed")
    await write(agent.id, 4)
    await write(agent.id, 4)
    rows = await rig.records(agent)
    assert [r["host"] for r in rows if r["result"] == "not_listed"] == [
        "h3.example",
        *(f"h{i}.example" for i in range(4)),
    ]
    assert sum(r["result"] == "allowed" for r in rows) == 1
    assert len(await rig.records(other)) == 2
    # A record that comes after the delete does not stay for ever.
    await rig.h.agents.delete(other.id, "delete")
    before = len(await rig.records(other))
    await write(other.id, 1)
    assert len(await rig.records(other)) == before
