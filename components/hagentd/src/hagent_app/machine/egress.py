"""The egress proxy: the way of a machine to the web (design-machine section 10,
TASK-210.39).

A machine has no network interface. An Incus proxy device in it forwards
``127.0.0.1:3128`` to one UNIX socket on the host. ``Egress`` serves that socket,
one for each machine.

Safety. The program in the machine is hostile:

- The socket names the agent. No header, name or address does.
- The allowlist comes from the saved definition. The proxy keeps it in memory and
  drops it at each change (``apply``).
- The proxy looks at the allowlist before it resolves a name. It resolves the
  name one time, checks each address, and connects to a checked address, never
  to the name. So a later change of the DNS answer has no effect.
- One address that is not permitted refuses the whole name.
- An entry can have an end (TASK-293.16). The proxy compares the end with the clock at
  each request, and ``end_entries`` closes the open connections after it. The end is a
  time and not a wait, so it also holds after a restart.
- The operator can refuse more networks (the setting ``egress_refused_networks``,
  TASK-210.40). Each check reads the setting, and ``check_again`` closes the
  open connections after a change.
- An agent with the switch ``machine.egress_standard`` also reaches the standard list
  of a setting (TASK-321). The list in memory is valid only for the standard list that
  it has, and ``check_again`` closes the open connections after a change.
- One connection to a host carries one request or one tunnel. The proxy writes
  each request again from its checked parts (``egress_http.py``).
- No log and no record has a path, a query or a header.
- All agents share the event loop. So the steps of one machine run one after the
  other, with a turn of the loop between them (``Pace``), and the requests of a
  machine in a loop wait (``Bucket``).

Terms: a **flow** is one request or one tunnel, with its connection to a host. A
**generation** is the number of the changes of an allowlist that the proxy saw.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import socket
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Container, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from typing import TYPE_CHECKING

from hagent_app.common.egress_hosts import (
    Entry,
    Host,
    HostError,
    IPAddress,
    IPNetwork,
    covers,
    host_text,
    may_connect,
    parse_entry,
    reachable,
)
from hagent_app.machine import egress_log
from hagent_app.machine.egress_http import (
    LAST_CHUNK,
    PART,
    MessageError,
    Request,
    Response,
    Wire,
    packed,
    parse_request,
    parse_response,
    read_body,
    request_head,
    response_head,
    wants_continue,
)
from hagent_app.machine.egress_log import REFUSED, Recorder, Result, Row
from hagent_app.machine.sockets import give_socket
from hagent_app.machine.states import iso

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

type Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]
# One side of a flow, as the proxy reads and writes it.
type Side = tuple[Wire, asyncio.StreamWriter]
type Lookup = Callable[[str], Collection[IPAddress]]
type Connect = Callable[[IPAddress, int, int], Awaitable[Stream]]
type Networks = Callable[[], Awaitable[Collection[IPNetwork] | None]]
type Refused = Callable[[], Collection[IPNetwork]]
type Standard = Callable[[], tuple[str, ...]]

_OK = 200
_SWITCH = 101
_REASONS = {
    400: "Bad Request",
    403: "Forbidden",
    429: "Too Many Requests",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


@dataclass(frozen=True, slots=True)
class EgressLimits:
    """All limits of the proxy. Each one stops only a runaway."""

    # The bytes of the head of a message.
    head_bytes: int = 32 * 1024
    # The wait for a full head, also between two requests of a connection.
    head_seconds: float = 30.0
    resolve_seconds: float = 10.0
    # For each address. The proxy tries at most ``addresses`` of a name.
    connect_seconds: float = 10.0
    addresses: int = 4
    # The addresses of one DNS answer. The proxy checks each one, and the owner
    # of the domain decides their number.
    answer_addresses: int = 32
    # The time with no byte in either direction.
    idle_seconds: float = 600.0
    # After its answer, the proxy reads and drops the rest for this time.
    linger_seconds: float = 2.0
    # The open connections of one agent, and of all agents together. A
    # connection can hold about 0.5 MB and 2 file descriptors. Below
    # ``reserved`` connections, an agent always gets one: a few agents in a loop
    # cannot take all.
    connections: int = 128
    all_connections: int = 256
    reserved: int = 16
    # The connections and requests of one agent: this number at once, then this
    # number in a second. The next ones wait. An update of 1000 packages stays
    # far below.
    requests: int = 3000
    requests_second: float = 50.0
    # An allowlist in memory is read again after this time. A change drops it
    # at once; this limit is for a change that the app did not see.
    entries_seconds: float = 60.0
    # The threads of one agent for the DNS calls. A slow name server of one
    # agent does not stop another agent or the app.
    resolvers: int = 4
    # The bytes of one agent in a budget day, both directions together.
    day_bytes: int = 1024**3
    # The records in a minute, for refused and for other requests: the rows of
    # one request, and the rows with a count (``egress_log.py``).
    rows_minute: int = 60
    hosts_minute: int = 50
    # The stored rows of one agent, for refused and for other requests.
    rows: int = 10_000
    # The time between two writes of the records.
    flush_seconds: float = 5.0
    # A connection that is open for this time gets a record before its end.
    open_seconds: float = 60.0


class _EndError(Exception):
    """The end of a flow with an answer of the proxy. ``text`` holds no part of
    the request but the host."""

    def __init__(self, status: int, result: Result, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.result = result
        self.text = text


class Pace:
    """One step for each turn of the event loop. The connections of one machine
    share it: so 128 connections with much to do hold the loop as long as one."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def __call__(self) -> None:
        """Wait for the turn. The step is the code up to the next wait."""
        async with self._lock:
            await asyncio.sleep(0)


class Bucket:
    """The rate of the requests of one agent: ``size`` at once, then ``rate`` in a
    second."""

    def __init__(
        self, size: int, rate: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._size = size
        self._rate = rate
        self._clock = clock
        self._left = float(size)
        self._at = clock()
        # The requests waited, and the bucket was not full again since then.
        self._slow = False

    def take(self) -> tuple[float, bool]:
        """Count one request. Return the seconds that it must wait, and if it is
        the first one that waits."""
        now = self._clock()
        self._left = min(self._size, self._left + (now - self._at) * self._rate)
        self._at = now
        if self._left >= self._size:
            self._slow = False
        self._left -= 1
        if self._left >= 0:
            return 0.0, False
        first, self._slow = not self._slow, True
        return -self._left / self._rate, first


@dataclass(eq=False)
class _Flow:
    host: Host
    port: int
    task: asyncio.Task[None]
    at: str
    start: float
    result: Result = "failed"
    sent: int = 0
    received: int = 0
    # The address of the connection, and the networks of the host that its
    # check refused. The refused networks of the setting are not here: each
    # check reads them again.
    address: IPAddress | None = None
    networks: Collection[IPNetwork] = ()
    # The ports of hagent itself (``Egress.protected``).
    protected: Container[int] = ()
    # The client got the head of an answer.
    answered: bool = False
    # The record of an open connection is written.
    reported: bool = False

    def row(self, result: Result | None = None) -> Row:
        return Row(
            self.at,
            result or self.result,
            host_text(self.host),
            self.port,
            self.sent,
            self.received,
        )

    def permitted(
        self, entries: Collection[Entry], refused: Collection[IPNetwork]
    ) -> bool:
        """The list covers the target, and the address of the connection.
        ``refused``: the refused networks of the setting now."""
        return covers(entries, self.host, self.port) and (
            self.address is None
            or may_connect(
                self.address,
                self.port,
                entries,
                [*self.networks, *refused],
                self.protected,
            )
        )

    def close(self) -> None:
        self.result = "closed"
        self.task.cancel()


@dataclass(eq=False)
class _Site:
    """The socket of one machine."""

    agent_id: str
    path: Path
    recorder: Recorder
    bucket: Bucket
    # The DNS calls that can start now.
    lookups: asyncio.Semaphore
    day: str
    used: int
    server: asyncio.Server | None = None
    pace: Pace = field(default_factory=Pace)
    # The connections that the proxy serves. ``tasks`` also has the others, up to
    # the end of their answer.
    served: int = 0
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    flows: set[_Flow] = field(default_factory=set)
    generation: int = 0
    # The allowlist in memory, and the time of its read. One read runs at a time.
    entries: tuple[Entry, ...] | None = None
    entries_at: float = 0.0
    # The standard list of the setting at that time.
    standard: tuple[str, ...] = ()
    # The first end of an entry in ``entries``, in seconds since 1970.
    next_end: float = math.inf
    entries_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # The bytes that the database does not have yet: (sent, received) by day.
    pending: dict[str, tuple[int, int]] = field(default_factory=dict)


def _unread(result: Result) -> Row:
    """The record of a request with no readable target."""
    return Row(iso(datetime.now(UTC)), result, None, None)


def lookup(name: str) -> list[IPAddress]:
    """The addresses of a checked name. The dot at the end stops the search
    domains of the host: they could make a name of the local network."""
    found = socket.getaddrinfo(f"{name}.", None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(ip_address(str(item[4][0])) for item in found))


async def connect(address: IPAddress, port: int, head_bytes: int) -> Stream:
    """Connect to an address. There is no name here, so nothing resolves.
    ``head_bytes`` is the limit of the head of an answer."""
    family = socket.AF_INET6 if isinstance(address, IPv6Address) else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, (str(address), port))
        return await asyncio.open_connection(sock=sock, limit=head_bytes)
    except BaseException:
        sock.close()
        raise


def read_entries(
    conn: sqlite3.Connection, agent_id: str, now: float, standard: tuple[str, ...]
) -> tuple[tuple[Entry, ...], float]:
    """The allowlist of the saved definition with no ended entry, and the time of the
    next end. ``standard`` is the standard list: it counts when the switch of the
    definition is on. An agent that is off or deleted has no entry."""
    row = conn.execute(
        "SELECT json_extract(v.definition, '$.machine.egress'),"
        " json_extract(v.definition, '$.machine.egress_ends'),"
        " json_type(v.definition, '$.machine.egress_standard') FROM agents AS a"
        " JOIN agent_versions AS v"
        " ON v.agent_id = a.id AND v.version = a.current_version"
        " WHERE a.id = ? AND a.deleted_at IS NULL AND a.enabled = 1",
        (agent_id,),
    ).fetchone()
    if row is None:
        return (), math.inf
    # The definition wrote both in one form, so a name in ``ends`` is the entry.
    ends = {
        str(text): datetime.fromisoformat(end).timestamp()
        for text, end in json.loads(row[1] or "{}").items()
    }
    own = [
        text
        for text in map(str, json.loads(row[0] or "[]"))
        if ends.get(text, math.inf) > now
    ]
    found = []
    for text in reachable(own, use_standard=row[2] == "true", standard=standard):
        with contextlib.suppress(HostError):
            found.append(parse_entry(text))
    return tuple(found), min((e for e in ends.values() if e > now), default=math.inf)


class HostNetworks:
    """The networks of the sandbox host. The app can run in a container with a
    network of its own, so it asks Incus (``IncusClient.host_networks``).

    After an error, the last answer stays. ``None``: there was no answer yet."""

    FRESH_SECONDS = 60.0
    RETRY_SECONDS = 5.0
    READ_SECONDS = 10.0

    def __init__(
        self,
        read: Callable[[], Awaitable[Collection[IPNetwork]]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read = read
        self._clock = clock
        self._known: Collection[IPNetwork] | None = None
        self._next = clock()
        self._lock = asyncio.Lock()

    async def __call__(self) -> Collection[IPNetwork] | None:
        async with self._lock:
            if self._clock() >= self._next:
                try:
                    async with asyncio.timeout(self.READ_SECONDS):
                        self._known = await self._read()
                    self._next = self._clock() + self.FRESH_SECONDS
                except Exception as err:
                    _LOG.warning("cannot read the networks of the host: %s", err)
                    self._next = self._clock() + self.RETRY_SECONDS
            return self._known


class Egress:
    """The egress proxy of the machines of one install. ``networks`` gives the
    networks of the sandbox host, and ``today`` the budget day.

    ``protected`` holds the ports of hagent itself: the main HTTP port and the
    range of the sandbox origins. On these ports an IP literal of the list opens
    nothing: the address must be public and not in a network of the host. So a
    machine cannot reach the management API or a sandbox origin through the
    proxy (TASK-210.6). It has no default, so that no caller drops it.

    ``refused`` gives the refused networks of the setting (TASK-210.40). Each
    check reads it. ``standard`` gives the standard list of the setting (TASK-321).
    They have no default either."""

    def __init__(  # noqa: PLR0913 - the parts that a test replaces
        self,
        db: Database,
        networks: Networks,
        today: Callable[[], str],
        limits: EgressLimits | None = None,
        *,
        protected: Container[int],
        refused: Refused,
        standard: Standard,
        lookup: Lookup = lookup,
        connect: Connect = connect,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = db
        self.protected = protected
        self._refused = refused
        self._standard = standard
        self._networks = networks
        self._today = today
        self.limits = limits or EgressLimits()
        self._lookup = lookup
        self._connect = connect
        self._clock = clock
        self._sites: dict[str, _Site] = {}
        self._open_lock = asyncio.Lock()

    # ------------------------------------------------------------ sockets

    async def open(self, agent_id: str, path: Path, owner: int | None) -> None:
        """Serve the egress socket of ``agent_id``. Replace only the socket
        file, as the channel does (``ChannelServer.open``)."""
        async with self._open_lock:
            if agent_id in self._sites:
                return
            day = self._today()
            used = await self._db.run(lambda c: egress_log.used_bytes(c, agent_id, day))
            limits = self.limits
            site = _Site(
                agent_id,
                path,
                Recorder(limits.rows_minute, limits.hosts_minute),
                Bucket(limits.requests, limits.requests_second),
                asyncio.Semaphore(limits.resolvers),
                day,
                used,
            )

            def accept(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                if len(site.tasks) >= 2 * limits.connections:
                    # A flood gets no answer: an answer holds the connection.
                    site.recorder.add(_unread("busy"))
                    writer.transport.abort()
                    return
                task = asyncio.create_task(self._connection(site, reader, writer))
                site.tasks.add(task)
                task.add_done_callback(site.tasks.discard)

            path.unlink(missing_ok=True)  # noqa: ASYNC240 - one local unlink
            site.server = await asyncio.start_unix_server(
                accept, path, limit=limits.head_bytes
            )
            give_socket(path, owner)
            self._sites[agent_id] = site

    async def close(self, agent_id: str) -> None:
        """Close the socket and each connection of the agent."""
        site = self._sites.pop(agent_id, None)
        if site is None:
            return
        if site.server is not None:
            site.server.close()
        tasks = self._cut(site)
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._flush(site, end=True)
        site.path.unlink(missing_ok=True)

    async def close_all(self) -> None:
        for agent_id in list(self._sites):
            await self.close(agent_id)

    def cut(self, agent_id: str) -> None:
        """The machine is off: close each connection. The socket stays."""
        site = self._sites.get(agent_id)
        if site is not None:
            self._cut(site)

    @staticmethod
    def _cut(site: _Site) -> list[asyncio.Task[None]]:
        for flow in site.flows:
            flow.close()
        tasks = list(site.tasks)
        for task in tasks:
            task.cancel()
        return tasks

    async def apply(self, agent_id: str) -> None:
        """The definition changed: close each connection that the saved list
        does not permit. It compares the target of the connection, not the text
        of the entries.

        No connection escapes: a flow is in ``site.flows`` before it reads the
        list, and after its connect it reads the list again when the generation
        is another one. Each writer of a definition must lead to this call: the
        list in memory stays else (``test_each_writer_changes_the_list``)."""
        site = self._sites.get(agent_id)
        if site is None:
            return
        site.generation += 1
        site.entries = None
        entries = await self._entries(site)
        refused = self._refused()
        for flow in list(site.flows):
            if not flow.permitted(entries, refused):
                flow.close()

    async def end_entries(self) -> None:
        """Close each connection to a host whose entry ended."""
        for agent_id, site in list(self._sites.items()):
            if site.next_end <= self._clock():
                await self.apply(agent_id)

    async def check_again(self) -> None:
        """The refused networks (TASK-210.40) or the standard list (TASK-321) of the
        settings changed: close each connection of each agent that they do not permit
        now.

        A flow during its connect checks again after it, because the
        generation of its site changed (``_check_again``)."""
        for site in list(self._sites.values()):
            site.generation += 1
            site.entries = None
        for site in list(self._sites.values()):
            entries = await self._entries(site)
            refused = self._refused()
            for flow in list(site.flows):
                if not flow.permitted(entries, refused):
                    flow.close()

    async def _entries(self, site: _Site) -> tuple[Entry, ...]:
        """The allowlist of the agent. A read that fails gives an empty list, and
        the next request reads again."""
        async with site.entries_lock:
            while True:
                now, standard = self._clock(), self._standard()
                fresh = (
                    time.monotonic() - site.entries_at < self.limits.entries_seconds
                    and now < site.next_end
                    and site.standard == standard
                )
                if site.entries is not None and fresh:
                    return site.entries
                generation = site.generation
                try:
                    found, end = await self._db.run(
                        partial(
                            read_entries,
                            agent_id=site.agent_id,
                            now=now,
                            standard=standard,
                        )
                    )
                except Exception:
                    _LOG.exception(
                        "cannot read the egress list of %s: it is empty", site.agent_id
                    )
                    return ()
                # A change during the read: the result can be the old list.
                if generation == site.generation and standard == self._standard():
                    site.standard = standard
                    site.entries, site.entries_at = found, time.monotonic()
                    site.next_end = end
                    return found

    # ------------------------------------------------------------ records

    async def run(self) -> None:
        """Write the records to the database, every ``flush_seconds``. Close the
        connections to the hosts whose entry ended."""
        while True:
            await asyncio.sleep(self._pause())
            await self.end_entries()
            await self.flush()

    def _pause(self) -> float:
        """The time to the next write, or to the next end of an entry before it."""
        end = min((s.next_end for s in self._sites.values()), default=math.inf)
        return max(0.05, min(self.limits.flush_seconds, end - self._clock()))

    async def flush(self) -> None:
        for site in list(self._sites.values()):
            now = time.monotonic()
            for flow in site.flows:
                if (
                    flow.result == "allowed"
                    and not flow.reported
                    and now - flow.start >= self.limits.open_seconds
                ):
                    flow.reported = True
                    site.recorder.add(flow.row("open"))
            await self._flush(site)

    async def _flush(self, site: _Site, *, end: bool = False) -> None:
        rows = site.recorder.take(end=end)
        days, site.pending = site.pending, {}
        if not rows and not days:
            return
        keep = self.limits.rows
        try:
            await self._db.run(
                lambda c: egress_log.write(c, site.agent_id, rows, days, keep)
            )
        except Exception:
            _LOG.exception("cannot write the egress records of %s", site.agent_id)
            # The daily limit must hold after a restart too.
            for day, (sent, received) in days.items():
                old = site.pending.get(day, (0, 0))
                site.pending[day] = (old[0] + sent, old[1] + received)

    def _count(
        self, site: _Site, flow: _Flow, *, sent: int = 0, received: int = 0
    ) -> None:
        """Count the bytes before they go on. Raise ``_EndError`` at the limit
        of the day."""
        flow.sent += sent
        flow.received += received
        self._roll_day(site)
        site.used += sent + received
        old = site.pending.get(site.day, (0, 0))
        site.pending[site.day] = (old[0] + sent, old[1] + received)
        if site.used > self.limits.day_bytes:
            raise self._day_end()

    def _roll_day(self, site: _Site) -> None:
        day = self._today()
        if day != site.day:
            site.day, site.used = day, 0

    @staticmethod
    def _day_end() -> _EndError:
        return _EndError(429, "limit", "egress_denied: the daily limit is used up")

    # -------------------------------------------------------- connections

    def _has_room(self, site: _Site) -> bool:
        limits = self.limits
        if site.served >= limits.connections:
            return False
        every = sum(s.served for s in self._sites.values())
        return every < limits.all_connections or site.served < limits.reserved

    async def _connection(
        self, site: _Site, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        # ``drain`` then waits until the kernel has all bytes, so the end of the
        # connection loses none, and a slow reader holds no memory of the app.
        writer.transport.set_write_buffer_limits(0)
        wire = Wire(reader, self.limits.head_bytes, site.pace)
        try:
            if self._has_room(site):
                site.served += 1
                try:
                    while await self._request(site, wire, writer):
                        pass
                finally:
                    site.served -= 1
            else:
                site.recorder.add(_unread("busy"))
                await self._answer(
                    writer, 429, "egress_denied: too many open connections"
                )
            await self._linger(wire, writer)
        except OSError:
            # The client went away, or it did not read in time.
            pass
        except Exception as err:
            # The text of an unknown error can hold a part of the request.
            _LOG.error(
                "an egress connection of agent %s failed: %s",
                site.agent_id,
                type(err).__name__,
            )
        finally:
            writer.transport.abort()

    async def _linger(self, wire: Wire, writer: asyncio.StreamWriter) -> None:
        """End the answer, then read and drop what still comes. A close with
        unread bytes can take the answer away from the client."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self.limits.linger_seconds):
                if writer.can_write_eof():
                    writer.write_eof()
                while await wire.read(PART):
                    await wire.pace()

    async def _answer(
        self, writer: asyncio.StreamWriter, status: int, text: str
    ) -> None:
        body = f"{text}\n".encode()
        head = (
            f"HTTP/1.1 {status} {_REASONS[status]}\r\n"
            "content-type: text/plain; charset=utf-8\r\n"
            f"content-length: {len(body)}\r\nconnection: close\r\n\r\n"
        )
        async with asyncio.timeout(self.limits.linger_seconds):
            writer.write(head.encode() + body)
            await writer.drain()

    async def _request(
        self, site: _Site, wire: Wire, writer: asyncio.StreamWriter
    ) -> bool:
        """Serve one request. True when the connection can carry another one."""
        # Before the head: a connection with no request costs time too.
        wait, first = site.bucket.take()
        if first:
            site.recorder.add(_unread("slowed"))
        if wait:
            await asyncio.sleep(wait)
        try:
            async with asyncio.timeout(self.limits.head_seconds):
                head = await wire.head()
            if head is None:
                return False
            request = parse_request(head)
        except TimeoutError:
            return False
        except MessageError as err:
            site.recorder.add(_unread("bad_request"))
            await self._answer(writer, 400, f"egress_bad_request: {err}")
            return False
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 - this is a coroutine of a task
        flow = _Flow(
            request.host,
            request.port,
            task,
            iso(datetime.now(UTC)),
            time.monotonic(),
        )
        site.flows.add(flow)
        target: Stream | None = None
        try:
            target = await self._reach(site, flow)
            flow.result = "allowed"
            host = Wire(target[0], self.limits.head_bytes, site.pace)
            # Each byte that comes in counts, with the framing of the chunks.
            wire.count = lambda n: self._count(site, flow, sent=n)
            host.count = lambda n: self._count(site, flow, received=n)
            client, server = (wire, writer), (host, target[1])
            if request.path is None:
                await self._tunnel(client, server, flow)
                return False
            return await self._exchange(site, flow, request, client, server)
        except _EndError as err:
            # A fault of the host after the connect stays "allowed".
            if err.result in REFUSED or flow.result != "allowed":
                flow.result = err.result
            if flow.answered:
                # The client must not take a part for the whole answer.
                writer.transport.abort()
            else:
                await self._answer(writer, err.status, err.text)
            return False
        finally:
            wire.count = lambda _: None
            site.flows.discard(flow)
            if target is not None:
                target[1].transport.abort()
            site.recorder.add(flow.row())

    # -------------------------------------------------------- the decision

    async def _reach(self, site: _Site, flow: _Flow) -> Stream:
        """Check the target and connect to it. Raise ``_EndError``."""
        generation = site.generation
        entries = await self._entries(site)
        if not covers(entries, flow.host, flow.port):
            raise self._denied(flow, "not_listed")
        self._roll_day(site)
        if site.used >= self.limits.day_bytes:
            raise self._day_end()
        target = await self._dial(flow, await self._addresses(site, flow, entries))
        try:
            await self._check_again(site, flow, generation)
        except BaseException:
            target[1].transport.abort()
            raise
        return target

    async def _check_again(self, site: _Site, flow: _Flow, generation: int) -> None:
        """Check the flow with the saved list, if the list changed after
        ``generation``."""
        while generation != site.generation:
            generation = site.generation
            entries = await self._entries(site)
            if not covers(entries, flow.host, flow.port):
                raise self._denied(flow, "not_listed")
            if not flow.permitted(entries, self._refused()):
                raise self._denied(flow, "address", " (its address is refused)")

    @staticmethod
    def _denied(flow: _Flow, result: Result, why: str = "") -> _EndError:
        return _EndError(403, result, f"egress_denied: {host_text(flow.host)}{why}")

    async def _addresses(
        self, site: _Site, flow: _Flow, entries: Collection[Entry]
    ) -> list[IPAddress]:
        """The checked addresses of the target."""
        host, port = flow.host, flow.port
        flow.protected = self.protected
        if not isinstance(host, str) and port not in self.protected:
            # The list names this address. It works also before the first read
            # of the networks of the host.
            return [host]
        flow.networks = host_networks = await self._networks() or ()
        if not host_networks:
            raise _EndError(
                503, "failed", "egress_failed: the app does not know its host yet"
            )
        # The refused networks of the setting count only with the networks of
        # the host: without these, the 503 above applies (TASK-210.40).
        networks = [*host_networks, *self._refused()]
        if not isinstance(host, str):
            # A port of hagent itself: the literal must pass the address check.
            if not may_connect(host, port, entries, networks, self.protected):
                raise self._denied(
                    flow, "address", " (a port of hagent on a local address)"
                )
            return [host]
        try:
            async with asyncio.timeout(self.limits.resolve_seconds):
                found = await self._resolve(site, host)
        except OSError, ValueError:
            found = ()
        if not found:
            raise _EndError(502, "failed", "egress_failed: the name has no address")
        if len(found) > self.limits.answer_addresses:
            raise self._denied(flow, "many_addresses", " (it has too many addresses)")
        if not all(
            may_connect(a, port, entries, networks, self.protected) for a in found
        ):
            raise self._denied(flow, "address", " (its address is refused)")
        return list(found)

    async def _resolve(self, site: _Site, name: str) -> Collection[IPAddress]:
        """Look the name up in a thread. Python cannot end a lookup that runs, and
        it waits for a normal thread when the app stops. So the thread is a
        daemon. Its place is free only when the lookup ends, also when nobody
        waits for it any more."""
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[Collection[IPAddress]] = loop.create_future()

        def end(found: Collection[IPAddress] | None) -> None:
            site.lookups.release()
            if answer.done():
                return
            if found is None:
                answer.set_exception(OSError("the lookup failed"))
            else:
                answer.set_result(found)

        def work() -> None:
            found = None
            # The caller gives one answer for each fault.
            with contextlib.suppress(Exception):
                found = self._lookup(name)
            # The app can be gone.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(end, found)

        await site.lookups.acquire()
        try:
            threading.Thread(target=work, name="egress-dns", daemon=True).start()
        except RuntimeError:
            end(None)
        return await answer

    async def _dial(self, flow: _Flow, addresses: Iterable[IPAddress]) -> Stream:
        for address in list(addresses)[: self.limits.addresses]:
            try:
                async with asyncio.timeout(self.limits.connect_seconds):
                    target = await self._connect(
                        address, flow.port, self.limits.head_bytes
                    )
            except OSError:
                continue
            target[1].transport.set_write_buffer_limits(0)
            flow.address = address
            return target
        raise _EndError(502, "failed", "egress_failed: the host does not answer")

    # ----------------------------------------------------------- the bytes

    async def _tunnel(self, client: Side, target: Side, flow: _Flow) -> None:
        """Copy the bytes of a ``CONNECT`` in both directions."""
        client[1].write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        flow.answered = True
        idle = self.limits.idle_seconds
        loop = asyncio.get_running_loop()

        async def copy(wire: Wire, writer: asyncio.StreamWriter) -> None:
            while data := await wire.read(PART):
                await wire.pace()
                clock.reschedule(loop.time() + idle)
                writer.write(data)
                await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()

        ended = False
        try:
            async with asyncio.timeout(idle) as clock, asyncio.TaskGroup() as group:
                group.create_task(copy(client[0], target[1]))
                group.create_task(copy(target[0], client[1]))
        except* _EndError:
            ended = True
        except* OSError:
            pass
        if ended:
            raise self._day_end()

    async def _exchange(
        self,
        site: _Site,
        flow: _Flow,
        request: Request,
        client: Side,
        target: Side,
    ) -> bool:
        """Send one plain request and its answer. True when the connection of
        the client can carry another request."""
        # Before the answer can start: it must not come in the middle of it.
        if wants_continue(request):
            client[1].write(b"HTTP/1.1 100 Continue\r\n\r\n")
        loop = asyncio.get_running_loop()
        problems: list[_EndError] = []
        keep = False
        try:
            async with (
                asyncio.timeout(self.limits.idle_seconds) as clock,
                asyncio.TaskGroup() as group,
            ):

                def alive() -> None:
                    clock.reschedule(loop.time() + self.limits.idle_seconds)

                sender = group.create_task(
                    self._send(site, flow, request, (client[0], target[1]), alive)
                )
                keep = await self._receive(flow, request, (target[0], client[1]), alive)
                # A rest of the body is no request: the connection ends then.
                keep = keep and sender.done() and not sender.cancelled()
                sender.cancel()
        except* _EndError as group_error:
            problems += [e for e in group_error.exceptions if isinstance(e, _EndError)]
        except* TimeoutError:
            problems.append(
                _EndError(504, "failed", "egress_failed: the host does not answer")
            )
        except* OSError:
            problems.append(
                _EndError(502, "failed", "egress_failed: the connection broke")
            )
        if problems:
            raise problems[0]
        return keep and sender.result()

    async def _send(
        self,
        site: _Site,
        flow: _Flow,
        request: Request,
        streams: Side,
        alive: Callable[[], None],
    ) -> bool:
        """Send the request. False when the host stopped to read: its answer can
        still come."""
        reader, writer = streams
        chunked = request.framing == "chunked"
        head = request_head(request)
        self._count(site, flow, sent=len(head))
        try:
            writer.write(head)
            await writer.drain()
            async for part in read_body(reader, request.framing):
                alive()
                writer.write(packed(part, chunked=chunked))
                await writer.drain()
            if chunked:
                writer.write(LAST_CHUNK)
                await writer.drain()
        except MessageError as err:
            raise _EndError(400, "bad_request", f"egress_bad_request: {err}") from None
        except OSError:
            return False
        return True

    async def _receive(
        self,
        flow: _Flow,
        request: Request,
        streams: Side,
        alive: Callable[[], None],
    ) -> bool:
        """Send the answer to the client."""
        reader, writer = streams
        try:
            response = await self._answer_head(request, reader)
            # With chunks, the client sees an answer that ends too early.
            chunked = request.modern and response.framing in {"chunked", "end"}
            writer.write(response_head(response, chunked=chunked, keep=request.keep))
            flow.answered = True
            await writer.drain()
            async for part in read_body(reader, response.framing):
                alive()
                writer.write(packed(part, chunked=chunked))
                await writer.drain()
            if chunked:
                writer.write(LAST_CHUNK)
                await writer.drain()
        except MessageError as err:
            raise _EndError(502, "failed", f"egress_failed: {err}") from None
        return request.keep

    @staticmethod
    async def _answer_head(request: Request, wire: Wire) -> Response:
        """The head of the real answer. The answers before it (1xx) stay here."""
        while True:
            head = await wire.head()
            if head is None:
                msg = "the host sent no answer"
                raise MessageError(msg)
            response = parse_response(head, request.method)
            if response.status == _SWITCH:
                msg = "the host changed the protocol"
                raise MessageError(msg)
            if response.status >= _OK:
                return response
