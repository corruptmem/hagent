"""The live radio streams of the machine channel (TASK-254.4).

``FakeFeed`` keeps records in memory and fans them out as the store does:
``commit`` adds a write and calls the listeners. ``RaisingFeed`` must never
be reached. The addresses, identities, scanners and areas are made up.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientResponse, web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.service import AgentService
from hagent_app.http.events import ChangeEvents
from hagent_app.machine import radio_stream
from hagent_app.machine.channel import AGENT, channel_error
from hagent_app.machine.radio_stream import (
    RadioStreamRoutes,
    RadioStreams,
    StreamLimits,
    StreamRefusal,
    event_query,
    record_query,
)
from hagent_app.radio import RadioBatch, RadioConfig, Scanner
from hagent_app.radio.store import RadioEvent, RadioStore, StoredBatch
from hagent_app.storage import Database
from hagent_app.tools.audit import AuditLog
from helpers.agents import definition
from helpers.cpu import measure
from helpers.wait import WAIT_SECONDS, wait_until

KITCHEN = Scanner("scanner-kitchen", "Kitchen proxy", None, "kitchen", True)
HALL = Scanner("scanner-hall", "Hall proxy", None, "hall", False)
PHONE = "AA:BB:CC:00:00:01"
WATCH = "AA:BB:CC:00:00:02"
IDENTITY = {"id": "irk-test-1", "name": "Test phone"}
# A client waiting for live data must get it before the first heartbeat.
LIVE_LIMITS = StreamLimits(heartbeat=2 * WAIT_SECONDS)
LIVE_SECONDS = 5


def record(address: str, rssi: int, t: float, identity: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"address": address, "rssi": rssi, "time": t}
    if identity is not None:
        out["identity"] = identity
    return out


@dataclass
class FakeFeed:
    """A store double: records in memory, listeners as in the store."""

    stored: list[tuple[int, Scanner, dict[str, Any]]] = field(default_factory=list)
    next_seq: int = 1
    batch_listeners: list[Callable[[Any], None]] = field(default_factory=list)
    event_listeners: list[Callable[[Sequence[Any]], None]] = field(default_factory=list)
    reads: list[dict[str, Any]] = field(default_factory=list)
    # Called before each read returns (a write during a resume).
    on_read: Callable[[], None] | None = None
    closed: bool = False

    def commit(self, rows: Sequence[tuple[Scanner, dict[str, Any]]]) -> StoredBatch:
        written = []
        for scanner, rec in rows:
            # As the store: the scanner source in upper case.
            upper = replace(scanner, source=scanner.source.upper())
            written.append((self.next_seq, upper, rec))
            self.next_seq += 1
        self.stored.extend(written)
        batch = StoredBatch(time.time(), written)
        for listener in list(self.batch_listeners):
            listener(batch)
        return batch

    def emit(self, events: Sequence[RadioEvent]) -> None:
        for listener in list(self.event_listeners):
            listener(events)

    def forget_before(self, seq: int) -> None:
        """Retention: delete the records before ``seq``."""
        self.stored = [row for row in self.stored if row[0] >= seq]

    def subscribe(self, listener: Callable[[Any], None]) -> Callable[[], None]:
        self.batch_listeners.append(listener)
        return lambda: self.batch_listeners.remove(listener)

    def subscribe_events(
        self, listener: Callable[[Sequence[Any]], None]
    ) -> Callable[[], None]:
        self.event_listeners.append(listener)
        return lambda: self.event_listeners.remove(listener)

    def _open(self) -> None:
        if self.closed:
            msg = "the radio store is not open"
            raise RuntimeError(msg)

    async def records_after(
        self,
        *,
        after_seq: int | None = None,
        since: float | None = None,
        limit: int = 1000,
    ) -> dict[str, Any]:
        self._open()
        self.reads.append({"after_seq": after_seq, "since": since, "limit": limit})
        await asyncio.sleep(0)
        oldest = self.stored[0][0] if self.stored else None
        if after_seq is None:
            assert since is not None
            later = [s for s, _, r in self.stored if r["time"] >= since]
            after_seq = later[0] - 1 if later else self.next_seq - 1
            if oldest is not None and after_seq < oldest - 1:
                after_seq = oldest - 1
        rows = [
            StoredBatch(0, [(s, sc, r)]).views()[0]
            for s, sc, r in self.stored
            if s > after_seq
        ][:limit]
        if self.on_read is not None:
            self.on_read()
        return {
            "records": rows,
            "last_seq": rows[-1]["seq"] if rows else after_seq,
            "oldest_seq": oldest,
            "missed": oldest is not None and after_seq + 1 < oldest,
        }

    async def scanners(self) -> list[dict[str, Any]]:
        self._open()
        return [
            {"source": s.source.upper(), "area_id": s.area_id} for s in (KITCHEN, HALL)
        ]

    async def present(self) -> dict[str, list[dict[str, Any]]]:
        self._open()
        return {
            "devices": [{"address": PHONE, "identity": IDENTITY, "last_seen": 1.0}],
            "identities": [],
        }

    async def last_seq(self) -> int:
        self._open()
        return self.next_seq - 1


class RaisingFeed:
    """A store that must never be reached."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _reach(self, name: str) -> None:
        self.calls.append(name)
        msg = f"the store was reached: {name}"
        raise AssertionError(msg)

    def subscribe(self, _listener: Any) -> Callable[[], None]:
        self._reach("subscribe")
        return lambda: None

    def subscribe_events(self, _listener: Any) -> Callable[[], None]:
        self._reach("subscribe_events")
        return lambda: None

    async def records_after(self, **_kwargs: Any) -> dict[str, Any]:
        self._reach("records_after")
        return {}

    async def scanners(self) -> list[dict[str, Any]]:
        self._reach("scanners")
        return []

    async def present(self) -> dict[str, list[dict[str, Any]]]:
        self._reach("present")
        return {}

    async def last_seq(self) -> int:
        self._reach("last_seq")
        return 0


@dataclass
class Env:
    db: Database
    agents: AgentService
    streams: RadioStreams
    feed: Any

    async def agent(self, *, radio: bool) -> Agent:
        data = definition(tools__radio=radio)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def set_radio(self, agent: Agent, *, radio: bool) -> None:
        old = (await self.agents.get(agent.id)).definition
        tools = old.tools.model_copy(update={"radio": radio})
        await self.agents.update(agent.id, old.model_copy(update={"tools": tools}))


@asynccontextmanager
async def stream_env(
    tmp_path: Path, feed: Any, limits: StreamLimits | None = None
) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        agents = AgentService(db, ChangeEvents())
        audit = AuditLog(db)
        streams = RadioStreams(lambda: feed, agents.reader, lambda: audit, limits)
        yield Env(db, agents, streams, feed)
        await streams.stop()
    finally:
        await db.close()


@asynccontextmanager
async def channel(env: Env, agent: Agent) -> AsyncIterator[TestClient[Any, Any]]:
    app = web.Application()
    app[AGENT] = agent.id
    RadioStreamRoutes(env.streams, channel_error, lambda r: r.app[AGENT], agent.id).add(
        app
    )
    async with TestClient(TestServer(app)) as client:
        yield client


@dataclass
class Sse:
    """The events of one open stream."""

    response: ClientResponse

    async def next(self) -> dict[str, Any]:
        """The next event (not a comment): ``event``, ``id``, ``data``."""
        event: dict[str, Any] = {}
        async with asyncio.timeout(WAIT_SECONDS):
            while True:
                raw = await self.response.content.readline()
                if not raw:
                    return {"event": "eof"}
                line = raw.decode().rstrip("\n")
                if not line:
                    if event:
                        return event
                    continue
                if line.startswith(":"):
                    event = {}
                    continue
                name, _, value = line.partition(": ")
                event[name] = json.loads(value) if name == "data" else value

    async def take(self, count: int) -> list[dict[str, Any]]:
        return [await self.next() for _ in range(count)]


async def opened(  # noqa: PLR0913 - a test helper
    client: TestClient[Any, Any],
    path: str,
    env: Env,
    agent: Agent,
    *,
    headers: dict[str, str] | None = None,
    count: int = 1,
) -> Sse:
    response = await client.get(path, headers=headers)
    assert response.status == 200, await response.text()
    await wait_until(lambda: env.streams.open_count(agent.id) >= count)
    return Sse(response)


Seeded = Callable[[], Awaitable[None]]


# ------------------------------------------------------------ scope


async def test_a_stream_without_the_radio_scope_never_reaches_the_store(
    tmp_path: Path,
) -> None:
    feed = RaisingFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=False)
        async with channel(env, agent) as client:
            for path in ("/radio/stream", "/radio/events", "/radio/stream?after=4"):
                response = await client.get(path, headers={"Last-Event-ID": "9"})
                assert response.status == 403, path
                assert response.headers["x-should-retry"] == "false"
                body = await response.json()
                assert body["error"]["code"] == "scope_denied"
        assert feed.calls == []
        assert env.streams.open_count(agent.id) == 0
        rows = await env.db.run(
            lambda c: c.execute(
                "SELECT tool, decision, reason_code, machine FROM tool_audit"
            ).fetchall()
        )
        assert [tuple(r) for r in rows] == [
            ("channel:/radio/stream", "denied", "scope_denied", 1),
            ("channel:/radio/events", "denied", "scope_denied", 1),
            ("channel:/radio/stream", "denied", "scope_denied", 1),
        ]


async def test_the_scope_goes_during_a_stream(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/stream", env, agent)
            feed.commit([(KITCHEN, record(PHONE, -60, 1.0))])
            assert (await sse.next())["event"] == "record"
            await env.set_radio(agent, radio=False)
            env.streams.recheck(agent.id)
            end = await sse.next()
            assert end["event"] == "error"
            assert end["data"]["error"]["code"] == "scope_denied"
            await wait_until(lambda: env.streams.open_count(agent.id) == 0)
            # No data after the refusal: the store has no listener left.
            assert feed.batch_listeners == []
            assert (await sse.next())["event"] == "eof"


async def test_a_heartbeat_checks_the_scope_again(tmp_path: Path) -> None:
    feed = FakeFeed()
    limits = StreamLimits(heartbeat=0.05)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/events", env, agent)
            assert (await sse.next())["event"] == "present"
            # No recheck call: only the heartbeat finds the change.
            await env.set_radio(agent, radio=False)
            end = await sse.next()
            assert end["event"] == "error"
            assert end["data"]["error"]["code"] == "scope_denied"


# ------------------------------------------------------------- live


async def test_the_stream_sends_new_records_that_pass_the_filters(
    tmp_path: Path,
) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed, LIVE_LIMITS) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(
                client,
                f"/radio/stream?address={PHONE.lower()},{WATCH.lower()}&area=kitchen",
                env,
                agent,
            )
            async with asyncio.timeout(LIVE_SECONDS):
                feed.commit(
                    [
                        (KITCHEN, record(PHONE, -60, 10.0)),
                        (HALL, record(PHONE, -70, 10.1)),
                        (KITCHEN, record("AA:BB:CC:00:00:09", -50, 10.2)),
                        (KITCHEN, record(WATCH, -80, 10.3)),
                    ]
                )
                got = await sse.take(2)
            assert [(e["id"], e["data"]["address"]) for e in got] == [
                ("1", PHONE),
                ("4", WATCH),
            ]
            assert got[0]["data"]["scanner"] == KITCHEN.source.upper()
            assert got[0]["data"]["rssi"] == -60


async def test_the_identity_and_scanner_filters(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(
                client,
                f"/radio/stream?identity={IDENTITY['id']}&scanner=scanner-hall",
                env,
                agent,
            )
            feed.commit(
                [
                    (KITCHEN, record(PHONE, -60, 1.0, IDENTITY)),
                    (HALL, record(PHONE, -61, 1.1, IDENTITY)),
                    (HALL, record(WATCH, -62, 1.2)),
                ]
            )
            got = await sse.next()
            assert got["id"] == "2"
            assert got["data"]["identity"] == IDENTITY


async def test_the_minimum_interval_of_a_pair(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/stream?min_interval=5", env, agent)
            feed.commit(
                [
                    (KITCHEN, record(PHONE, -60, 100.0)),
                    (KITCHEN, record(PHONE, -61, 102.0)),
                    (HALL, record(PHONE, -62, 102.5)),
                    (KITCHEN, record(PHONE, -63, 105.0)),
                ]
            )
            got = await sse.take(3)
            assert [e["id"] for e in got] == ["1", "3", "4"]


async def test_a_slow_reader_drops_the_oldest_and_gets_the_count(
    tmp_path: Path,
) -> None:
    feed = FakeFeed()
    limits = StreamLimits(stream_buffer=3, agent_buffer=100)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/stream", env, agent)
            # One write of 10 records reaches the buffer before the stream
            # can send one of them.
            feed.commit([(KITCHEN, record(PHONE, -60, float(i))) for i in range(10)])
            got = await sse.take(4)
            assert got[0] == {"event": "dropped", "data": {"count": 7}}
            assert [e["id"] for e in got[1:]] == ["8", "9", "10"]
            assert env.streams.held(agent.id) == 0


async def test_the_streams_of_one_agent_share_one_bound(tmp_path: Path) -> None:
    feed = FakeFeed()
    limits = StreamLimits(stream_buffer=100, agent_buffer=4)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            one = await opened(client, "/radio/stream", env, agent)
            two = await opened(client, "/radio/stream", env, agent, count=2)
            feed.commit([(KITCHEN, record(PHONE, -60, float(i))) for i in range(6)])
            first = await one.next()
            second = await two.next()
            # The agent holds at most 4: the streams together dropped 8 of 12.
            assert first["event"] == "dropped"
            assert second["event"] == "dropped"
            assert first["data"]["count"] + second["data"]["count"] == 8


async def test_the_streams_of_one_agent_have_a_limit(tmp_path: Path) -> None:
    feed = FakeFeed()
    limits = StreamLimits(max_streams=2)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            await opened(client, "/radio/stream", env, agent)
            await opened(client, "/radio/events", env, agent, count=2)
            response = await client.get("/radio/stream")
            assert response.status == 429
            body = await response.json()
            assert body["error"]["code"] == "rate_limited"


async def test_a_bad_query_is_refused(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            for path, headers in (
                ("/radio/stream?colour=red", None),
                ("/radio/stream?min_interval=-1", None),
                ("/radio/stream?min_interval=7200", None),
                ("/radio/stream?after=1&since=2026-12-18T10:00:00Z", None),
                ("/radio/stream", {"Last-Event-ID": "seven"}),
                ("/radio/stream?after=1&after=2", None),
                ("/radio/events?kind=device_lost", None),
                ("/radio/events?reason=asleep", None),
                ("/radio/events?first=maybe", None),
                ("/radio/stream?address=", None),
            ):
                response = await client.get(path, headers=headers)
                assert response.status == 400, path
                assert (await response.json())["error"]["code"] == "bad_request"
        assert feed.batch_listeners == []


async def test_a_store_that_does_not_run(tmp_path: Path) -> None:
    feed = FakeFeed(closed=True)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            for path in ("/radio/stream", "/radio/events", "/radio/stream?after=1"):
                response = await client.get(path)
                assert response.status == 503, path
                assert (await response.json())["error"]["code"] == "radio_unavailable"
        assert env.streams.open_count(agent.id) == 0


# ----------------------------------------------------------- resume


def fill(feed: FakeFeed, count: int, start: float = 1000.0) -> None:
    feed.commit(
        [
            (KITCHEN if i % 2 else HALL, record(PHONE, -60 - i % 7, start + i))
            for i in range(count)
        ]
    )


async def test_a_resume_reads_the_store_then_goes_live(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 2500)
    limits = StreamLimits(page=1000)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        writes = iter(range(3))

        def write_during_read() -> None:
            # A write while the stream reads the store.
            if next(writes, None) is not None:
                fill(feed, 5, start=5000.0)

        feed.on_read = write_during_read
        async with channel(env, agent) as client:
            sse = await opened(
                client, "/radio/stream", env, agent, headers={"Last-Event-ID": "100"}
            )
            seqs: list[int] = []
            while True:
                event = await sse.next()
                if event["event"] == "live":
                    break
                assert event["event"] == "record"
                seqs.append(int(event["id"]))
            feed.on_read = None
            fill(feed, 3, start=6000.0)
            # The writes after the last read come from the buffer, after live.
            while seqs[-1] < feed.next_seq - 1:
                event = await sse.next()
                assert event["event"] == "record", event
                seqs.append(int(event["id"]))
        # No hole and no repeat: each seq after 100, once, in order.
        assert seqs == list(range(101, feed.next_seq))


async def test_a_resume_reads_again_what_the_buffer_dropped(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 30)
    limits = StreamLimits(page=10, stream_buffer=2)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)

        def write_during_read() -> None:
            if feed.next_seq < 80:
                fill(feed, 6, start=5000.0)

        feed.on_read = write_during_read
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/stream?after=0", env, agent)
            seqs: list[int] = []
            while True:
                event = await sse.next()
                if event["event"] == "live":
                    break
                assert event["event"] == "record", event
                seqs.append(int(event["id"]))
        # The buffer of 2 dropped many live records during the resume. The
        # resume read them again from the store: no ``dropped`` and no hole.
        assert seqs == list(range(1, feed.next_seq))


async def test_a_resume_older_than_the_raw_window_says_missed(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 60)
    feed.forget_before(50)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/stream?after=5", env, agent)
            missed = await sse.next()
            assert missed == {
                "event": "missed",
                "data": {"after": 5, "oldest_seq": 50},
            }
            got = await sse.take(12)
            assert [e["id"] for e in got[:11]] == [str(s) for s in range(50, 61)]
            assert got[11]["event"] == "live"


async def test_a_resume_by_time(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 20, start=1_766_052_000.0)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            # 15 s after the first record: from seq 16.
            sse = await opened(
                client, "/radio/stream?since=2025-12-18T10:00:15Z", env, agent
            )
            got = await sse.take(6)
            assert [e["id"] for e in got[:5]] == ["16", "17", "18", "19", "20"]
            assert got[5] == {"event": "live", "data": {"seq": 20}}
            # Before the oldest record: missed, then each record.
            sse = await opened(
                client, "/radio/stream?since=1766050000", env, agent, count=2
            )
            first = await sse.next()
            assert first["event"] == "missed"
            assert first["data"]["oldest_seq"] == 1


async def test_one_resume_of_an_agent_reads_at_a_time(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 50)
    limits = StreamLimits(page=5)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        active = 0
        most = 0
        original = feed.records_after

        async def counted(**kwargs: Any) -> dict[str, Any]:
            nonlocal active, most
            active += 1
            most = max(most, active)
            try:
                await asyncio.sleep(0.005)
                return await original(**kwargs)
            finally:
                active -= 1

        feed.records_after = counted  # type: ignore[method-assign]
        async with channel(env, agent) as client:
            one = await opened(client, "/radio/stream?after=0", env, agent)
            two = await opened(client, "/radio/stream?after=0", env, agent, count=2)
            for sse in (one, two):
                while (await sse.next())["event"] != "live":
                    pass
        assert most == 1


# ----------------------------------------------------------- events


async def test_the_event_stream_sends_present_then_filtered_events(
    tmp_path: Path,
) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(
                client,
                "/radio/events?kind=device_new,device_gone&first=true"
                f"&address={PHONE.lower()}",
                env,
                agent,
            )
            present = await sse.next()
            assert present["event"] == "present"
            assert present["data"]["devices"][0]["address"] == PHONE
            feed.emit(
                [
                    RadioEvent("device_new", 1.0, address=PHONE, first=False),
                    RadioEvent("device_new", 2.0, address=WATCH, first=True),
                    RadioEvent("identity_seen", 3.0, identity_id="irk-test-1"),
                    RadioEvent("device_new", 4.0, address=PHONE, first=True),
                ]
            )
            got = await sse.next()
            assert got["event"] == "radio"
            assert "id" not in got
            assert got["data"]["kind"] == "device_new"
            assert got["data"]["at"] == 4.0


async def test_the_reason_filter_of_events(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/events?reason=silent", env, agent)
            await sse.next()
            feed.emit(
                [
                    RadioEvent("device_gone", 1.0, address=PHONE, reason="restart"),
                    RadioEvent("device_gone", 2.0, address=PHONE, reason="silent"),
                ]
            )
            assert (await sse.next())["data"]["at"] == 2.0


# ------------------------------------------------------------ close


async def test_a_channel_close_ends_its_streams_at_once(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        app = web.Application()
        app[AGENT] = agent.id
        RadioStreamRoutes(
            env.streams, channel_error, lambda r: r.app[AGENT], agent.id
        ).add(app)
        runner = web.AppRunner(app, handle_signals=False)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        async with TestClient(TestServer(web.Application())) as client:
            response = await client.session.get(f"http://127.0.0.1:{port}/radio/stream")
            assert response.status == 200
            await wait_until(lambda: env.streams.open_count(agent.id) == 1)
            async with asyncio.timeout(LIVE_SECONDS):
                await runner.cleanup()
            assert env.streams.open_count(agent.id) == 0
            response.close()


# ----------------------------------------------------------- queries


def test_record_query_reads_lists_and_resume() -> None:
    filters, resume = record_query(
        [
            ("address", "aa:bb:cc:00:00:01"),
            ("address", "AA:BB:CC:00:00:02,"),
            ("scanner", "scanner-hall"),
            ("min_interval", "2.5"),
        ],
        "41",
    )
    assert filters.addresses == frozenset({PHONE, WATCH})
    assert filters.scanners == frozenset({"SCANNER-HALL"})
    assert filters.identities is None
    assert filters.min_interval == 2.5
    assert resume.after == 41
    _, resume = record_query([("since", "1766052000")], None)
    assert resume.since == 1_766_052_000.0


def test_event_query_reads_its_filters() -> None:
    filters = event_query([("kind", "identity_gone"), ("first", "false")])
    assert filters.kinds == frozenset({"identity_gone"})
    assert filters.first is False
    with pytest.raises(StreamRefusal):
        event_query([("after", "3")])


async def test_a_reconnect_with_since_resumes_by_the_header(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 10, start=1_766_052_000.0)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            # A client sends the same URL again, with the last seq.
            sse = await opened(
                client,
                "/radio/stream?since=2025-12-18T10:00:00Z",
                env,
                agent,
                headers={"Last-Event-ID": "7"},
            )
            got = await sse.take(4)
            assert [e.get("id") for e in got] == ["8", "9", "10", None]
            assert got[3]["event"] == "live"


async def test_a_slow_stream_does_not_starve_the_others(tmp_path: Path) -> None:
    feed = FakeFeed()
    limits = StreamLimits(stream_buffer=100, agent_buffer=4)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            await opened(client, "/radio/stream", env, agent)
            events = await opened(client, "/radio/events", env, agent, count=2)
            assert (await events.next())["event"] == "present"
            # In one tick: the record stream fills the agent bound, then one
            # event comes. The fullest stream (records) gives way.
            feed.commit([(KITCHEN, record(PHONE, -60, float(i))) for i in range(10)])
            feed.emit([RadioEvent("device_new", 7.0, address=PHONE, first=True)])
            got = await events.next()
            assert got["event"] == "radio"
            assert got["data"]["at"] == 7.0


async def test_a_stream_has_the_request_header(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        app = web.Application()
        app[AGENT] = agent.id
        RadioStreamRoutes(
            env.streams,
            channel_error,
            lambda r: r.app[AGENT],
            agent.id,
            lambda _r: "record-1",
        ).add(app)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/radio/events")
            assert response.status == 200
            assert response.headers["Hagent-Request"] == "record-1"
            response.close()


async def test_the_stream_of_a_real_store(tmp_path: Path) -> None:
    """The real store wakes the stream when it flushes a new record,
    and a resume by time reads ``records_after`` of the store."""
    store = RadioStore(RadioConfig(flush_seconds=0.05), tmp_path / "radio.sqlite")
    await store.open()
    try:
        old = time.time()
        flushed = asyncio.Event()
        unsubscribe = store.subscribe(lambda _batch: flushed.set())
        try:
            store.add(RadioBatch("bluetooth", [(KITCHEN, store_record(PHONE, old))]))
            async with asyncio.timeout(WAIT_SECONDS):
                await flushed.wait()
        finally:
            unsubscribe()
        async with stream_env(tmp_path, store, LIVE_LIMITS) as env:
            agent = await env.agent(radio=True)
            async with channel(env, agent) as client:
                sse = await opened(client, "/radio/stream", env, agent)
                async with asyncio.timeout(LIVE_SECONDS):
                    store.add(
                        RadioBatch(
                            "bluetooth", [(HALL, store_record(WATCH, time.time()))]
                        )
                    )
                    got = await sse.next()
                assert got["event"] == "record"
                assert got["data"]["address"] == WATCH
                assert got["data"]["scanner"] == HALL.source.upper()
                resumed = await opened(
                    client, f"/radio/stream?since={old - 1}", env, agent, count=2
                )
                first = await resumed.next()
                if first["event"] == "missed":
                    first = await resumed.next()
                assert (first["event"], first["data"]["address"]) == ("record", PHONE)
                second = await resumed.next()
                assert second["data"]["address"] == WATCH
                assert (await resumed.next())["event"] == "live"
    finally:
        await store.stop()


async def test_a_live_stream_names_the_seq_before_its_first_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-293.21: a client with no event yet resumes after this seq. A write
    can reach the hub after the subscribe with a seq up to it: the stream does
    not send it, or the resume would differ from the stream."""
    feed = FakeFeed()
    fill(feed, 3)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:

            async def ahead() -> int:
                return 4

            with monkeypatch.context() as patch:
                patch.setattr(feed, "last_seq", ahead)
                response = await client.get("/radio/stream")
            assert response.headers["Hagent-Radio-Seq"] == "4"
            fill(feed, 2)
            sse = Sse(response)
            assert (await sse.next())["id"] == "5"
            resumed = await client.get("/radio/stream?after=4")
            assert "Hagent-Radio-Seq" not in resumed.headers
            assert (await Sse(resumed).next())["id"] == "5"
            events = await client.get("/radio/events")
            assert "Hagent-Radio-Seq" not in events.headers


def store_record(address: str, t: float) -> dict[str, Any]:
    return {
        "address": address,
        "rssi": -60,
        "time": t,
        "tx_power": None,
        "name": None,
        "manufacturer_data": {},
        "service_data": {},
        "service_uuids": [],
        "raw": None,
        "connectable": True,
        "identity": None,
    }


# ------------------------------------------------- review fixes (round 1)


async def test_a_busy_stream_checks_the_scope_again(tmp_path: Path) -> None:
    """B-1: queued records also trigger a due scope check."""
    feed = FakeFeed()
    limits = LIVE_LIMITS
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(client, "/radio/stream", env, agent)
            (stream,) = env.streams._agents[agent.id].streams
            step = 0.6 * limits.heartbeat
            stream.checked -= step
            feed.commit([(KITCHEN, record(PHONE, -60, 0.0))])
            assert (await sse.next())["event"] == "record"
            # A write must preserve the age of the previous scope check.
            await env.set_radio(agent, radio=False)
            stream.checked -= step
            feed.commit([(KITCHEN, record(PHONE, -60, 1.0))])
            event = await sse.next()
            assert event["event"] == "error"
            assert event["data"]["error"]["code"] == "scope_denied"


async def test_a_scope_change_during_the_connect_ends_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-1: the definition changes while the connect writes its audit row.
    ``recheck`` runs then, before the stream registers."""
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        original = AuditLog.begin

        async def begin(self: AuditLog, *args: Any, **kwargs: Any) -> Any:
            await env.set_radio(agent, radio=False)
            env.streams.recheck(agent.id)
            return await original(self, *args, **kwargs)

        monkeypatch.setattr(AuditLog, "begin", begin)
        async with channel(env, agent) as client:
            response = await client.get("/radio/stream")
            assert response.status == 403
            body = await response.json()
            assert body["error"]["code"] == "scope_denied"
        assert env.streams.open_count(agent.id) == 0
        assert feed.batch_listeners == []


async def test_a_lower_case_scanner_filter_on_the_real_store(tmp_path: Path) -> None:
    """B-2: the store keeps the scanner source in upper case; the filter
    takes any case."""
    store = RadioStore(RadioConfig(flush_seconds=0.05), tmp_path / "radio.sqlite")
    await store.open()
    try:
        async with stream_env(tmp_path, store) as env:
            agent = await env.agent(radio=True)
            async with channel(env, agent) as client:
                sse = await opened(
                    client, "/radio/stream?scanner=scanner-hall", env, agent
                )
                store.add(
                    RadioBatch(
                        "bluetooth",
                        [
                            (KITCHEN, store_record(PHONE, time.time())),
                            (HALL, store_record(WATCH, time.time())),
                        ],
                    )
                )
                got = await sse.next()
                assert got["event"] == "record"
                assert got["data"]["scanner"] == "SCANNER-HALL"
                assert got["data"]["address"] == WATCH
    finally:
        await store.stop()


async def test_first_and_reason_filter_only_their_kinds(tmp_path: Path) -> None:
    """I-1: as the triggers, ``reason`` filters the gone kinds only and
    ``first`` filters ``device_new`` only."""
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            by_reason = await opened(
                client,
                "/radio/events?kind=device_new,device_gone&reason=silent",
                env,
                agent,
            )
            assert (await by_reason.next())["event"] == "present"
            feed.emit(
                [
                    RadioEvent("device_new", 1.0, address=PHONE, first=False),
                    RadioEvent("device_gone", 2.0, address=PHONE, reason="restart"),
                    RadioEvent("device_gone", 3.0, address=PHONE, reason="silent"),
                ]
            )
            assert [e["data"]["at"] for e in await by_reason.take(2)] == [1.0, 3.0]
            by_first = await opened(
                client,
                "/radio/events?kind=device_new,device_gone&first=true",
                env,
                agent,
                count=2,
            )
            assert (await by_first.next())["event"] == "present"
            feed.emit(
                [
                    RadioEvent("device_new", 4.0, address=PHONE, first=False),
                    RadioEvent("device_gone", 5.0, address=PHONE, reason="restart"),
                    RadioEvent("device_new", 6.0, address=WATCH, first=True),
                ]
            )
            assert [e["data"]["at"] for e in await by_first.take(2)] == [5.0, 6.0]


async def test_a_refusal_during_a_resume_sends_no_more_records(
    tmp_path: Path,
) -> None:
    """I-3: the scope goes while the resume reads a page: the stream sends
    nothing of that page, and no ``live``."""
    feed = FakeFeed()
    fill(feed, 30)
    limits = StreamLimits(page=10)
    async with stream_env(tmp_path, feed, limits) as env:
        agent = await env.agent(radio=True)
        feed.on_read = lambda: env.streams.end_agent(agent.id, "scope_denied", "off")
        async with channel(env, agent) as client:
            response = await client.get("/radio/stream?after=0")
            assert response.status == 200
            sse = Sse(response)
            end = await sse.next()
            assert end["event"] == "error", end
            assert end["data"]["error"]["code"] == "scope_denied"
            assert (await sse.next())["event"] == "eof"
        assert len(feed.reads) == 1


@pytest.mark.parametrize("stored", [5, 0])
async def test_a_resume_seq_above_the_store_says_missed(
    tmp_path: Path, stored: int
) -> None:
    """M-2: a resume seq that the store never gave (a new store file, or an
    empty store) gives ``missed`` and starts at the live point."""
    feed = FakeFeed()
    if stored:
        fill(feed, stored)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            sse = await opened(
                client, "/radio/stream", env, agent, headers={"Last-Event-ID": "50"}
            )
            assert await sse.take(2) == [
                {
                    "event": "missed",
                    "data": {
                        "after": 50,
                        "oldest_seq": 1 if stored else None,
                        "last_seq": stored,
                    },
                },
                {"event": "live", "data": {"seq": stored}},
            ]
            fill(feed, 1)
            got = await sse.next()
            assert (got["event"], got["id"]) == ("record", str(stored + 1))


async def test_live_batch_cpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    feed = FakeFeed()
    batch = feed.commit([(HALL, record(PHONE, -60, float(n))) for n in range(2500)])
    encoded = 0
    original = radio_stream.frame

    def count(event: str, data: Any, ident: int | None = None) -> bytes:
        nonlocal encoded
        encoded += 1
        return original(event, data, ident)

    monkeypatch.setattr(radio_stream, "frame", count)
    async with stream_env(tmp_path, feed, LIVE_LIMITS) as env:
        checks = 0
        passes = radio_stream.RecordFilter.passes

        def match(rule: radio_stream.RecordFilter, view: Any, area: str | None) -> bool:
            nonlocal checks
            checks += 1
            return passes(rule, view, area)

        monkeypatch.setattr(radio_stream.RecordFilter, "passes", match)

        async def write(
            stream: radio_stream._Stream, _response: web.StreamResponse, _data: bytes
        ) -> None:
            if stream.done_seq == 2500:
                stream.stop()

        monkeypatch.setattr(env.streams, "_write", write)
        samples = []
        for _ in range(3):
            streams = [
                radio_stream._Stream(
                    str(n),
                    "records",
                    records=radio_stream.RecordFilter(
                        addresses=frozenset((PHONE, str(n))),
                        scanners=frozenset((HALL.source.upper(),)),
                    ),
                )
                for n in range(50)
            ]
            for stream in streams:
                env.streams._register(stream)
            encoded = checks = 0
            with measure() as cpu:
                env.streams._on_batch(batch)
                # Filtering the whole fan-out must not happen in the writer.
                assert checks <= 2500
                await asyncio.gather(
                    *(env.streams._pump(s, web.StreamResponse()) for s in streams)
                )
            samples.append(cpu.loop)
            assert encoded == 2500
            for stream in streams:
                assert stream.done_seq == 2500
                env.streams._unregister(stream)
        assert min(samples) < 0.050, samples


async def test_live_dispatch_has_a_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = FakeFeed()
    monkeypatch.setattr(radio_stream, "_FILTER_TURN", 1)
    async with stream_env(tmp_path, feed, LIVE_LIMITS) as env:
        streams = [
            radio_stream._Stream(str(n), "records", records=radio_stream.RecordFilter())
            for n in range(2)
        ]
        for stream in streams:
            env.streams._register(stream)
        batch = feed.commit([(HALL, record(PHONE, -60, float(n))) for n in range(2500)])
        for _ in range(5):
            env.streams._on_batch(batch)
        for stream in streams:
            assert stream.closed
            assert stream.end and stream.end[0] == "upstream_error"
            env.streams._unregister(stream)
