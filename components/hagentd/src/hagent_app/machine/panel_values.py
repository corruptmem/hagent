"""A private stream for the visible parts of a machine chat (TASK-318)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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

MAX_VISIBLE = 24
DAY = 24
POINTS = 192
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


def _samples(rows: list[Value], start: datetime, end: datetime) -> list[list[Any]]:
    """Keep the last change in each time bucket. Preserve missing readings."""
    seconds = start.timestamp()
    span = (end - start).total_seconds()
    buckets: dict[int, list[Any]] = {}
    for i, row in enumerate(rows):
        try:
            at = max(seconds, datetime.fromisoformat(row["last_changed"]).timestamp())
        except KeyError, TypeError, ValueError, OverflowError:
            continue
        if at <= seconds + span:
            index = (
                i if len(rows) <= POINTS else int((at - seconds) * (POINTS - 1) / span)
            )
            buckets[index] = [int(at * 1000), row.get("state")]
    return [buckets[i] for i in sorted(buckets)]


async def _wait(
    ws: web.WebSocketResponse, wake: asyncio.Event, deadline: float | None
) -> None:
    """Let the browser detect a silent connection even with a constant state."""
    while not wake.is_set() and not ws.closed:
        delay = 5.0 if deadline is None else min(5.0, deadline - time.monotonic())
        if delay <= 0:
            return
        try:
            await asyncio.wait_for(wake.wait(), delay)
        except TimeoutError:
            await ws.send_str("")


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
        self.cache: dict[Key, tuple[float, Value]] = {}
        self.slots = asyncio.Semaphore(4)

    async def serve(
        self, request: web.Request, agent: str, secrets: Callable[[], list[str]]
    ) -> web.WebSocketResponse:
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
                    sender = group.create_task(self._send(ws, agent, refs, secrets))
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
    ) -> None:
        wake = asyncio.Event()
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
            async with asyncio.TaskGroup() as tasks:
                pending: dict[Key, asyncio.Task[None]] = {}
                previous = ""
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
                    histories: dict[Key, float] = {}
                    data = [self._value(scoped, s, histories) for s in sources]
                    needed = {k for k, expiry in histories.items() if not expiry}
                    expires = [expiry for expiry in histories.values() if expiry]
                    for key in pending.keys() - needed:
                        pending.pop(key).cancel()
                    for key in needed:
                        if key not in pending or pending[key].done():
                            pending[key] = tasks.create_task(self._load(key, wake))
                    text = dumps_clean(
                        {"refs": [r.model_dump() for r in refs], "values": data},
                        secrets(),
                    )
                    if text != previous:
                        await ws.send_str(text)
                        previous = text
                    # No state polling. Only an expired history needs another read.
                    await _wait(ws, wake, min(expires, default=None))

    def _value(
        self, scoped: Scoped | None, source: Source | None, histories: dict[Key, float]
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
            return {**value, "state": state.state}
        key = (scoped.agent.id, scoped.agent.version, scoped.basis.link, entity, hours)
        cached = self.cache.get(key)
        histories[key] = cached[0] if cached and cached[0] > time.monotonic() else 0
        # Keep the dated plot in place during its scheduled refresh.
        if cached and cached[0] + REFRESH > time.monotonic():
            return {**value, **cached[1]}
        return {**value, "loading": True}

    async def _load(self, key: Key, wake: asyncio.Event) -> None:
        async with self.slots:
            cached = self.cache.get(key)
            if not cached or cached[0] <= time.monotonic():
                try:
                    async with asyncio.timeout(20):
                        data = await self._history(key)
                except HAFailure, TimeoutError:
                    data = {"unavailable": True}
                if len(self.cache) >= CACHE_SIZE:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[key] = (time.monotonic() + REFRESH, data)
        wake.set()

    async def _history(self, key: Key) -> Value:
        agent, _, _, entity, hours = key
        self.gateway.count(agent)
        end = datetime.now(UTC)
        start = end - timedelta(hours=hours)
        if hours <= DAY:
            make = await self.gateway.history(
                agent,
                start.isoformat(),
                end.isoformat(),
                [entity],
                {"no_attributes": True},
            )
            rows = (await make()).data
            points = await asyncio.to_thread(
                _samples, rows[0] if rows else [], start, end
            )
        else:
            make = await self.gateway.statistics(
                agent,
                {
                    "statistic_ids": [entity],
                    "period": "hour",
                    "start_time": start.isoformat(),
                    "end_time": end.isoformat(),
                },
            )
            rows = (await make()).data.get(entity, [])
            points = [
                [row["start"], row.get("mean")]
                for row in rows[:POINTS]
                if "start" in row
            ]
        zone = (await self.gateway.config()).get("time_zone") or "UTC"
        return {"points": points, "zone": zone, "end": int(end.timestamp() * 1000)}
