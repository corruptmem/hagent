"""The live radio streams of the machine channel (design-machine section
5.13, TASK-254.4).

- ``GET /radio/stream``: server-sent events (SSE) of the new raw records of
  the radio store, in store seq order. A **seq** is the number that the
  store gives each record when it writes it. The order of the seqs is the
  order of the writes.
- ``GET /radio/events``: SSE of the derived events of the store
  (``device_new``, ``device_gone``, ``identity_seen``, ``identity_gone``).

``RadioStreams`` is the hub. It subscribes once to the store while a stream
is open, makes the record views once for each write, and gives each open
stream the records that pass its filters. Each stream has a bounded buffer.
When the buffer is full, the stream drops its oldest record and later
sends ``dropped`` with the count. The buffers of one agent also share one
total bound.

Resume (records only): ``Last-Event-ID`` (a seq), the query ``after`` (a
seq) or ``since`` (a time). The stream subscribes first, so the live
records go into its buffer. Then it reads the store from the resume point
in pages, up to the point where the buffer starts. It reads again what the
buffer dropped in that time. Then it sends the buffer, without the seqs that
it already read. So a resume by seq has no hole and no repeat. A resume by
``since`` starts at the last mark of the store at or before that time, so it
can repeat records of up to a few seconds: the client drops them by seq. A
stream with no resume point starts after the top seq of the store at the
subscribe. The header ``Hagent-Radio-Seq`` names this seq, so a client can
resume also when it got no record. A
resume seq above the top seq of the store (a new store file) gives
``missed`` and starts at the live point. The store keeps no derived events,
so the event stream has no resume: it sends the present devices and
identities (``present``) first.

Scope: the group ``radio`` of the current definition of the agent of the
socket (``tools.radio``), as for the other ``/radio`` paths. The check runs
at the connect, again after the stream registers (so a ``recheck`` during
the connect sees it), at each change of the definition (``recheck``), and
at most one heartbeat interval after the last check, also while data flows.
A refusal before the first byte is a JSON error of section 4. After the
first byte, the stream sends ``event: error`` with the same shape and
closes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from aiohttp import web
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.tools.audit import AuditLog

_LOG = logging.getLogger(__name__)

# Runaway limits (design-machine section 6).
# The open radio streams of one agent, both paths together.
MAX_STREAMS = 4
# A comment line after this many seconds without data. The scope check runs
# again at most this many seconds after the last check, also while data
# flows.
HEARTBEAT_SECONDS = 15.0
# The records (or events) that one stream holds for a slow reader.
STREAM_BUFFER = 5000
# The records and events that all the streams of one agent hold together.
AGENT_BUFFER = 10_000
# The records of one store read of a resume.
PAGE = 1000
# A write to a reader that does not read for this long ends the stream.
WRITE_TIMEOUT = 60.0
# The most bytes of one write: the events that wait are joined up to it.
CHUNK_BYTES = 8 * 1024
_CHUNK_RECORDS = 32
_FILTER_TURN = 2500
_DISPATCH_RECORDS = 10_000
# The values of one filter, and the longest value.
MAX_VALUES = 100
MAX_VALUE_CHARS = 200
# The longest minimum interval of a pair, in seconds.
MAX_MIN_INTERVAL = 3600.0
# The pairs that the minimum interval remembers for one stream. The oldest
# pair goes first: it can then send one record early.
MAX_PAIRS = 20_000

EVENT_KINDS = frozenset({"device_new", "device_gone", "identity_seen", "identity_gone"})
EVENT_REASONS = frozenset({"silent", "cap", "restart"})
_GONE_KINDS = frozenset({"device_gone", "identity_gone"})

type Kind = Literal["records", "events"]


class RadioFeed(Protocol):
    """The parts of the radio store (``radio/store.py``, ``RadioStore``)
    that the streams use. A read of a store that is not open raises
    ``RuntimeError``."""

    def subscribe(self, listener: Callable[[Any], None]) -> Callable[[], None]:
        """Call ``listener`` with each written ``StoredBatch``."""
        ...

    def subscribe_events(
        self, listener: Callable[[Sequence[Any]], None]
    ) -> Callable[[], None]:
        """Call ``listener`` with the ``RadioEvent`` list of each write."""
        ...

    async def records_after(self, **kwargs: Any) -> dict[str, Any]:
        """The raw records after a seq or a time."""
        ...

    async def scanners(self) -> list[dict[str, Any]]:
        """All scanners, with their area."""
        ...

    async def present(self) -> dict[str, list[dict[str, Any]]]:
        """The present devices and identities."""
        ...

    async def last_seq(self) -> int:
        """The highest seq that the store gave, 0 for an empty store."""
        ...


class StreamRefusal(Exception):  # noqa: N818 - a refusal, not only a fault
    """A refused stream. ``code`` is a code of design-machine section 4.2."""

    def __init__(
        self, code: str, message: str, *, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


# ------------------------------------------------------------------ query


class _Query(BaseModel):
    """The scalar query keys. The list keys are read apart."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    after: int | None = Field(default=None, ge=0)
    since: datetime | None = None
    min_interval: float = Field(default=0.0, ge=0.0, le=MAX_MIN_INTERVAL)
    first: bool | None = None


_RECORD_LISTS = ("address", "identity", "scanner", "area")
_EVENT_LISTS = ("kind", "identity", "address", "reason")
_RECORD_SCALARS = frozenset({"after", "since", "min_interval"})
_EVENT_SCALARS = frozenset({"first"})


def _values(items: Iterable[tuple[str, str]], key: str) -> frozenset[str] | None:
    """The values of a list key: repeated keys or a comma list. ``None``
    when the query does not name the key."""
    out: set[str] = set()
    named = False
    for name, raw in items:
        if name != key:
            continue
        named = True
        for part in raw.split(","):
            value = part.strip()
            if not value:
                continue
            if len(value) > MAX_VALUE_CHARS:
                msg = f"a {key} value has more than {MAX_VALUE_CHARS} characters"
                raise StreamRefusal("bad_request", msg)
            out.add(value)
    if not named:
        return None
    if not out or len(out) > MAX_VALUES:
        msg = f"{key} takes 1 to {MAX_VALUES} values"
        raise StreamRefusal("bad_request", msg)
    return frozenset(out)


def _upper(values: frozenset[str] | None) -> frozenset[str] | None:
    """The values in upper case: the store keeps addresses and scanner
    sources in upper case, so the case of a filter does not matter."""
    return None if values is None else frozenset(v.upper() for v in values)


@dataclass(frozen=True, slots=True)
class RecordFilter:
    """The filters of a record stream. ``None`` passes each value."""

    addresses: frozenset[str] | None = None
    identities: frozenset[str] | None = None
    scanners: frozenset[str] | None = None
    areas: frozenset[str] | None = None
    min_interval: float = 0.0

    def passes(self, view: Mapping[str, Any], area: str | None) -> bool:
        """True if the record passes each filter but the minimum interval."""
        if self.addresses is not None and view.get("address") not in self.addresses:
            return False
        if (
            self.scanners is not None
            and str(view.get("scanner") or "").upper() not in self.scanners
        ):
            return False
        if self.areas is not None and area not in self.areas:
            return False
        if self.identities is not None:
            identity = view.get("identity")
            ident = identity.get("id") if isinstance(identity, dict) else None
            if ident not in self.identities:
                return False
        return True


@dataclass(frozen=True, slots=True)
class EventFilter:
    """The filters of an event stream. ``None`` passes each value."""

    kinds: frozenset[str] | None = None
    identities: frozenset[str] | None = None
    addresses: frozenset[str] | None = None
    reasons: frozenset[str] | None = None
    first: bool | None = None

    def passes(self, event: Mapping[str, Any]) -> bool:
        if self.kinds is not None and event.get("kind") not in self.kinds:
            return False
        if (
            self.identities is not None
            and event.get("identity_id") not in self.identities
        ):
            return False
        if self.addresses is not None and event.get("address") not in self.addresses:
            return False
        kind = event.get("kind")
        # As ``radio_passes`` of the triggers: ``reason`` filters the gone
        # kinds only, and ``first`` filters ``device_new`` only.
        if (
            self.reasons is not None
            and kind in _GONE_KINDS
            and event.get("reason") not in self.reasons
        ):
            return False
        return (
            self.first is None
            or kind != "device_new"
            or bool(event.get("first")) == self.first
        )


@dataclass(frozen=True, slots=True)
class Resume:
    """Where a record stream starts. Both ``None``: live only."""

    after: int | None = None
    since: float | None = None


def _scalars(
    items: Sequence[tuple[str, str]], allowed: frozenset[str], lists: Sequence[str]
) -> _Query:
    seen: dict[str, str] = {}
    for name, value in items:
        if name in lists:
            continue
        if name not in allowed:
            raise StreamRefusal("bad_request", f"unknown query key {name!r}")
        if name in seen:
            raise StreamRefusal("bad_request", f"the query key {name} is repeated")
        seen[name] = value
    try:
        return _Query.model_validate(seen)
    except ValidationError as err:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in err.errors()
        )
        raise StreamRefusal("bad_request", detail) from None


def record_query(
    items: Sequence[tuple[str, str]], last_event_id: str | None
) -> tuple[RecordFilter, Resume]:
    """The filters and the resume point of ``GET /radio/stream``. Raise
    ``StreamRefusal`` with ``bad_request``."""
    query = _scalars(items, _RECORD_SCALARS, _RECORD_LISTS)
    lists = {key: _values(items, key) for key in _RECORD_LISTS}
    addresses = lists["address"]
    if query.after is not None and query.since is not None:
        raise StreamRefusal("bad_request", "give one of after and since")
    after = query.after
    since = None if query.since is None else query.since.timestamp()
    if last_event_id is not None and last_event_id.strip():
        # A reconnect sends the same query and the last seq: the header
        # wins over ``after`` and ``since``.
        try:
            after = int(last_event_id.strip())
        except ValueError:
            msg = "Last-Event-ID must be the seq of a record"
            raise StreamRefusal("bad_request", msg) from None
        if after < 0:
            raise StreamRefusal("bad_request", "Last-Event-ID must not be negative")
        since = None
    return (
        RecordFilter(
            addresses=_upper(addresses),
            identities=lists["identity"],
            scanners=_upper(lists["scanner"]),
            areas=lists["area"],
            min_interval=query.min_interval,
        ),
        Resume(after=after, since=since),
    )


def event_query(items: Sequence[tuple[str, str]]) -> EventFilter:
    """The filters of ``GET /radio/events``. Raise ``StreamRefusal``."""
    query = _scalars(items, _EVENT_SCALARS, _EVENT_LISTS)
    lists = {key: _values(items, key) for key in _EVENT_LISTS}
    for key, known in (("kind", EVENT_KINDS), ("reason", EVENT_REASONS)):
        unknown = sorted((lists[key] or frozenset()) - known)
        if unknown:
            msg = f"unknown {key} {', '.join(unknown)}; use {', '.join(sorted(known))}"
            raise StreamRefusal("bad_request", msg)
    return EventFilter(
        kinds=lists["kind"],
        identities=lists["identity"],
        addresses=_upper(lists["address"]),
        reasons=lists["reason"],
        first=query.first,
    )


# ----------------------------------------------------------------- frames


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


def frame(event: str, data: Any, ident: int | None = None) -> bytes:
    """One SSE event. JSON text has no line end, so one ``data`` line."""
    head = "" if ident is None else f"id: {ident}\n"
    return f"{head}event: {event}\ndata: {_json(data)}\n\n".encode()


HEARTBEAT = b": ping\n\n"


def error_frame(code: str, message: str) -> bytes:
    """The error of section 4.1 inside a stream."""
    return frame(
        "error", {"error": {"code": code, "message": message, "retry_after": None}}
    )


# ----------------------------------------------------------------- stream


@dataclass(slots=True)
class _Queued:
    seq: int
    view: dict[str, Any]
    encoded: bytes | None = None

    def data(self) -> bytes:
        if self.encoded is None:
            self.encoded = (
                frame("record", self.view, self.seq)
                if self.seq
                else frame("radio", self.view)
            )
        return self.encoded


@dataclass(eq=False)
class _Stream:
    """One open stream. The loop changes it; no lock."""

    agent_id: str
    kind: Kind
    records: RecordFilter | None = None
    events: EventFilter | None = None
    # (seq or 0, item) of each record or event that waits.
    queue: deque[_Queued] = field(default_factory=deque)
    # Dropped since the last ``dropped`` event (live mode).
    dropped: int = 0
    # Before ``live``: the highest seq that the buffer dropped. The resume
    # reads it again from the store.
    lost_upto: int = 0
    # The first seq of the first write after the subscribe.
    first_live: int | None = None
    live: bool = True
    # The highest seq that the stream sent or passed over.
    done_seq: int = 0
    pairs: OrderedDict[tuple[str, str], float] = field(default_factory=OrderedDict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    end: tuple[str, str] | None = None
    closed: bool = False
    task: asyncio.Task[Any] | None = None
    writing: bool = False
    # The monotonic time of the last scope check.
    checked: float = field(default_factory=time.monotonic)

    def stop(self, code: str | None = None, message: str = "") -> None:
        """End the stream. With a code, the stream sends it as an error
        first, unless a write blocks: then the handler is cancelled, because
        the reader does not read and an error frame would wait too."""
        if self.closed:
            return
        self.closed = True
        if code is not None:
            self.end = (code, message)
        self.wake.set()
        if self.writing and self.task is not None:
            self.task.cancel()

    def min_interval_passes(self, view: Mapping[str, Any]) -> bool:
        assert self.records is not None  # noqa: S101 - a record stream
        interval = self.records.min_interval
        if interval <= 0:
            return True
        key = (str(view.get("scanner")), str(view.get("address")))
        at = view.get("time")
        t = float(at) if isinstance(at, (int, float)) else 0.0
        last = self.pairs.get(key)
        if last is not None and t - last < interval:
            return False
        self.pairs[key] = t
        self.pairs.move_to_end(key)
        while len(self.pairs) > MAX_PAIRS:
            self.pairs.popitem(last=False)
        return True


@dataclass
class _Agent:
    streams: set[_Stream] = field(default_factory=set)
    # The records and events that wait in all streams of the agent.
    held: int = 0
    catch_up: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(frozen=True, slots=True)
class StreamLimits:
    """The limits of the streams (design-machine section 6)."""

    max_streams: int = MAX_STREAMS
    heartbeat: float = HEARTBEAT_SECONDS
    stream_buffer: int = STREAM_BUFFER
    agent_buffer: int = AGENT_BUFFER
    page: int = PAGE
    write_timeout: float = WRITE_TIMEOUT


class RadioStreams:
    """The hub of the radio streams. See the module text.

    ``feed`` returns the store, or ``None`` while it does not exist.
    ``audit`` returns the audit log, or ``None``."""

    def __init__(
        self,
        feed: Callable[[], RadioFeed | None],
        reader: AgentReader,
        audit: Callable[[], AuditLog | None] = lambda: None,
        limits: StreamLimits | None = None,
    ) -> None:
        self._feed = feed
        self._reader = reader
        self._audit = audit
        self.limits = limits or StreamLimits()
        self._agents: dict[str, _Agent] = {}
        self._areas: dict[str, str | None] = {}
        self._batches: deque[tuple[int, Iterator[None]]] = deque()
        self._pending = 0
        self._dispatch: asyncio.Handle | None = None
        self._unsubscribe: list[Callable[[], None]] = []
        self._subscribed: RadioFeed | None = None
        self._checks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------ facts

    def open_count(self, agent_id: str) -> int:
        entry = self._agents.get(agent_id)
        return 0 if entry is None else len(entry.streams)

    def held(self, agent_id: str) -> int:
        entry = self._agents.get(agent_id)
        return 0 if entry is None else entry.held

    # ------------------------------------------------------------ scope

    @staticmethod
    def permitted(agent: Agent | None) -> tuple[str, str] | None:
        """``None`` when the agent may stream, else the code and the text.
        The same predicate as the ``tool_off`` check of the executor."""
        if agent is None:
            return "not_found", "the agent does not exist"
        if not agent.definition.tools.enabled("radio"):
            return (
                "scope_denied",
                "the definition does not turn on the group radio (tools.radio)",
            )
        return None

    async def check(self, agent_id: str) -> tuple[str, str] | None:
        """The scope check of the current definition."""
        return self.permitted(await self._reader.get(agent_id))

    async def _check_registered(self, stream: _Stream) -> tuple[str, str] | None:
        """The scope check of a stream that is registered. ``recheck`` can
        end the stream during the read."""
        try:
            refusal = await self.check(stream.agent_id)
        except Exception:
            _LOG.exception("radio stream scope check of %s failed", stream.agent_id)
            refusal = ("upstream_error", "the scope check failed")
        stream.checked = time.monotonic()
        if refusal is None and stream.closed:
            # A close with no code: the channel closes.
            refusal = stream.end or ("radio_unavailable", "the channel closed")
        return refusal

    async def _check_due(self, stream: _Stream) -> bool:
        """Check the scope when one heartbeat interval passed since the
        last check. ``False`` when the stream ended (a refusal stops it)."""
        if time.monotonic() - stream.checked < self.limits.heartbeat:
            return not stream.closed
        try:
            refusal = await self.check(stream.agent_id)
        except Exception:
            # A failed read is not a refusal: the next interval and each
            # definition change check again.
            _LOG.exception("radio stream scope check failed")
            refusal = None
        stream.checked = time.monotonic()
        if refusal is not None:
            stream.stop(*refusal)
        return not stream.closed

    def recheck(self, agent_id: str) -> None:
        """The definition of ``agent_id`` changed: check its open streams
        again and end each one that the new definition does not permit."""
        if not self.open_count(agent_id):
            return
        task = asyncio.get_running_loop().create_task(self._recheck(agent_id))
        self._checks.add(task)
        task.add_done_callback(self._checks.discard)

    async def _recheck(self, agent_id: str) -> None:
        try:
            refusal = await self.check(agent_id)
        except Exception:
            _LOG.exception("radio stream scope check of %s failed", agent_id)
            refusal = ("upstream_error", "the scope check failed")
        if refusal is not None:
            self.end_agent(agent_id, *refusal)

    def end_agent(self, agent_id: str, code: str, message: str) -> None:
        entry = self._agents.get(agent_id)
        for stream in list(entry.streams if entry else ()):
            stream.stop(code, message)

    def close_agent(self, agent_id: str) -> None:
        """End the streams of an agent with no error (the channel closes)."""
        entry = self._agents.get(agent_id)
        for stream in list(entry.streams if entry else ()):
            stream.stop()

    async def _audit_open(
        self, agent: Agent | None, agent_id: str, path: str, query: str
    ) -> int | None:
        log = self._audit()
        if log is None:
            return None
        call = AuditCall(
            agent_id=agent_id,
            agent_version=0 if agent is None else agent.version,
            invocation_id=None,
            tool=f"channel:{path}",
            level="radio",
            request={"query": query},
            origin=MACHINE_ORIGIN,
            code_read=True,
        )
        try:
            refusal = self.permitted(agent)
            if refusal is not None:
                await log.denied(call, *refusal)
                return None
            return await log.begin(call)
        except Exception:
            _LOG.exception("cannot record a radio stream of %s", agent_id)
            return None

    async def _audit_close(self, row: int | None, error: str | None) -> None:
        log = self._audit()
        if log is None or row is None:
            return
        with contextlib.suppress(Exception):
            await log.finish(row, "error" if error else "ok", error=error)

    # ------------------------------------------------------------- feed

    def _subscribe(self, feed: RadioFeed) -> None:
        if self._subscribed is feed:
            return
        self._drop_subscription()
        self._subscribed = feed
        self._unsubscribe = [
            feed.subscribe(self._on_batch),
            feed.subscribe_events(self._on_events),
        ]

    def _drop_subscription(self) -> None:
        for undo in self._unsubscribe:
            with contextlib.suppress(Exception):
                undo()
        self._unsubscribe = []
        self._subscribed = None
        self._clear_batches()

    def _clear_batches(self) -> None:
        self._batches.clear()
        self._pending = 0
        if self._dispatch is not None:
            self._dispatch.cancel()
            self._dispatch = None

    def _streams(self, kind: Kind) -> list[_Stream]:
        return [
            s
            for entry in self._agents.values()
            for s in entry.streams
            if s.kind == kind and not s.closed
        ]

    def _on_batch(self, batch: Any) -> None:
        streams = self._streams("records")
        if not streams or not batch.records:
            return
        count = len(batch.records)
        if self._pending + count > _DISPATCH_RECORDS:
            # The store keeps the records. Readers can resume by sequence.
            self._clear_batches()
            for stream in streams:
                stream.stop("upstream_error", "radio streams cannot keep up")
            return
        first = int(batch.records[0][0])
        for stream in streams:
            if stream.first_live is None:
                stream.first_live = first
        self._pending += count
        self._batches.append((count, self._distribute(batch, streams)))
        if self._dispatch is None:
            self._advance()

    def _advance(self) -> None:
        """Finish a batch before the next. Give other callbacks a turn."""
        self._dispatch = None
        count, batch = self._batches[0]
        try:
            next(batch)
        except StopIteration:
            self._batches.popleft()
            self._pending -= count
        if self._batches:
            self._dispatch = asyncio.get_running_loop().call_soon(self._advance)

    def _distribute(self, batch: Any, streams: list[_Stream]) -> Iterator[None]:
        for _seq, scanner, _record in batch.records:
            self._areas[scanner.source] = scanner.area_id
        views = [_Queued(int(v["seq"]), v) for v in batch.views()]
        work = 0
        for stream in streams:
            if work and work + len(views) > _FILTER_TURN:
                yield
                work = 0
            if stream.closed:
                continue
            assert stream.records is not None  # noqa: S101 - a record stream
            passed = [
                item
                for item in views
                if stream.records.passes(
                    item.view, self._areas.get(str(item.view.get("scanner")))
                )
            ]
            self._offer(stream, passed)
            work += len(views)

    def _on_events(self, events: Sequence[Any]) -> None:
        streams = self._streams("events")
        if not streams or not events:
            return
        dicts = [e.as_dict() if hasattr(e, "as_dict") else dict(e) for e in events]
        for stream in streams:
            assert stream.events is not None  # noqa: S101 - an event stream
            self._offer(
                stream, [_Queued(0, d) for d in dicts if stream.events.passes(d)]
            )

    def _offer(self, stream: _Stream, items: list[_Queued]) -> None:
        if not items:
            return
        entry = self._agents[stream.agent_id]
        limits = self.limits
        if (
            len(stream.queue) + len(items) <= limits.stream_buffer
            and entry.held + len(items) <= limits.agent_buffer
        ):
            stream.queue.extend(items)
            entry.held += len(items)
            stream.wake.set()
            return
        for item in items:
            stream.queue.append(item)
            entry.held += 1
            if len(stream.queue) > limits.stream_buffer:
                self._drop_oldest(entry, stream)
            if entry.held > limits.agent_buffer:
                # The fullest stream of the agent gives way, so that one slow
                # stream cannot starve the others (a trigger feed).
                fullest = max(entry.streams, key=lambda s: len(s.queue))
                self._drop_oldest(entry, fullest)
        stream.wake.set()

    @staticmethod
    def _drop_oldest(entry: _Agent, stream: _Stream) -> None:
        if not stream.queue:
            return
        seq = stream.queue.popleft().seq
        entry.held -= 1
        if stream.live:
            stream.dropped += 1
            stream.wake.set()
        else:
            stream.lost_upto = max(stream.lost_upto, seq)

    def _take(self, stream: _Stream) -> _Queued:
        item = stream.queue.popleft()
        self._agents[stream.agent_id].held -= 1
        return item

    # ----------------------------------------------------------- serve

    def _register(self, stream: _Stream) -> None:
        entry = self._agents.setdefault(stream.agent_id, _Agent())
        entry.streams.add(stream)

    def _unregister(self, stream: _Stream) -> None:
        stream.closed = True
        entry = self._agents.get(stream.agent_id)
        if entry is None:
            return
        entry.streams.discard(stream)
        entry.held -= len(stream.queue)
        stream.queue.clear()
        if not entry.streams:
            del self._agents[stream.agent_id]
        if not self._agents:
            self._drop_subscription()

    def _capacity(self, agent_id: str, feed: RadioFeed | None) -> StreamRefusal | None:
        """The refusal of a stream past the limit, or with no store."""
        if self.open_count(agent_id) >= self.limits.max_streams:
            msg = f"more than {self.limits.max_streams} radio streams of one agent"
            return StreamRefusal("rate_limited", msg, retry_after=1)
        if feed is None:
            return StreamRefusal("radio_unavailable", "the radio store does not run")
        return None

    async def _admit(
        self, request: web.Request, agent_id: str, kind: Kind
    ) -> tuple[_Stream, Resume, int | None, RadioFeed]:
        """Parse the query and run the checks of the connect. Raise
        ``StreamRefusal``."""
        items = list(request.query.items())
        if kind == "records":
            records, resume = record_query(items, request.headers.get("Last-Event-ID"))
            stream = _Stream(agent_id, kind, records=records)
        else:
            stream = _Stream(agent_id, kind, events=event_query(items))
            resume = Resume()
        agent = await self._reader.get(agent_id)
        row = await self._audit_open(
            agent, agent_id, request.path, request.query_string
        )
        refusal = self.permitted(agent)
        if refusal is not None:
            raise StreamRefusal(*refusal)
        feed = self._feed()
        failure = self._capacity(agent_id, feed)
        if failure is not None or feed is None:
            failure = failure or StreamRefusal("radio_unavailable", "no store")
            await self._audit_close(row, failure.code)
            raise failure
        return stream, resume, row, feed

    async def open(
        self,
        request: web.Request,
        agent_id: str,
        kind: Kind,
        error: Callable[..., web.Response],
        record: str | None = None,
    ) -> web.StreamResponse:
        """Serve one stream. ``error`` builds a hagent error response.
        ``record`` is the ID of the record of the request (header
        ``Hagent-Request``)."""
        try:
            stream, resume, row, feed = await self._admit(request, agent_id, kind)
        except StreamRefusal as err:
            return error(err.code, err.message, retry_after=err.retry_after)
        stream.task = asyncio.current_task()
        stream.live = resume.after is None and resume.since is None
        self._register(stream)
        # Check again: a definition change during the connect awaits ran
        # ``recheck`` before the stream registered, so ``recheck`` did not
        # see it. From here on, ``recheck`` sees the stream.
        refusal = await self._check_registered(stream)
        if refusal is not None:
            self._unregister(stream)
            await self._audit_close(row, refusal[0])
            return error(*refusal)
        self._subscribe(feed)
        failure: str | None = None
        response: web.StreamResponse | None = None
        try:
            if stream.kind == "records" and stream.live:
                # No other task runs between the subscribe and this read. A write
                # that the store gave a seq before it can still come to
                # ``_on_batch``: the stream does not send it, so the stream and a
                # resume after this seq have the same records.
                stream.done_seq = await feed.last_seq()
                place = {"Hagent-Radio-Seq": str(stream.done_seq)}
            else:
                place = {}
            start = await self._start(feed, stream)
            response = web.StreamResponse(
                headers={
                    "Content-Type": "text/event-stream",
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    **place,
                }
            )
            # The middleware sets this header only on an answer that is not
            # sent yet (section 3.4).
            if record is not None:
                response.headers["Hagent-Request"] = record
            await response.prepare(request)
            failure = await self._serve(feed, stream, response, start, resume)
        except RuntimeError:
            failure = "radio_unavailable"
        except StreamRefusal as err:
            failure = err.code
        except asyncio.CancelledError:
            failure = stream.end[0] if stream.end else "closed"
            raise
        finally:
            self._unregister(stream)
            await self._audit_close(row, failure)
        if response is None:
            return error(failure or "radio_unavailable", "the radio store is not open")
        return response

    async def _start(self, feed: RadioFeed, stream: _Stream) -> list[bytes]:
        """The first frames: the present set of an event stream. Also
        fills the area of each scanner for an area filter."""
        if stream.kind == "events":
            present = await feed.present()
            return [frame("present", present)]
        assert stream.records is not None  # noqa: S101 - a record stream
        if stream.records.areas is not None:
            for scanner in await feed.scanners():
                source = scanner.get("source")
                if isinstance(source, str):
                    self._areas[source] = scanner.get("area_id")
        else:
            # A cheap check that the store is open: ``present`` raises.
            await feed.present()
        return []

    async def _write(
        self, stream: _Stream, response: web.StreamResponse, data: bytes
    ) -> None:
        stream.writing = True
        try:
            async with asyncio.timeout(self.limits.write_timeout):
                await response.write(data)
        finally:
            stream.writing = False

    async def _serve(
        self,
        feed: RadioFeed,
        stream: _Stream,
        response: web.StreamResponse,
        start: list[bytes],
        resume: Resume,
    ) -> str | None:
        """Send until the stream ends. Return the error code, if any."""
        try:
            if start:
                await self._write(stream, response, b"".join(start))
            if not stream.live:
                await self._catch_up(feed, stream, response, resume)
                if not stream.closed:
                    await self._write(
                        stream, response, frame("live", {"seq": stream.done_seq})
                    )
            await self._pump(stream, response)
        except ConnectionError, TimeoutError:
            return "closed"
        except RuntimeError:
            stream.end = ("radio_unavailable", "the radio store is not open")
        if stream.end is not None:
            with contextlib.suppress(ConnectionError, TimeoutError):
                await self._write(stream, response, error_frame(*stream.end))
            return stream.end[0]
        return None

    async def _catch_up(
        self,
        feed: RadioFeed,
        stream: _Stream,
        response: web.StreamResponse,
        resume: Resume,
    ) -> None:
        """Send the stored records from the resume point, then switch the
        stream to live. One resume of an agent reads the store at a time;
        the lock does not cover the writes, so a slow reader does not hold
        the other resumes of the agent."""
        assert stream.records is not None  # noqa: S101 - a record stream
        lock = self._agents[stream.agent_id].catch_up
        cursor = resume.after
        since = resume.since
        first = True
        while await self._check_due(stream):
            kwargs: dict[str, Any] = {"limit": self.limits.page}
            if cursor is None:
                kwargs["since"] = since
            else:
                kwargs["after_seq"] = cursor
            async with lock:
                page = await feed.records_after(**kwargs)
                top = await feed.last_seq() if first else None
            if stream.closed:
                # The scope went (or the channel closed) during the read:
                # send nothing of this page.
                break
            rows: list[dict[str, Any]] = page.get("records") or []
            if first:
                first = False
                missed = self._missed(page, rows, resume, top)
                if missed is not None:
                    await self._write(stream, response, frame("missed", missed))
                if cursor is None:
                    cursor = int(rows[0]["seq"]) - 1 if rows else int(page["last_seq"])
                if top is not None and cursor > top:
                    # A seq the store never gave (a new store file): start at
                    # the live point, or each live record has a lower seq.
                    cursor = top
                    rows = []
                    page = {"last_seq": top}
                stream.done_seq = cursor
            chunk = self._render(stream, rows)
            if chunk:
                await self._write(stream, response, chunk)
            cursor = int(page["last_seq"])
            stream.done_seq = max(stream.done_seq, cursor)
            reached = len(rows) < self.limits.page or (
                stream.first_live is not None and cursor >= stream.first_live - 1
            )
            if reached and stream.lost_upto <= cursor:
                break
        stream.live = True

    @staticmethod
    def _missed(
        page: Mapping[str, Any],
        rows: list[dict[str, Any]],
        resume: Resume,
        top: int | None,
    ) -> dict[str, Any] | None:
        """The ``missed`` event when the resume point is older than the
        oldest stored record, or a seq above the top seq of the store (a
        new store file), else ``None``."""
        oldest = page.get("oldest_seq")
        if resume.after is not None and top is not None and resume.after > top:
            return {"after": resume.after, "oldest_seq": oldest, "last_seq": top}
        if page.get("missed"):
            return {"after": resume.after, "oldest_seq": oldest}
        if (
            resume.since is not None
            and rows
            and rows[0].get("seq") == oldest
            and isinstance(rows[0].get("time"), (int, float))
            and float(rows[0]["time"]) > resume.since
        ):
            return {"since": resume.since, "oldest_seq": oldest}
        return None

    def _render(self, stream: _Stream, rows: Iterable[dict[str, Any]]) -> bytes:
        """The frames of the stored records that pass, after ``done_seq``."""
        assert stream.records is not None  # noqa: S101 - a record stream
        parts: list[bytes] = []
        for row in rows:
            seq = int(row["seq"])
            if seq <= stream.done_seq:
                continue
            stream.done_seq = seq
            if not stream.records.passes(
                row, self._areas.get(str(row.get("scanner")))
            ) or not stream.min_interval_passes(row):
                continue
            parts.append(frame("record", row, seq))
        return b"".join(parts)

    def _next_chunk(self, stream: _Stream) -> bytes:
        """The frames that wait, up to ``CHUNK_BYTES``."""
        parts: list[bytes] = []
        size = 0
        if stream.dropped:
            parts.append(frame("dropped", {"count": stream.dropped}))
            stream.dropped = 0
        for _ in range(_CHUNK_RECORDS):
            if not stream.queue or size >= CHUNK_BYTES:
                break
            item = self._take(stream)
            if stream.kind == "records":
                if item.seq <= stream.done_seq:
                    continue
                stream.done_seq = item.seq
                if not stream.min_interval_passes(item.view):
                    continue
            data = item.data()
            parts.append(data)
            size += len(data)
        return b"".join(parts)

    async def _pump(self, stream: _Stream, response: web.StreamResponse) -> None:
        """Send what waits. The scope check runs by time, also while data
        flows (``_check_due``); a heartbeat goes out after one interval
        without data."""
        while await self._check_due(stream):
            chunk = self._next_chunk(stream)
            if chunk:
                await self._write(stream, response, chunk)
                await asyncio.sleep(0)
                continue
            stream.wake.clear()
            if stream.queue or stream.dropped or stream.closed:
                await asyncio.sleep(0)
                continue
            try:
                async with asyncio.timeout(self.limits.heartbeat):
                    await stream.wake.wait()
            except TimeoutError:
                if await self._check_due(stream):
                    await self._write(stream, response, HEARTBEAT)

    async def stop(self) -> None:
        """End every stream and the subscription (the app stops)."""
        for entry in list(self._agents.values()):
            for stream in list(entry.streams):
                stream.stop()
        for task in list(self._checks):
            task.cancel()
        self._drop_subscription()


__all__ = [
    "EVENT_KINDS",
    "EVENT_REASONS",
    "HEARTBEAT",
    "EventFilter",
    "RadioFeed",
    "RadioStreamRoutes",
    "RadioStreams",
    "RecordFilter",
    "Resume",
    "StreamLimits",
    "StreamRefusal",
    "error_frame",
    "event_query",
    "frame",
    "record_query",
]


class RadioStreamRoutes:
    """``GET /radio/stream`` and ``GET /radio/events`` of one channel.
    ``error`` builds a hagent error response (``channel.channel_error``).
    At the close of the channel, its streams end at once: an open stream
    must not hold the close."""

    def __init__(
        self,
        streams: RadioStreams,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
        agent_id: str,
        record_of: Callable[[web.Request], str | None] = lambda _r: None,
    ) -> None:
        self._streams = streams
        self._error = error
        self._agent_of = agent_of
        self._agent_id = agent_id
        self._record_of = record_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/radio/stream", self._records)
        app.router.add_get("/radio/events", self._events)
        app.on_shutdown.append(self._shutdown)

    async def _shutdown(self, _app: web.Application) -> None:
        self._streams.close_agent(self._agent_id)

    async def _records(self, request: web.Request) -> web.StreamResponse:
        return await self._streams.open(
            request,
            self._agent_of(request),
            "records",
            self._error,
            self._record_of(request),
        )

    async def _events(self, request: web.Request) -> web.StreamResponse:
        return await self._streams.open(
            request,
            self._agent_of(request),
            "events",
            self._error,
            self._record_of(request),
        )
