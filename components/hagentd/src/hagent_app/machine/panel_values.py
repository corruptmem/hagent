"""A private stream for the visible parts of a machine chat (TASK-318)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import sqlite3
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any

from aiohttp import WSMsgType, web
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from hagent_app.machine.ha_api import HAFailure, HAGateway
from hagent_app.machine.messages import parse_post
from hagent_app.redact import dumps_clean

if TYPE_CHECKING:
    from hagent_app.ha.state_cache import StateCache
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.machine.ha_api import Scoped
    from hagent_app.storage import Database
    from hagent_app.tools.registry import HARegistry

_LOG = logging.getLogger(__name__)
MAX_VISIBLE = 24
MAX_GRAPHS = 6
SOCKETS = 16
AGENT_SOCKETS = 6
PAGE_READS = 12
AGENT_READS = 24
DAY = 24
POINTS = 192
HEARTBEAT = 5.0
REFRESH = 60
CACHE_SIZE = 128
type Value = dict[str, Any]
type Key = tuple[str, int, int, str, int]


class Reference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    message: str = Field(pattern=r"^post-[a-f0-9]{32}$")
    revision: int = Field(ge=1)
    component: str = Field(max_length=128)


_REFS = TypeAdapter(list[Reference])


@dataclass(frozen=True)
class Source:
    entity: str
    hours: int


def _sources(
    conn: sqlite3.Connection, agent: str, refs: list[Reference]
) -> list[Source | None]:
    """Only the stored, open panel can name an entity or a period."""
    posts: dict[str, dict[tuple[int, str], Source]] = {}
    for ref in refs:
        if ref.message in posts:
            continue
        row = conn.execute(
            "SELECT panel FROM code_chat_posts WHERE agent_id=? AND id=?",
            (agent, parse_post(ref.message)),
        ).fetchone()
        if row and row[0]:
            panel = json.loads(row[0])
            if panel["state"] == "open":
                posts[ref.message] = {
                    (panel["revision"], c["id"]): Source(
                        c["entityId"], int(c.get("hours", 0))
                    )
                    for c in panel["a2ui"]["createSurface"]["components"]
                    if c["component"] in {"EntityState", "EntityHistory"}
                }
    return [posts.get(r.message, {}).get((r.revision, r.component)) for r in refs]


def _numeric(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except TypeError, ValueError, OverflowError:
        return False


def _samples(
    rows: list[Value], start: datetime, end: datetime
) -> list[list[Any]] | None:
    """Keep both sides of every gap, then extrema and the last state per bucket."""
    first, last = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    points: list[list[Any]] = []
    keep = {0}
    for row in rows:
        try:
            at = int(datetime.fromisoformat(row["last_changed"]).timestamp() * 1000)
        except KeyError, TypeError, ValueError, OverflowError:
            continue
        if at > last:
            continue
        raw = row.get("state")
        value = raw if _numeric(raw) else None
        if points and (value is None) != (points[-1][1] is None):
            keep.add(len(points))
        points.append([max(first, at), value])
    if len(points) <= POINTS:
        return points
    # Never join separate runs when even the gap boundaries exceed the budget.
    count = (POINTS - len(keep)) // 3
    if count < 1:
        return None
    buckets: dict[int, list[int]] = {}
    for i, (stamp, reading) in enumerate(points):
        if reading is not None:
            bucket = min(count - 1, (stamp - first) * count // (last - first))
            buckets.setdefault(bucket, []).append(i)

    def number(i: int) -> float:
        return float(points[i][1])

    for indices in buckets.values():
        keep.update((min(indices, key=number), max(indices, key=number), indices[-1]))
    return [points[i] for i in sorted(keep)]


def _hourly(rows: list[Value]) -> Value:
    """Use a single measure throughout. HA omits hours without statistics."""
    measure = next(
        (
            key
            for key in ("mean", "state", "change", "sum")
            if any(_numeric(row.get(key)) for row in rows)
        ),
        "mean",
    )
    points: list[list[Any]] = []
    hour = 3600000
    for row in rows:
        stamp = row.get("start")
        if not isinstance(stamp, int | float) or not math.isfinite(stamp):
            continue
        if points and stamp - points[-1][0] > hour:
            points.append([points[-1][0] + hour, None])
        raw = row.get(measure)
        points.append([stamp, raw if _numeric(raw) else None])
        if len(points) > POINTS:
            return {"unavailable": True}
    return {"measure": measure, "points": points}


@dataclass
class History:
    readers: dict[asyncio.Event, deque[float]] = field(default_factory=dict)
    task: asyncio.Task[None] | None = None
    expires: float = 0
    retry_at: float = 0
    data: Value = field(default_factory=lambda: {"loading": True})


@dataclass
class Budget:
    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    calls: deque[float] = field(default_factory=deque)


@dataclass
class Selection:
    calls: deque[float]
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    subscribed: dict[Key, History] = field(default_factory=dict)
    deadlines: list[float] = field(default_factory=list)
    previous: dict[int, Value | None] = field(default_factory=dict)
    last_sent: float = 0
    next_state: float = 0
    next_graph: float = 0

    def release(self) -> None:
        for history in self.subscribed.values():
            history.readers.pop(self.wake, None)

    async def wait(self, ws: web.WebSocketResponse) -> None:
        """Only a send resets the heartbeat. A busy graph can wake without one."""
        deadline = min(self.deadlines, default=math.inf)
        while not ws.closed:
            now = monotonic()
            heartbeat = self.last_sent + HEARTBEAT
            if now >= heartbeat:
                await ws.send_str("")
                self.last_sent = monotonic()
                continue
            if self.wake.is_set() or now >= deadline:
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), min(heartbeat, deadline) - now)


class PanelValues:
    """Share bounded histories across readers. Never cache a permission."""

    def __init__(
        self,
        db: Database,
        gateway: HAGateway,
        states: StateCache,
        events: ChangeEvents | None,
        registry: HARegistry | None,
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.states = states
        self.events = events
        self.registry = registry
        self.cache: dict[Key, History] = {}
        self.sockets: Counter[str] = Counter()
        self.budgets: dict[str, Budget] = {}
        self.slots = asyncio.Semaphore(4)

    async def serve(
        self, request: web.Request, agent: str, secrets: Callable[[], list[str]]
    ) -> web.WebSocketResponse:
        if self.sockets.total() >= SOCKETS or self.sockets[agent] >= AGENT_SOCKETS:
            raise web.HTTPTooManyRequests()
        self.sockets[agent] += 1
        try:
            return await self._socket(request, agent, secrets)
        finally:
            self.sockets[agent] -= 1
            if not self.sockets[agent]:
                del self.sockets[agent]

    async def _socket(
        self, request: web.Request, agent: str, secrets: Callable[[], list[str]]
    ) -> web.WebSocketResponse:
        calls: deque[float] = deque()
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8192)
        await ws.prepare(request)
        sender: asyncio.Task[None] | None = None
        try:
            async with asyncio.TaskGroup() as group:
                async for msg in ws:
                    if msg.type != WSMsgType.TEXT:
                        break
                    try:
                        refs = _REFS.validate_json(msg.data)
                    except ValidationError:
                        break
                    if not 1 <= len(refs) <= MAX_VISIBLE:
                        break
                    if sender is not None:
                        sender.cancel()
                    sender = group.create_task(
                        self._send(ws, agent, refs, secrets, calls)
                    )
                if sender is not None:
                    sender.cancel()
        finally:
            await ws.close()
        return ws

    async def _send(
        self,
        ws: web.WebSocketResponse,
        agent: str,
        refs: list[Reference],
        secrets: Callable[[], list[str]],
        calls: deque[float],
    ) -> None:
        page = Selection(calls)
        wake = page.wake
        entities: set[str] = set()
        reload = True
        sources: list[Source | None] = []

        def changed(event: ChangeEvent) -> None:
            nonlocal reload
            if event.id != agent:
                return
            if event.topic == "agents":
                self.gateway.invalidate(agent)
                wake.set()
            if event.topic == "machine_chat" and event.action in {
                "panel",
                "withdrawn",
                "cut",
                "expired",
                "posted",
                "draft",
            }:
                reload = True
                wake.set()

        with contextlib.ExitStack() as stack:
            if self.events:
                stack.callback(self.events.subscribe(changed))
            stack.callback(self.states.watch(entities, wake))
            if self.registry:
                stack.callback(self.registry.watch(wake))
            stack.callback(page.release)
            while not ws.closed:
                wake.clear()
                if reload:
                    reload = False
                    sources = await self.db.run(lambda c: _sources(c, agent, refs))
                    entities.clear()
                    entities.update(s.entity for s in sources if s)
                try:
                    scoped = await self.gateway.scoped(agent)
                except HAFailure:
                    scoped = None
                if reload:
                    continue
                # No await from the final scope and state check to send_str.
                changes = self._changes(page, scoped, sources)
                if changes:
                    frame = {
                        "refs": [refs[i].model_dump() for i in changes],
                        "values": list(changes.values()),
                    }
                    await ws.send_str(dumps_clean(frame, secrets()))
                    page.last_sent = monotonic()
                await page.wait(ws)

    def _changes(
        self, page: Selection, scoped: Scoped | None, sources: list[Source | None]
    ) -> dict[int, Value | None]:
        now = monotonic()
        old, page.subscribed = page.subscribed, {}
        page.deadlines.clear()
        changes: dict[int, Value | None] = {}
        graphs = 0
        state_after, graph_after = page.next_state, page.next_graph
        for i, source in enumerate(sources):
            graph = bool(source and source.hours)
            graphs += int(graph)
            data = self._value(scoped, source, page, graphs)
            if i in page.previous and data == page.previous[i]:
                continue
            if data is not None:
                after = graph_after if graph else state_after
                if now < after:
                    page.deadlines.append(after)
                    continue
                if not graph:
                    page.next_state = now + 0.3
                elif not data.get("loading") and not data.get("limit"):
                    page.next_graph = now + 3
            changes[i] = data
        for key in old.keys() - page.subscribed.keys():
            old[key].readers.pop(page.wake, None)
        page.previous.update(changes)
        return changes

    def _value(
        self,
        scoped: Scoped | None,
        source: Source | None,
        page: Selection,
        graphs: int,
    ) -> Value | None:
        if (
            not source
            or not scoped
            or not scoped.agent.enabled
            or not scoped.scope.can_read
        ):
            return None
        entity, hours = source.entity, source.hours
        read = scoped.scope.read
        if (
            not read.contains(entity)
            or read.in_doubt(entity)
            or not self.states.ready
            or self.states.stale
        ):
            return None
        state = self.states.get(entity)
        if not state or state.state in ("unavailable", "unknown"):
            return None
        attrs = state.attributes
        name = attrs.get("friendly_name")
        unit = attrs.get("unit_of_measurement")
        value = {
            "name": name if isinstance(name, str) and name else entity,
            "unit": unit if isinstance(unit, str) else "",
        }
        if not hours:
            value["state"] = state.state
            if attrs.get("device_class") != "timestamp":
                return value
            # A timestamp needs only the home zone, shared across the link.
            entity = ""
        elif graphs > MAX_GRAPHS:
            return {"limit": True}
        key = (scoped.agent.id, scoped.agent.version, scoped.basis.link, entity, hours)
        return self._cached(key, page, value)

    def _cached(self, key: Key, page: Selection, value: Value) -> Value:
        hours = key[-1]
        if key not in self.cache:
            if len(self.cache) >= CACHE_SIZE:
                idle = next(
                    (k for k, v in self.cache.items() if not v.readers and not v.task),
                    None,
                )
                if idle is None:
                    page.deadlines.append(monotonic() + REFRESH)
                    return {"limit": True}
                del self.cache[idle]
            self.cache[key] = History()
        history = self.cache[key]
        page.subscribed[key] = history
        history.readers[page.wake] = page.calls
        now = monotonic()
        due = max(history.expires, history.retry_at)
        if due > now:
            if hours or history.data.get("loading"):
                page.deadlines.append(due)
        elif not history.task:
            history.task = asyncio.create_task(self._load(key, history, value))
        if not hours:
            return {**value, "zone": history.data.get("zone", "UTC")}
        # A queue or rate limit can delay a refresh but cannot extend the plot.
        stale = history.expires + REFRESH
        if now >= stale:
            return {**value, "loading": True}
        if due > stale or history.task:
            page.deadlines.append(stale)
        return {**value, **history.data}

    async def close(self) -> None:
        tasks = [h.task for h in self.cache.values() if h.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _load(self, key: Key, history: History, metadata: Value) -> None:
        """One queued read per key. Scroll and multiple pages share the result."""
        agent, _, _, _, hours = key
        budget = self.budgets.setdefault(agent, Budget())
        try:
            async with budget.slots, self.slots:
                if not history.readers:
                    return
                now = monotonic()
                page = next(iter(history.readers.values()))
                for calls, limit in ((page, PAGE_READS), (budget.calls, AGENT_READS)):
                    while calls and calls[0] + REFRESH <= now:
                        calls.popleft()
                    if len(calls) >= limit:
                        # Retry on the next free place, never on a state event.
                        history.retry_at = calls[0] + REFRESH
                        return
                page.append(now)
                budget.calls.append(now)
                try:
                    async with asyncio.timeout(20):
                        data = await self._history(key)
                        # Keep the unit that belongs to the plotted readings.
                        history.data = {**metadata, **data} if hours else data
                except HAFailure, TimeoutError:
                    history.data = {"unavailable": True}
                except Exception as error:
                    # A failed background job must not start a retry loop.
                    _LOG.warning("Panel read failed (%s)", type(error).__name__)
                    history.data = {"unavailable": True}
                long_read = hours >= DAY and "points" in history.data
                history.expires = monotonic() + (300 if long_read else REFRESH)
        finally:
            history.task = None
            for wake in history.readers:
                wake.set()

    async def _history(self, key: Key) -> Value:
        agent, _, _, entity, hours = key
        zone = (await self.gateway.config()).get("time_zone") or "UTC"
        if not hours:
            return {"zone": zone}
        end = datetime.now(UTC)
        start = end - timedelta(hours=hours)
        if hours <= DAY:
            make = await self.gateway.history(
                agent,
                start.isoformat(),
                end.isoformat(),
                [entity],
                {"no_attributes": True, "significant_changes_only": False},
                panel=True,
            )
            rows = (await make()).data
            points = await asyncio.to_thread(
                _samples, rows[0] if rows else [], start, end
            )
            if points is None:
                return {"fragmented": True}
            data: Value = {"points": points}
        else:
            make = await self.gateway.statistics(
                agent,
                {
                    "statistic_ids": [entity],
                    "period": "hour",
                    "start_time": start.isoformat(),
                    "end_time": end.isoformat(),
                },
                panel=True,
            )
            data = _hourly((await make()).data.get(entity, []))
        return {**data, "zone": zone, "end": int(end.timestamp() * 1000)}
