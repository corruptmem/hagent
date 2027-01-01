"""TASK-210.39: the egress proxy. The client of each test is the hostile
machine: it can send any bytes to its socket.

No test needs DNS or a network: ``Web`` is the resolver, and it sends each
connection to a local server. It keeps the address that the proxy asked for.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.common.egress_hosts import IPAddress, IPNetwork
from hagent_app.machine import egress, egress_log
from hagent_app.machine.egress import (
    Egress,
    EgressLimits,
    Stream,
)
from helpers.fake_incus import short_dir
from helpers.tools import Harness, harness
from helpers.wait import HANG_SECONDS, WAIT_SECONDS, wait_until

PUBLIC = "8.8.8.8"
OTHER = "8.8.4.4"
HOST_NETWORK = ip_network("2600:1:2:3::/64")
# The ports of hagent itself: the main HTTP port and the sandbox origins.
MAIN_PORT = 8099
ORIGIN_PORT = 18000
PROTECTED = frozenset({MAIN_PORT, *range(18000, 19000)})
CONNECTED = b"HTTP/1.1 200 Connection established\r\n\r\n"

type Serve = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


async def read_head(reader: asyncio.StreamReader) -> bytes | None:
    """A head as a normal program reads it."""
    try:
        return (await reader.readuntil(b"\r\n\r\n"))[:-4]
    except asyncio.IncompleteReadError as err:
        assert not err.partial
        return None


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
    # The connections of the proxy to the server.
    writers: list[asyncio.StreamWriter] = field(default_factory=list)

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
        stream = await egress.connect(ip_address("127.0.0.1"), self.port, head)
        self.writers.append(stream[1])
        return stream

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
    # The refused networks of the setting (TASK-210.40).
    refused: list[IPNetwork] = field(default_factory=list)
    # The clock of the proxy is this much later than the real one.
    later: list[float] = field(default_factory=lambda: [0.0])
    # The standard list of the setting (TASK-321).
    standard: list[str] = field(default_factory=list)

    def path(self, agent: Agent) -> Path:
        return self.folder / f"{agent.id}.sock"

    async def agent(self, *hosts: str, standard: bool = False) -> Agent:
        machine = {"egress": list(hosts), "egress_standard": standard}
        agent = await self.h.agent(kind="machine", machine=machine)
        await self.egress.open(agent.id, self.path(agent), None)
        return agent

    async def allow(
        self, agent: Agent, *hosts: str, ends: dict[str, str] | None = None
    ) -> None:
        """Change the list as the operator does."""
        now = await self.h.agents.get(agent.id)
        data = now.definition.to_data()
        data["machine"]["egress"] = list(hosts)
        data["machine"]["egress_ends"] = ends or {}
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
        refused: list[IPNetwork] = []
        later = [0.0]
        standard: list[str] = []
        proxy = Egress(
            h.db,
            _networks,
            lambda: day[0],
            EgressLimits(**limits),
            protected=PROTECTED,
            refused=lambda: tuple(refused),
            standard=lambda: tuple(standard),
            lookup=web.lookup,
            connect=web.connect,
            clock=lambda: time.time() + later[0],
        )
        try:
            yield Rig(h, web, proxy, folder, day, refused, later, standard)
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


async def test_a_literal_opens_no_port_of_hagent_on_a_local_address(
    rig: Rig,
) -> None:
    """TASK-210.6: the main HTTP port and the sandbox origin ports of hagent
    are closed on each address of the host, also for an IP literal of the list.
    The same address on another port works as before."""
    host = "2600:1:2:3::5"
    targets = [
        f"[{host}]:{MAIN_PORT}",
        f"[{host}]:{ORIGIN_PORT}",
        f"10.0.0.1:{MAIN_PORT}",
        f"10.0.0.1:{ORIGIN_PORT + 999}",
        f"127.0.0.1:{MAIN_PORT}",
    ]
    agent = await rig.agent(*targets, "10.0.0.1:8123", f"[{host}]:443")
    for target in targets:
        answer = await rig.ask(agent, _connect(target))
        assert answer.startswith(b"HTTP/1.1 403 "), target
    # The definition refuses an IPv6 form of an IPv4 address in the list, and
    # the proxy refuses it as a target (400).
    for target in (
        f"[::ffff:127.0.0.1]:{MAIN_PORT}",
        f"[::ffff:10.0.0.1]:{ORIGIN_PORT}",
    ):
        answer = await rig.ask(agent, _connect(target))
        assert answer.startswith(b"HTTP/1.1 400 "), target
    assert rig.web.connects == []
    # Other ports of the same addresses: the HA address on its own port.
    for target in ("10.0.0.1:8123", f"[{host}]:443"):
        (_, writer) = await rig.tunnel(agent, target)
        writer.close()
    assert rig.web.connects == [("10.0.0.1", 8123), (host, 443)]
    results = [r[0] for r in await rig.results(agent)]
    assert results.count("address") == len(targets)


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


# ------------------------------------------- refused networks (TASK-210.40)


async def test_a_refused_network_refuses_a_listed_name(rig: Rig) -> None:
    """AC #1: the check after the DNS answer refuses an address in a refused
    network, also for a name on the list."""
    rig.refused[:] = [ip_network("8.8.8.0/24"), ip_network("2600:9::/32")]
    rig.web.names["c.example"] = [OTHER]
    rig.web.names["d.example"] = ["2600:9::1"]
    agent = await rig.agent("a.example:443", "c.example:443", "d.example:443")
    for name in ("a.example", "d.example"):
        answer = await rig.ask(agent, _connect(f"{name}:443"))
        assert answer.startswith(b"HTTP/1.1 403 "), name
        assert b"its address is refused" in answer
    (_, writer) = await rig.tunnel(agent, "c.example:443")
    writer.close()
    assert rig.web.connects == [(OTHER, 443)]
    assert [r[0] for r in await rig.results(agent)][:2] == ["address", "address"]


async def test_a_listed_literal_opens_its_address_in_a_refused_network(
    rig: Rig,
) -> None:
    """AC #2: a literal opens its one address. A port of hagent stays closed
    (TASK-210.6)."""
    rig.refused[:] = [ip_network("8.8.8.0/24")]
    agent = await rig.agent(f"{PUBLIC}:443", f"{PUBLIC}:{MAIN_PORT}", "a.example:443")
    (_, writer) = await rig.tunnel(agent, f"{PUBLIC}:443")
    writer.close()
    # A name with the address of the literal: the literal opens it.
    (_, writer) = await rig.tunnel(agent, "a.example:443")
    writer.close()
    answer = await rig.ask(agent, _connect(f"{PUBLIC}:{MAIN_PORT}"))
    assert answer.startswith(b"HTTP/1.1 403 ")
    assert rig.web.connects == [(PUBLIC, 443)] * 2


async def test_a_change_of_the_refused_networks_closes_connections(rig: Rig) -> None:
    """AC #1: a change applies to the open connections of each agent, and at
    once to new ones."""
    rig.web.names["c.example"] = ["2600:5::1"]
    agent = await rig.agent("a.example:443", "c.example:443", "8.8.8.9:443")
    other = await rig.agent("a.example:443")
    gone = await rig.tunnel(agent, "a.example:443")
    foreign = await rig.tunnel(other, "a.example:443")
    stays = await rig.tunnel(agent, "c.example:443")
    literal = await rig.tunnel(agent, "8.8.8.9:443")

    rig.refused[:] = [ip_network("8.8.8.0/24")]
    await rig.egress.check_again()
    assert await _ended(gone)
    assert await _ended(foreign)
    for reader, writer in (stays, literal):
        writer.write(b"more")
        assert await reader.readexactly(4) == b"more"
        writer.close()
    assert b" 403 " in await rig.ask(agent, _connect("a.example:443"))
    for stream in (gone, foreign):
        stream[1].close()
    for who in (agent, other):
        closed = {h for r, h, _ in await rig.results(who) if r == "closed"}
        assert closed == {"a.example"}

    # Back to no refused network: new connections work at once.
    rig.refused.clear()
    await rig.egress.check_again()
    (_, writer) = await rig.tunnel(agent, "a.example:443")
    writer.close()


async def test_a_change_of_the_standard_list_reaches_each_agent(rig: Rig) -> None:
    """TASK-321: only an agent with the switch has the list. A removed host is
    refused at once, and its open connections close. An own entry stays."""
    rig.standard[:] = ["a.example:443", "b.example:443"]
    user = await rig.agent("b.example:443", standard=True)
    other = await rig.agent("b.example:443")
    assert b" 403 " in await rig.ask(other, _connect("a.example:443"))
    gone = await rig.tunnel(user, "a.example:443")
    own = await rig.tunnel(user, "b.example:443")

    rig.standard.clear()
    # New connections follow the setting, also before the next step.
    assert b" 403 " in await rig.ask(user, _connect("a.example:443"))
    await rig.egress.check_again()
    assert await _ended(gone)
    gone[1].close()
    own[1].write(b"more")
    assert await own[0].readexactly(4) == b"more"
    own[1].close()

    rig.standard.append("a.example:443")
    (_, writer) = await rig.tunnel(user, "a.example:443")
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


def _in(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


async def test_an_entry_ends_by_itself(tmp_path: Path) -> None:
    """TASK-293.16 #1."""
    async with _rig(tmp_path, flush_seconds=0.05) as rig:
        agent = await rig.agent()
        ends = {"a.example:443": _in(3600), "a.example:80": _in(3600)}
        hosts = ("a.example:443", "a.example:80", "b.example:443")
        await rig.allow(agent, *hosts, ends=ends)
        rig.web.answer(OK)
        # ``ask`` reads to the end of the connection.
        plain = _get("a.example", "/", "Connection: close")
        assert b" 200 " in await rig.ask(agent, plain)
        rig.web.serve = None
        gone = await rig.tunnel(agent, "a.example:443")
        stays = await rig.tunnel(agent, "b.example:443")
        run = asyncio.create_task(rig.egress.run())
        try:
            # Also with the list in memory.
            rig.later[0] = 3601
            assert await asyncio.wait_for(_ended(gone), WAIT_SECONDS)
            for data in (_connect("a.example:443"), _get("a.example")):
                assert b" 403 " in await rig.ask(agent, data)
            stays[1].write(b"more")
            assert await stays[0].readexactly(4) == b"more"
            # The operator renews the entry.
            await rig.allow(agent, *hosts, ends={"a.example:443": _in(7200)})
            again = await rig.tunnel(agent, "a.example:443")
        finally:
            run.cancel()
        for stream in (gone, stays, again):
            stream[1].close()
        assert ("closed", "a.example", 443) in await rig.results(agent)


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


async def test_a_list_that_the_app_cannot_read_is_empty(rig: Rig) -> None:
    """The open connections close too, and a later read gives the list again."""
    agent = await rig.agent("a.example:443")
    stream = await rig.tunnel(agent, "a.example:443")
    run = rig.egress._db.run

    async def broken(*_: object) -> Any:
        raise sqlite3.OperationalError

    rig.egress._db.run = broken  # type: ignore[method-assign, assignment]
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            await rig.egress.apply(agent.id)
            assert await _ended(stream)
        stream[1].close()
        assert b" 403 " in await rig.ask(agent, _connect("a.example:443"))
    finally:
        rig.egress._db.run = run  # type: ignore[method-assign]
    (_, writer) = await rig.tunnel(agent, "a.example:443")
    writer.close()


async def test_the_list_is_read_one_time(rig: Rig, monkeypatch: Any) -> None:
    """All agents share the thread of the database. A change during the read does
    not leave the old list in memory."""
    reads: list[str] = []
    real = egress.read_entries

    def read(conn: sqlite3.Connection, agent_id: str, **more: Any) -> Any:
        reads.append(agent_id)
        return real(conn, agent_id, **more)

    monkeypatch.setattr(egress, "read_entries", read)
    agent = await rig.agent("a.example:443")
    for _ in range(3):
        assert b" 403 " in await rig.ask(agent, _connect("b.example:443"))
    assert len(reads) == 1
    await rig.allow(agent, "a.example:443", "c.example:443")
    assert len(reads) == 2

    site = rig.egress._sites[agent.id]
    run, held = rig.egress._db.run, asyncio.Event()
    started = asyncio.Event()

    async def slow(fn: Any) -> Any:
        found = await run(fn)
        started.set()
        await held.wait()
        return found

    site.entries = None
    rig.egress._db.run = slow  # type: ignore[method-assign]
    old = asyncio.create_task(rig.egress._entries(site))
    await started.wait()
    rig.egress._db.run = run  # type: ignore[method-assign]
    change = asyncio.create_task(rig.allow(agent, "b.example:443"))
    await wait_until(lambda: site.generation == 2)
    held.set()
    await change
    for found in (await old, await rig.egress._entries(site)):
        assert [str(e) for e in found] == ["b.example:443"]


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


async def test_the_framing_of_a_body_counts(rig: Rig) -> None:
    """The bytes on the wire: a host can hide megabytes in the extensions."""
    body = b"3;" + b"e" * 3000 + b"\r\nabc\r\n0\r\nX: " + b"t" * 3000 + b"\r\n\r\n"
    answer = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + body
    rig.web.answer(answer)
    agent = await rig.agent("a.example:80")
    data = _get("a.example", "/", "Transfer-Encoding: chunked", method="POST")

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"0\r\n\r\n")
        writer.write(answer)
        await writer.drain()

    rig.web.serve = serve
    reader, writer = await rig.open(agent, data + body)
    assert (await reader.readuntil(b"0\r\n\r\n")).endswith(b"3\r\nabc\r\n0\r\n\r\n")
    writer.close()
    await wait_until(lambda: not rig.egress._sites[agent.id].tasks)
    [row] = await rig.records(agent)
    assert row["received"] == len(answer)
    assert row["sent"] > len(body)


async def test_a_machine_cannot_take_all_connections(tmp_path: Path) -> None:
    """The limit of all machines together. Each machine keeps a few places."""
    async with _rig(tmp_path, connections=3, all_connections=4, reserved=1) as rig:
        agents = [await rig.agent("a.example:443") for _ in range(3)]
        target = _connect("a.example:443")
        streams = [await rig.tunnel(agents[0], "a.example:443") for _ in range(3)]
        assert b" 429 " in await rig.ask(agents[0], target)
        streams.append(await rig.tunnel(agents[1], "a.example:443"))
        # All places are in use: the second machine has its reserved one.
        assert b" 429 " in await rig.ask(agents[1], target)
        streams.append(await rig.tunnel(agents[2], "a.example:443"))
        assert b" 429 " in await rig.ask(agents[2], target)
        for _, writer in streams:
            writer.close()
        await wait_until(lambda: not any(s.served for s in rig.egress._sites.values()))
        (_, writer) = await rig.tunnel(agents[1], "a.example:443")
        writer.close()


async def test_a_slow_name_server_stops_one_agent_only(tmp_path: Path) -> None:
    """The agent has 2 lookups at the same time, and all of them wait. The
    others of that agent wait for a place, and not those of another agent."""
    async with _rig(tmp_path, resolvers=2) as rig:
        rig.web.slow["slow.example"] = threading.Event()
        agent = await rig.agent("slow.example:443", "a.example:443")
        other = await rig.agent("a.example:443")
        site = rig.egress._sites[agent.id]
        waits = [await rig.open(agent, _connect("slow.example:443")) for _ in range(4)]
        waits.append(await rig.open(agent, _connect("a.example:443")))
        await wait_until(lambda: site.lookups.locked() and len(site.flows) == 5)
        await wait_until(lambda: len(rig.web.lookups) == 2)
        (_, writer) = await rig.tunnel(other, "a.example:443")
        assert rig.web.lookups == ["slow.example", "slow.example", "a.example"]
        writer.close()
        # The database and the app go on too.
        await wait_until(lambda: not rig.egress._sites[other.id].tasks)
        assert await rig.records(other)
        for _, writer in waits:
            writer.close()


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


async def test_a_refused_network_during_the_connect(rig: Rig) -> None:
    """A request that checked before the change does not get its connection."""
    rig.web.gate = asyncio.Event()
    agent = await rig.agent("a.example:443")
    stream = await rig.open(agent, _connect("a.example:443"))
    await wait_until(lambda: len(rig.web.connects) == 1)
    rig.refused[:] = [ip_network("8.8.8.0/24")]
    await rig.egress.check_again()
    rig.web.gate.set()
    assert (await stream[0].read()).startswith(b"HTTP/1.1 403 ")
    stream[1].close()
    # The check after the connect records the address, not the list.
    assert await rig.results(agent) == [("address", "a.example", 443)]


async def test_the_proxy_refuses_an_ended_host_with_no_sweep(rig: Rig) -> None:
    """The list in memory is still fresh, and nothing closed a connection yet."""
    agent = await rig.agent()
    await rig.allow(agent, "a.example:443", ends={"a.example:443": _in(60)})
    (_, writer) = await rig.tunnel(agent, "a.example:443")
    rig.later[0] = 61
    assert b" 403 " in await rig.ask(agent, _connect("a.example:443"))
    writer.close()
