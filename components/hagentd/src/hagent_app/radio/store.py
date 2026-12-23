"""The radio store (TASK-254.2): the radio records of the link on disk.

The store replaces the in-memory sink of TASK-254.1. It keeps:

- the raw records for the raw window (``raw_window_minutes``);
- a minute row for each scanner, device and minute for the long window
  (``long_window_days``): the RSSI sum, count, minimum and maximum, and the
  last payload;
- each device (address) with its first and last time, its resolved
  identity and the last RSSI of each scanner that heard it;
- each scanner with its HA device and area;
- each run of the store (a session), so that a gap shows.

``hagent_app.radio.schema`` defines the file. ``hagent_app.radio.reader``
holds the read queries.

Threads:

- ``add`` runs on the event loop (the link handler). It only appends the
  batch to a bounded buffer. When the buffer is full, it drops the batch,
  counts it and logs once a minute.
- One writer thread owns the write connection. Each ``flush_seconds`` it
  writes the buffer in one transaction and computes the derived events.
  Each ``RETENTION_EVERY_SECONDS`` it runs one round of retention (one
  transaction of small deletes) and checks the disk cap.
- The reads run on two reader threads with their own connections.
- After each write, the loop gets the written records (``StoredBatch``)
  and the derived events through ``call_soon_threadsafe``. The listeners
  run on the loop and must return at once. The store keeps no queue for
  them.

Derived events (``RadioEvent``):

- ``device_new``: the store hears an address that is not present. ``first``
  is true when the store has no earlier record of it.
- ``device_gone``: a present address had no record for
  ``gone_after_seconds`` (reason ``silent``), the present set reached its
  cap (``cap``), or the address was present at the last stop and the
  store started again after ``gone_after_seconds`` (``restart``).
  ``last_seen`` is the time of its last record. While the link to HA is
  down, the ``silent`` sweep waits. When the link comes back, each present
  device gets one ``gone_after_seconds`` from that time first
  (``link_state``).
- ``identity_seen``: the first present address of a resolved identity.
- ``identity_gone``: the last present address of an identity goes.

The ``restart`` events go to each event listener that subscribes in the
first ``STARTUP_EVENTS_SECONDS`` after the open. ``present()`` gives the
present devices and identities at any time: a listener reads it when it
subscribes.

Gaps: the time between two sessions is a gap. Inside a session, the store
writes a gap row when the link is down (``link_state``), when the write
buffer drops records, and when a write fails (``schema`` "Gap row").

Caps:

- Disk: the used size of the file (its pages less the free pages). The
  WAL file is not part of it: ``journal_size_limit`` bounds it. Over
  ``disk_cap_mb``, each step deletes from the kind with the older data:
  the oldest minute rows while they are older than the oldest raw record,
  else the oldest raw records. So a cap that is too small for the raw
  window deletes the long-window minute rows first. No step deletes the
  data of the last ``RAW_FLOOR_SECONDS``. The devices and the payloads go
  when no kept data is older than them. The store logs the deletes once a
  minute. A file does not get smaller when rows go: the store gives free
  pages back to the disk in small steps (incremental vacuum).
- Memory: ``memory_cap_mb`` sizes the SQLite page caches, the write
  buffer and the caches of the writer (``Budget``). Each has a fixed
  bound, so memory stays flat when the data grows. The results of the
  reads are not part of it: ``reader.MAX_ROWS`` bounds one result.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.radio import RadioBatch, RadioConfig, Scanner
from hagent_app.radio import reader as queries
from hagent_app.radio.schema import connect, open_writer

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

STORE_DIR = "radio"
STORE_FILE = "radio.sqlite"
MIB = 1024 * 1024
# Over the disk cap, no delete touches the data of this last window.
RAW_FLOOR_SECONDS = 60.0
# The writer writes the minute rows, the pairs and the device times from
# memory this often. Each write touches one page for each active device,
# so a write each second wrote about 3 MB a second at the live rate.
AGGREGATE_SECONDS = 60.0
# A raw record can reach the store this much after its advert time (one
# constant for the store and the reader).
RAW_LATE_SECONDS = queries.RAW_LATE_SECONDS
# The writer writes a mark at most this often. The reads by time need only
# coarse marks, and each mark is one more page write.
MARK_SECONDS = 5.0
# The restart events go to the event listeners that subscribe this soon
# after the open.
STARTUP_EVENTS_SECONDS = 60.0
# The most gap rows that wait for their write; more merge into the last.
PENDING_GAPS = 100
# The writer refreshes the last use of a cached payload this often. The
# payload retention keeps a margin of one hour over it.
PAYLOAD_TOUCH_SECONDS = 600.0
PAYLOAD_MARGIN_SECONDS = 3600.0
# The longest time of one retention round after a write.
RETENTION_BUDGET_SECONDS = 0.15
# The writer thread runs a retention round this often. Each round is one
# commit: a round each second wrote the same B-tree pages each second.
RETENTION_EVERY_SECONDS = 10.0
RAW_CHUNK = 20_000
ROW_CHUNK = 2000
# The memory estimates of the budget (measured in the tests: about 1.3 KB
# for a parsed link record, about 200 bytes for a cache entry).
RECORD_BYTES = 1500
CACHE_ENTRY_BYTES = 200
LOG_EVERY_SECONDS = 60.0
# The stop of the app waits 5 s for each component (COMPONENT_STOP_SECONDS).
STOP_JOIN_SECONDS = 3.5
READ_STOP_SECONDS = 1.0

EventKind = Literal["device_new", "device_gone", "identity_seen", "identity_gone"]


@dataclass(frozen=True, slots=True)
class Budget:
    """The bounds that ``memory_cap_mb`` gives.

    A quarter of the cap goes to the page cache of the writer, a quarter to
    the two readers, a quarter to the write buffer and a quarter to the
    caches of the writer: half of it to the pending aggregates
    (``bucket_cap``), a quarter to the address cache and an eighth each to
    the payload cache and the present devices.
    """

    writer_cache_kib: int
    reader_cache_kib: int
    buffer_records: int
    address_cache: int
    payload_cache: int
    present_cap: int
    bucket_cap: int

    @classmethod
    def of(cls, memory_cap_mb: int) -> Budget:
        total = max(8, int(memory_cap_mb)) * MIB
        quarter = total // 4
        return cls(
            writer_cache_kib=quarter // 1024,
            reader_cache_kib=quarter // 2 // 1024,
            buffer_records=max(1000, quarter // RECORD_BYTES),
            address_cache=max(1000, quarter // 4 // CACHE_ENTRY_BYTES),
            payload_cache=max(1000, quarter // 8 // CACHE_ENTRY_BYTES),
            present_cap=max(1000, quarter // 8 // CACHE_ENTRY_BYTES),
            bucket_cap=max(1000, quarter // 2 // CACHE_ENTRY_BYTES),
        )


@dataclass(frozen=True, slots=True)
class RadioEvent:
    """One derived event of the store (see the module text)."""

    kind: EventKind
    at: float
    address: str | None = None
    identity_id: str | None = None
    identity_name: str | None = None
    first: bool = False
    reason: str | None = None
    # The time of the last record of the address (``device_gone`` and
    # ``identity_gone``); ``at`` is the time of the sweep.
    last_seen: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class StoredBatch:
    """The records of one write, with their seq, in seq order.

    Each listener gets the same record dicts: a listener must not change
    them."""

    written_at: float
    records: Sequence[tuple[int, Scanner, dict[str, Any]]]

    @property
    def first_seq(self) -> int:
        return self.records[0][0]

    @property
    def last_seq(self) -> int:
        return self.records[-1][0]

    def views(self) -> list[dict[str, Any]]:
        """The records in the shape of ``reader.records_after``."""
        out = []
        for seq, scanner, record in self.records:
            view = {
                "seq": seq,
                "scanner": scanner.source,
                "address": record["address"],
                "rssi": record["rssi"],
                "time": record["time"],
            }
            for key in queries.PAYLOAD_FIELDS:
                view[key] = record.get(key)
            view["identity"] = _identity_of(record)
            out.append(view)
        return out


BatchListener = Callable[[StoredBatch], None]
EventListener = Callable[[Sequence[RadioEvent]], None]


def _identity_of(record: dict[str, Any]) -> dict[str, Any] | None:
    identity = record.get("identity")
    if isinstance(identity, dict) and isinstance(identity.get("id"), str):
        name = identity.get("name")
        return {"id": identity["id"], "name": name if isinstance(name, str) else None}
    return None


def _payload_text(record: dict[str, Any]) -> str:
    value = {key: record.get(key) for key in queries.PAYLOAD_FIELDS}
    value["identity"] = _identity_of(record)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
    )


def _payload_hash(text: str) -> int:
    digest = hashlib.blake2b(text.encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _payload_seen(data: str) -> _Seen | None:
    """The name, the manufacturer IDs and the identity of a stored
    payload."""
    try:
        value = json.loads(data)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    seen = _Seen("", 0.0, 0.0)
    name = value.get("name")
    if isinstance(name, str) and name:
        seen.name = name
    seen.manufacturers = _manufacturers(value)
    seen.identity = _identity_of(value)
    return seen


def _manufacturers(record: dict[str, Any]) -> str:
    data = record.get("manufacturer_data")
    if not isinstance(data, dict) or not data:
        return ""
    ids = sorted(int(key) for key in data if isinstance(key, str) and key.isdigit())
    return "," + ",".join(str(i) for i in ids) + "," if ids else ""


@dataclass(slots=True)
class _Seen:
    """One address in one write."""

    kind: str
    first_t: float
    last_t: float
    name: str | None = None
    manufacturers: str = ""
    identity: dict[str, Any] | None = None

    def merge(self, other: _Seen) -> None:
        self.first_t = min(self.first_t, other.first_t)
        self.last_t = max(self.last_t, other.last_t)
        self.name = other.name or self.name
        self.manufacturers = other.manufacturers or self.manufacturers
        self.identity = other.identity or self.identity


def _upper(
    records: list[tuple[str, Scanner, dict[str, Any]]],
) -> list[tuple[str, Scanner, dict[str, Any]]]:
    """The records with the scanner source and the address in upper case
    (TASK-254.3 M-5). HA gives upper-case MAC addresses; a source that gives
    lower case gets the same device and scanner rows. The reads compare in
    upper case too."""
    scanners: dict[str, Scanner] = {}
    out: list[tuple[str, Scanner, dict[str, Any]]] = []
    for kind, scanner, record in records:
        known = scanners.get(scanner.source)
        if known is None:
            source = scanner.source.upper()
            known = (
                scanner if source == scanner.source else replace(scanner, source=source)
            )
            scanners[scanner.source] = known
        address = record["address"]
        upper = address.upper()
        if upper != address:
            record = {**record, "address": upper}  # noqa: PLW2901 - a copy
        out.append((kind, known, record))
    return out


def _seen_by_address(
    records: list[tuple[str, Scanner, dict[str, Any]]],
) -> dict[str, _Seen]:
    """Each address of one write: its times, and the last name, manufacturer
    IDs and identity in its records."""
    latest: dict[str, _Seen] = {}
    for kind, _scanner, record in records:
        t = float(record["time"])
        address = record["address"]
        seen = latest.get(address)
        if seen is None:
            seen = latest[address] = _Seen(kind, t, t)
        seen.first_t = min(seen.first_t, t)
        seen.last_t = max(seen.last_t, t)
        name = record.get("name")
        if isinstance(name, str) and name:
            seen.name = name
        manufacturers = _manufacturers(record)
        if manufacturers:
            seen.manufacturers = manufacturers
        identity = _identity_of(record)
        if identity is not None:
            seen.identity = identity
    return latest


@dataclass(slots=True)
class _Present:
    # The time of the last write with a record of the device: the sweep
    # order. ``last_seen`` is the time of its last record.
    last_at: float
    identity_id: str | None
    identity_name: str | None
    address: str
    last_seen: float


class Presence:
    """The present devices and identities, with a cap, for the derived
    events. The order is the order of the last write (the oldest first).

    The writer thread changes it under ``lock``; ``snapshot`` reads a copy
    under the same lock from another thread."""

    def __init__(self, cap: int, gone_after: float) -> None:
        self.cap = cap
        self.gone_after = gone_after
        self.devices: OrderedDict[int, _Present] = OrderedDict()
        self.identities: dict[str, int] = {}
        self.evicted = 0
        self.lock = threading.Lock()

    def seed(
        self, rows: Sequence[tuple[int, str, str | None, str | None, float]]
    ) -> None:
        """Load devices at the start, the oldest first, so that a short
        restart does not report each device as new."""
        for device_id, address, identity_id, identity_name, last_at in rows:
            self.devices[device_id] = _Present(
                last_at, identity_id, identity_name, address, last_at
            )
            if identity_id is not None:
                self.identities[identity_id] = self.identities.get(identity_id, 0) + 1

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        """The present devices (the last heard first) and identities."""
        with self.lock:
            entries = list(self.devices.values())
        identities: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if entry.identity_id is None:
                continue
            item = identities.get(entry.identity_id)
            if item is None:
                identities[entry.identity_id] = {
                    "id": entry.identity_id,
                    "name": entry.identity_name,
                    "devices": 1,
                    "last_seen": entry.last_seen,
                }
            else:
                item["devices"] += 1
                item["last_seen"] = max(item["last_seen"], entry.last_seen)
        devices = [
            {
                "address": entry.address,
                "identity": None
                if entry.identity_id is None
                else {"id": entry.identity_id, "name": entry.identity_name},
                "last_seen": entry.last_seen,
            }
            for entry in reversed(entries)
        ]
        return {
            "devices": devices,
            "identities": sorted(
                identities.values(), key=lambda item: -item["last_seen"]
            ),
        }

    def heard(  # noqa: PLR0913
        self,
        device_id: int,
        address: str,
        identity: dict[str, Any] | None,
        now: float,
        *,
        seen_at: float,
        first: bool,
        events: list[RadioEvent],
    ) -> None:
        entry = self.devices.get(device_id)
        identity_id = identity["id"] if identity else None
        identity_name = identity["name"] if identity else None
        if entry is None:
            entry = _Present(now, None, None, address, seen_at)
            self.devices[device_id] = entry
            events.append(
                RadioEvent(
                    "device_new",
                    now,
                    address=address,
                    identity_id=identity_id,
                    identity_name=identity_name,
                    first=first,
                )
            )
            while len(self.devices) > self.cap:
                old_id, old = self.devices.popitem(last=False)
                self.evicted += 1
                self._gone(old_id, old, now, "cap", events)
        else:
            entry.last_at = now
            entry.last_seen = max(entry.last_seen, seen_at)
            self.devices.move_to_end(device_id)
        if identity_id is not None and entry.identity_id is None:
            entry.identity_id = identity_id
            entry.identity_name = identity_name
            count = self.identities.get(identity_id, 0)
            self.identities[identity_id] = count + 1
            if count == 0:
                events.append(
                    RadioEvent(
                        "identity_seen",
                        now,
                        address=address,
                        identity_id=identity_id,
                        identity_name=identity_name,
                    )
                )

    def sweep(
        self, now: float, events: list[RadioEvent], reason: str = "silent"
    ) -> None:
        limit = now - self.gone_after
        while self.devices:
            device_id, entry = next(iter(self.devices.items()))
            if entry.last_at >= limit:
                break
            self.devices.popitem(last=False)
            self._gone(device_id, entry, now, reason, events)

    def grace(self, at: float) -> None:
        """Give each present device a full ``gone_after`` from ``at``: the
        link to HA came back at ``at`` after an outage (TASK-254.3 M-1).
        The order stays the order of ``last_at``."""
        for entry in self.devices.values():
            if entry.last_at >= at:
                break
            entry.last_at = at

    def _drop_identity(self, identity_id: str) -> int:
        count = self.identities.get(identity_id, 0) - 1
        if count <= 0:
            self.identities.pop(identity_id, None)
            return 0
        self.identities[identity_id] = count
        return count

    def _gone(
        self,
        device_id: int,
        entry: _Present,
        now: float,
        reason: str,
        events: list[RadioEvent],
    ) -> None:
        del device_id
        events.append(
            RadioEvent(
                "device_gone",
                now,
                address=entry.address,
                identity_id=entry.identity_id,
                identity_name=entry.identity_name,
                reason=reason,
                last_seen=entry.last_seen,
            )
        )
        if (
            entry.identity_id is not None
            and self._drop_identity(entry.identity_id) == 0
        ):
            events.append(
                RadioEvent(
                    "identity_gone",
                    now,
                    address=entry.address,
                    identity_id=entry.identity_id,
                    identity_name=entry.identity_name,
                    reason=reason,
                    last_seen=entry.last_seen,
                )
            )


@dataclass(slots=True)
class _Counts:
    """The counts of the writer. The loop reads a copy (``snapshot``)."""

    written: int = 0
    writes: int = 0
    aggregate_writes: int = 0
    last_aggregate_rows: int = 0
    recovered: int = 0
    write_errors: int = 0
    last_write_ms: float = 0.0
    max_write_ms: float = 0.0
    deleted_raw: int = 0
    deleted_minutes: int = 0
    deleted_devices: int = 0
    deleted_payloads: int = 0
    cap_deletes: int = 0
    last_cap_at: float | None = None
    file_bytes: int = 0
    wal_bytes: int = 0
    used_bytes: int = 0
    oldest_raw_at: float | None = None
    oldest_minute_at: float | None = None
    devices: int | None = None
    present: int = 0
    session_started_at: float | None = None
    rate: deque[tuple[float, int]] = field(default_factory=lambda: deque(maxlen=120))

    def snapshot(self) -> dict[str, Any]:
        out = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "rate"}
        out["records_per_second"] = self.records_per_second()
        return out

    def records_per_second(self) -> float:
        if len(self.rate) < 2:  # noqa: PLR2004
            return 0.0
        first_at = self.rate[0][0]
        span = self.rate[-1][0] - first_at
        count = sum(n for at, n in self.rate if at > first_at)
        return round(count / span, 1) if span > 0 else 0.0


class Writer:
    """The write side of the store. Only the writer thread calls it (and
    the tests, on their own thread)."""

    def __init__(
        self,
        path: Path,
        config: RadioConfig,
        budget: Budget,
        *,
        now: float | None = None,
    ) -> None:
        self.path = path
        self.config = config
        self.budget = budget
        self.conn = open_writer(path, cache_kib=budget.writer_cache_kib)
        self.page_size = int(self.conn.execute("PRAGMA page_size").fetchone()[0])
        self.counts = _Counts()
        self.scanner_ids: dict[str, tuple[int, tuple[Any, ...]]] = {}
        self.addresses: OrderedDict[str, int] = OrderedDict()
        self.payloads: OrderedDict[int, list[Any]] = OrderedDict()
        self.presence = Presence(budget.present_cap, config.gone_after_seconds)
        self.next_seq = self._next_seq()
        # The aggregates that wait for their write (``write_aggregates``).
        self.pending_minutes: dict[tuple[int, int, int], list[Any]] = {}
        self.pending_pairs: dict[tuple[int, int], tuple[float, int]] = {}
        self.pending_devices: dict[int, _Seen] = {}
        # The gap notes that wait for their write (``note_gap``), and the
        # open gap rows by reason.
        self.pending_gaps: list[tuple[str, str, float, float | None]] = []
        self.open_gaps: dict[str, int] = {}
        self._last_cap_log = 0.0
        self._cap_logged: dict[str, int] = {}
        self._stats_at = 0.0
        # The first write of a session always writes a mark.
        self.last_mark_at = float("-inf")
        now = time.time() if now is None else now
        last_stop = self._end_last_session(now)
        self.session = int(
            self.conn.execute(
                "INSERT INTO sessions (started_at) VALUES (?) RETURNING id", (now,)
            ).fetchone()[0]
        )
        self.counts.session_started_at = now
        self.aggregated_at = now
        self.last_write_at: float | None = None
        self._load_scanners()
        self._recover()
        if self.pending_minutes or self.pending_devices:
            self.write_aggregates(now)
        # The devices that were present at the last stop. Those still inside
        # ``gone_after_seconds`` stay present; the others are gone now
        # (reason ``restart``). The query takes the newest; the present set
        # wants the oldest first.
        rows = self.conn.execute(
            "SELECT id, address, identity_id, identity_name, last_seen FROM devices"
            " WHERE last_seen >= ? ORDER BY last_seen DESC LIMIT ?",
            (
                min(now, last_stop if last_stop is not None else now)
                - config.gone_after_seconds,
                budget.present_cap,
            ),
        ).fetchall()
        self.startup_events: list[RadioEvent] = []
        with self.presence.lock:
            self.presence.seed(rows[::-1])
            self.presence.sweep(now, self.startup_events, reason="restart")
        self.refresh_stats(now, force=True)

    def _end_last_session(self, now: float) -> float | None:
        """Complete the rows of the last session before a new one starts.

        The writer writes ``last_write_at`` only with the aggregates (once a
        minute). After a crash, the last mark gives a closer time. A gap row
        that a crash left open ends at the end of that session. Return that
        end (``None`` for a new file)."""
        conn = self.conn
        row = conn.execute(
            "SELECT id, started_at, last_write_at, stopped_at FROM sessions"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        session, started, last_write, stopped = row
        mark = conn.execute(
            "SELECT max(at) FROM marks WHERE at >= ?", (started,)
        ).fetchone()[0]
        times = [t for t in (last_write, mark) if t is not None]
        if stopped is None and times and max(times) != last_write:
            last_write = max(times)
            conn.execute(
                "UPDATE sessions SET last_write_at = ? WHERE id = ?",
                (last_write, session),
            )
        end = stopped if stopped is not None else max([started, *times])
        conn.execute("UPDATE gaps SET ended_at = ? WHERE ended_at IS NULL", (end,))
        conn.execute(
            "DELETE FROM gaps WHERE coalesce(ended_at, started_at) < ?",
            (now - self.long_window,),
        )
        return float(end)

    def _next_seq(self) -> int:
        """The next seq. ``meta.next_seq`` goes to disk only with the
        aggregates, so the raw table can hold newer records."""
        top = self.conn.execute("SELECT max(seq) FROM raw").fetchone()[0]
        return max(
            self._meta_int("next_seq", 1),
            self._meta_int("aggregated_seq", 0) + 1,
            0 if top is None else int(top) + 1,
        )

    # ---------------------------------------------------------------- write

    @property
    def raw_window(self) -> float:
        return min(self.config.raw_window_minutes * 60, self.long_window)

    @property
    def long_window(self) -> float:
        return self.config.long_window_days * 86400

    def write(
        self, batches: Sequence[RadioBatch], now: float
    ) -> tuple[StoredBatch | None, list[RadioEvent]]:
        """Write the records of ``batches`` in one transaction. Return the
        written records and the derived events.

        The raw records go to disk at once. The minute rows, the pairs and
        the device times wait in memory and go to disk once each
        ``AGGREGATE_SECONDS`` (``write_aggregates``)."""
        events: list[RadioEvent] = []
        if self.pending_gaps:
            try:
                self.write_gaps()
            except sqlite3.Error:
                _LOG.exception("the radio store could not write its gap rows")
        records = _upper(
            [
                (batch.source, scanner, record)
                for batch in batches
                for scanner, record in batch.records
            ]
        )
        if not records:
            if now - self.aggregated_at >= AGGREGATE_SECONDS and self.pending_minutes:
                self.write_aggregates(now)
            return None, events
        started = time.perf_counter()
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            stored, heard = self._write(records, now)
            if (
                now - self.aggregated_at >= AGGREGATE_SECONDS
                or len(self.pending_minutes) >= self.budget.bucket_cap
            ):
                self._write_aggregates(now)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            self._reset()
            raise
        self.last_write_at = now
        with self.presence.lock:
            for device_id, address, identity, seen_at, first in heard:
                self.presence.heard(
                    device_id,
                    address,
                    identity,
                    now,
                    seen_at=seen_at,
                    first=first,
                    events=events,
                )
        took = (time.perf_counter() - started) * 1000
        counts = self.counts
        counts.written += len(stored)
        counts.writes += 1
        counts.last_write_ms = round(took, 1)
        counts.max_write_ms = max(counts.max_write_ms, counts.last_write_ms)
        counts.rate.append((now, len(stored)))
        return StoredBatch(now, stored), events

    def _reset(self) -> None:
        """After a rollback: the caches can hold IDs of rows that do not
        exist, and the pending aggregates can hold the failed records. Load
        them again from the file."""
        self.addresses.clear()
        self.payloads.clear()
        self._load_scanners()
        self.pending_minutes.clear()
        self.pending_pairs.clear()
        self.pending_devices.clear()
        self.open_gaps.clear()
        self.open_gaps.update(
            (reason, gap_id)
            for gap_id, reason in self.conn.execute(
                "SELECT id, reason FROM gaps WHERE ended_at IS NULL"
            )
        )
        self.next_seq = self._next_seq()
        # The mark of the failed write is gone: mark the next write.
        self.last_mark_at = float("-inf")
        self._recover()

    def _write(
        self, records: list[tuple[str, Scanner, dict[str, Any]]], now: float
    ) -> tuple[
        list[tuple[int, Scanner, dict[str, Any]]],
        list[tuple[int, str, dict[str, Any] | None, float, bool]],
    ]:
        conn = self.conn
        scanner_rows: dict[str, int] = {}
        for kind, scanner, _record in records:
            if scanner.source not in scanner_rows:
                scanner_rows[scanner.source] = self._scanner(kind, scanner, now)
        device_ids, heard = self._devices(_seen_by_address(records))
        raw_rows = []
        stored: list[tuple[int, Scanner, dict[str, Any]]] = []
        seq = self.next_seq
        touched: list[tuple[float, int]] = []
        for _kind, scanner, record in records:
            scanner_id = scanner_rows[scanner.source]
            device_id = device_ids[record["address"]]
            payload_id = self._payload(record, now, touched)
            t = float(record["time"])
            rssi = int(record["rssi"])
            raw_rows.append((seq, t, scanner_id, device_id, rssi, payload_id))
            stored.append((seq, scanner, record))
            seq += 1
        conn.executemany(
            "INSERT INTO raw (seq, t, scanner, device, rssi, payload)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            raw_rows,
        )
        self._aggregate(raw_rows)
        if touched:
            conn.executemany("UPDATE payloads SET last_used = ? WHERE id = ?", touched)
        # Coarse marks: a mark at most each MARK_SECONDS. ``meta.next_seq``
        # and ``sessions.last_write_at`` go with the aggregates, not here:
        # each one is one more page in each commit.
        if now - self.last_mark_at >= MARK_SECONDS:
            conn.execute(
                "INSERT OR REPLACE INTO marks (at, seq) VALUES (?, ?)",
                (now, self.next_seq),
            )
            self.last_mark_at = now
        self.next_seq = seq
        return stored, heard

    def _aggregate(
        self, raw_rows: Sequence[tuple[int, float, int, int, int, int | None]]
    ) -> None:
        """Add raw rows to the pending minute rows and pairs."""
        minutes = self.pending_minutes
        pairs = self.pending_pairs
        for _seq, t, scanner_id, device_id, rssi, payload_id in raw_rows:
            key = (device_id, int(t // 60), scanner_id)
            agg = minutes.get(key)
            if agg is None:
                minutes[key] = [rssi, 1, rssi, rssi, payload_id]
            else:
                agg[0] += rssi
                agg[1] += 1
                agg[2] = min(agg[2], rssi)
                agg[3] = max(agg[3], rssi)
                agg[4] = payload_id
            pair = pairs.get((device_id, scanner_id))
            if pair is None or t >= pair[0]:
                pairs[(device_id, scanner_id)] = (t, rssi)

    def write_aggregates(self, now: float) -> None:
        """Write the pending aggregates in their own transaction."""
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            self._write_aggregates(now)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            self._reset()
            raise

    def _write_aggregates(self, now: float) -> None:
        conn = self.conn
        conn.executemany(
            "INSERT INTO minutes (device, minute, scanner, rssi_sum, n, rssi_min,"
            " rssi_max, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT DO UPDATE SET rssi_sum = rssi_sum + excluded.rssi_sum,"
            " n = n + excluded.n, rssi_min = min(rssi_min, excluded.rssi_min),"
            " rssi_max = max(rssi_max, excluded.rssi_max),"
            " payload = coalesce(excluded.payload, payload)",
            [
                (d, m, s, *agg)
                for (d, m, s), agg in sorted(self.pending_minutes.items())
            ],
        )
        conn.executemany(
            "INSERT INTO pairs (device, scanner, last_seen, rssi) VALUES (?, ?, ?, ?)"
            " ON CONFLICT DO UPDATE SET last_seen = excluded.last_seen,"
            " rssi = excluded.rssi WHERE excluded.last_seen >= last_seen",
            [(d, s, t, r) for (d, s), (t, r) in sorted(self.pending_pairs.items())],
        )
        updates = []
        for device_id, seen in sorted(self.pending_devices.items()):
            identity = seen.identity
            updates.append(
                (
                    seen.last_t,
                    identity["id"] if identity else None,
                    identity["name"] if identity else None,
                    seen.name,
                    seen.manufacturers,
                    seen.manufacturers,
                    device_id,
                )
            )
        conn.executemany(
            "UPDATE devices SET last_seen = max(last_seen, ?),"
            " identity_id = coalesce(?, identity_id),"
            " identity_name = coalesce(?, identity_name), name = coalesce(?, name),"
            " manufacturers = CASE WHEN ? != '' THEN ? ELSE manufacturers END"
            " WHERE id = ?",
            updates,
        )
        self._set_meta("aggregated_seq", self.next_seq - 1)
        self._set_meta("next_seq", self.next_seq)
        if self.last_write_at is not None:
            conn.execute(
                "UPDATE sessions SET last_write_at = ? WHERE id = ?",
                (self.last_write_at, self.session),
            )
        self.counts.aggregate_writes += 1
        self.counts.last_aggregate_rows = len(self.pending_minutes)
        self.pending_minutes.clear()
        self.pending_pairs.clear()
        self.pending_devices.clear()
        self.aggregated_at = now

    def _recover(self) -> None:
        """Add the raw records after the last aggregate write to the
        pending aggregates: after a crash, the minute rows, pairs and
        device times of those records were not on disk yet."""
        after = self._meta_int("aggregated_seq", 0)
        rows = self.conn.execute(
            "SELECT seq, t, scanner, device, rssi, payload FROM raw WHERE seq > ?"
            " ORDER BY seq",
            (after,),
        ).fetchall()
        self._aggregate(rows)
        # The name, the manufacturer IDs and the identity of each device
        # come from the payloads of its records.
        payloads: dict[int, _Seen] = {}
        for payload_id in {row[5] for row in rows if row[5] is not None}:
            found = self.conn.execute(
                "SELECT data FROM payloads WHERE id = ?", (payload_id,)
            ).fetchone()
            known_payload = None if found is None else _payload_seen(found[0])
            if known_payload is not None:
                payloads[payload_id] = known_payload
        devices = self.pending_devices
        for _seq, t, _scanner, device_id, _rssi, payload_id in rows:
            seen = _Seen("", t, t)
            known = payloads.get(payload_id) if payload_id is not None else None
            if known is not None:
                seen.name = known.name
                seen.manufacturers = known.manufacturers
                seen.identity = known.identity
            old = devices.get(device_id)
            if old is None:
                devices[device_id] = seen
            else:
                old.merge(seen)
        self.counts.recovered = len(rows)

    def _meta_int(self, key: str, default: int) -> int:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return int(row[0]) if row else default

    def _set_meta(self, key: str, value: int) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def _load_scanners(self) -> None:
        self.scanner_ids = {
            row[1]: (row[0], (row[2], row[3], row[4], bool(row[5])))
            for row in self.conn.execute(
                "SELECT id, source, name, device_id, area_id, connectable FROM scanners"
            )
        }

    def _scanner(self, kind: str, scanner: Scanner, now: float) -> int:
        fields = (scanner.name, scanner.device_id, scanner.area_id, scanner.connectable)
        known = self.scanner_ids.get(scanner.source)
        conn = self.conn
        if known is None:
            scanner_id = int(
                conn.execute(
                    "INSERT INTO scanners (source, kind, name, device_id, area_id,"
                    " connectable, first_seen, last_seen)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (source) DO UPDATE SET last_seen = excluded.last_seen"
                    " RETURNING id",
                    (scanner.source, kind, *fields, now, now),
                ).fetchone()[0]
            )
        else:
            scanner_id = known[0]
        if known is None or known[1] != fields:
            conn.execute(
                "UPDATE scanners SET name = ?, device_id = ?, area_id = ?,"
                " connectable = ?,"
                " last_seen = ? WHERE id = ?",
                (*fields, now, scanner_id),
            )
        else:
            conn.execute(
                "UPDATE scanners SET last_seen = ? WHERE id = ?", (now, scanner_id)
            )
        self.scanner_ids[scanner.source] = (scanner_id, fields)
        return scanner_id

    def _devices(
        self, latest: dict[str, _Seen]
    ) -> tuple[
        dict[str, int], list[tuple[int, str, dict[str, Any] | None, float, bool]]
    ]:
        conn = self.conn
        cache = self.addresses
        ids: dict[str, int] = {}
        heard: list[tuple[int, str, dict[str, Any] | None, float, bool]] = []
        for address, seen in latest.items():
            identity = seen.identity
            identity_id = identity["id"] if identity else None
            identity_name = identity["name"] if identity else None
            device_id = cache.get(address)
            first = False
            if device_id is None:
                row = conn.execute(
                    "SELECT id FROM devices WHERE address = ?", (address,)
                ).fetchone()
                if row is None:
                    device_id = int(
                        conn.execute(
                            "INSERT INTO devices (address, kind, first_seen, last_seen,"
                            " identity_id, identity_name, name, manufacturers)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                            (
                                address,
                                seen.kind,
                                seen.first_t,
                                seen.last_t,
                                identity_id,
                                identity_name,
                                seen.name,
                                seen.manufacturers,
                            ),
                        ).fetchone()[0]
                    )
                    first = True
                else:
                    device_id = int(row[0])
                cache[address] = device_id
                while len(cache) > self.budget.address_cache:
                    cache.popitem(last=False)
            else:
                cache.move_to_end(address)
            if not first:
                pending = self.pending_devices.get(device_id)
                if pending is None:
                    self.pending_devices[device_id] = seen
                else:
                    pending.merge(seen)
            ids[address] = device_id
            heard.append((device_id, address, identity, seen.last_t, first))
        return ids, heard

    def _payload(
        self, record: dict[str, Any], now: float, touched: list[tuple[float, int]]
    ) -> int:
        text = _payload_text(record)
        key = _payload_hash(text)
        cache = self.payloads
        entry = cache.get(key)
        if entry is not None:
            cache.move_to_end(key)
            if now - entry[1] > PAYLOAD_TOUCH_SECONDS:
                entry[1] = now
                touched.append((now, entry[0]))
            return int(entry[0])
        conn = self.conn
        row = conn.execute(
            "INSERT INTO payloads (hash, last_used, data) VALUES (?, ?, ?)"
            " ON CONFLICT (hash) DO UPDATE SET last_used = excluded.last_used"
            " RETURNING id",
            (key, now, text),
        ).fetchone()
        payload_id = int(row[0])
        cache[key] = [payload_id, now]
        while len(cache) > self.budget.payload_cache:
            cache.popitem(last=False)
        return payload_id

    # ----------------------------------------------------------------- gaps

    def note_gap(
        self, op: str, reason: str, start: float, end: float | None = None
    ) -> None:
        """Note a gap row for the next write (``write_gaps``).

        - ``open``: a gap starts at ``start`` and has no end yet. The row
          goes to disk at once, so that a crash keeps it.
        - ``close``: the open gap of ``reason`` ends at ``start``.
        - ``span``: a gap from ``start`` to ``end``.
        """
        gaps = self.pending_gaps
        if len(gaps) >= PENDING_GAPS:
            last = gaps[-1]
            if op == "span" and last[0] == "span" and last[1] == reason:
                gaps[-1] = (op, reason, last[2], end)
            return
        gaps.append((op, reason, start, end))

    def write_gaps(self) -> None:
        """Write the pending gap notes in their own transaction. After a
        failure they stay pending."""
        conn = self.conn
        opened = dict(self.open_gaps)
        conn.execute("BEGIN IMMEDIATE")
        try:
            for op, reason, start, end in self.pending_gaps:
                if op == "open":
                    if reason not in opened:
                        opened[reason] = int(
                            conn.execute(
                                "INSERT INTO gaps (started_at, reason) VALUES (?, ?)"
                                " RETURNING id",
                                (start, reason),
                            ).fetchone()[0]
                        )
                elif op == "close":
                    gap_id = opened.pop(reason, None)
                    if gap_id is not None:
                        conn.execute(
                            "UPDATE gaps SET ended_at = ? WHERE id = ?", (start, gap_id)
                        )
                else:
                    conn.execute(
                        "INSERT INTO gaps (started_at, ended_at, reason)"
                        " VALUES (?, ?, ?)",
                        (start, end, reason),
                    )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        self.pending_gaps.clear()
        self.open_gaps = opened

    def sweep(
        self, now: float, *, held: bool = False, grace_from: float | None = None
    ) -> list[RadioEvent]:
        """The ``device_gone`` and ``identity_gone`` events up to now.

        ``held``: the link to HA is down, so silence tells nothing: no
        sweep. ``grace_from``: the link came back at this time; each
        present device gets ``gone_after_seconds`` from it first."""
        events: list[RadioEvent] = []
        with self.presence.lock:
            if grace_from is not None:
                self.presence.grace(grace_from)
            if not held:
                self.presence.sweep(now, events)
        self.counts.present = len(self.presence.devices)
        return events

    # ------------------------------------------------------------ retention

    def retention(self, now: float, budget: float = RETENTION_BUDGET_SECONDS) -> None:
        """Run small deletes until the data is inside the windows and the
        disk cap, or until ``budget`` seconds have passed.

        Over the disk cap, each step deletes from the kind with the older
        data: the oldest minute rows go first while they are older than
        the oldest raw record. No step deletes data of the last
        ``RAW_FLOOR_SECONDS``.

        One round is one transaction. In autocommit, each delete statement
        (one for each scanner) wrote the same leaf pages to the WAL again:
        about 420 KiB a second in the steady state at the live rate."""
        deadline = time.perf_counter() + budget
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            while time.perf_counter() < deadline:
                if self.used_bytes() > self.config.disk_cap_mb * MIB:
                    did = self._cap_step(now)
                else:
                    did = self._raw_step(now, over_cap=False)
                    did = self._minute_step(now, over_cap=False) or did
                did = self._device_step(now) or did
                did = self._payload_step(now) or did
                if not did:
                    break
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        self._vacuum_step()

    def _cap_step(self, now: float) -> bool:
        raw_t = self._oldest_raw_t()
        minute = self._oldest_minute()
        if minute is not None and (raw_t is None or minute * 60.0 <= raw_t):
            return self._minute_step(now, over_cap=True) or self._raw_step(
                now, over_cap=True
            )
        return self._raw_step(now, over_cap=True) or self._minute_step(
            now, over_cap=True
        )

    def used_bytes(self) -> int:
        """The pages in use. The WAL file is not part of it: its size limit
        bounds it (``schema.open_writer``)."""
        conn = self.conn
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
        free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        return (pages - free) * self.page_size

    def _wal_bytes(self) -> int:
        try:
            return Path(f"{self.path}-wal").stat().st_size
        except OSError:
            return 0

    def _cap_log(self, kind: str, rows: int, now: float) -> None:
        self.counts.cap_deletes += rows
        self.counts.last_cap_at = now
        self._cap_logged[kind] = self._cap_logged.get(kind, 0) + rows
        if now - self._last_cap_log >= LOG_EVERY_SECONDS:
            self._last_cap_log = now
            first = self._oldest_raw_t()
            minute = self._oldest_minute()
            _LOG.warning(
                "the radio store reached its disk cap of %d MB: it deleted the"
                " oldest data (%s); the oldest raw record is now from %s, the"
                " oldest minute row from %s",
                self.config.disk_cap_mb,
                ", ".join(f"{n} {k}" for k, n in sorted(self._cap_logged.items())),
                _when(first),
                _when(None if minute is None else minute * 60.0),
            )
            self._cap_logged.clear()

    def _raw_step(self, now: float, *, over_cap: bool) -> bool:
        conn = self.conn
        row = conn.execute("SELECT min(seq) FROM raw").fetchone()
        if row is None or row[0] is None:
            return False
        oldest = int(row[0])
        window = RAW_FLOOR_SECONDS if over_cap else self.raw_window
        mark = conn.execute(
            "SELECT seq FROM marks WHERE at >= ? ORDER BY at LIMIT 1", (now - window,)
        ).fetchone()
        cut = self.next_seq if mark is None else int(mark[0])
        # The pending aggregates still need their raw records after a crash.
        cut = min(cut, self._meta_int("aggregated_seq", 0) + 1)
        if cut <= oldest:
            return False
        upper = min(cut, oldest + (RAW_CHUNK // 4 if over_cap else RAW_CHUNK))
        deleted = conn.execute(
            "DELETE FROM raw WHERE seq >= ? AND seq < ?", (oldest, upper)
        ).rowcount
        self._trim_marks(upper)
        self.counts.deleted_raw += deleted
        if over_cap:
            self._cap_log("raw records", deleted, now)
        return deleted > 0

    def _trim_marks(self, upper: int) -> None:
        """The raw records before the seq ``upper`` are gone: delete the
        marks of the writes with no record left.

        A mark covers the records from its seq up to the seq of the next
        mark. The last mark at or before ``upper`` can still cover records
        (a delete can cut one write): it stays, with its seq moved up to
        ``upper``, so that a read by time starts at the first record
        left. With no raw record left, each mark up to ``upper`` goes."""
        conn = self.conn
        if conn.execute("SELECT min(seq) FROM raw").fetchone()[0] is None:
            # No raw record is left: no mark covers anything.
            conn.execute("DELETE FROM marks WHERE seq <= ?", (upper,))
            return
        last = conn.execute(
            "SELECT at, seq FROM marks WHERE seq <= ? ORDER BY at DESC LIMIT 1",
            (upper,),
        ).fetchone()
        if last is None:
            return
        at, seq = last
        conn.execute(
            "DELETE FROM marks WHERE at IN"
            " (SELECT at FROM marks WHERE at < ? ORDER BY at LIMIT ?)",
            (at, ROW_CHUNK),
        )
        if seq < upper:
            conn.execute("UPDATE marks SET seq = ? WHERE at = ?", (upper, at))

    def _oldest_minute(self) -> int | None:
        best: int | None = None
        for scanner_id, _fields in self.scanner_ids.values():
            row = self.conn.execute(
                "SELECT min(minute) FROM minutes WHERE scanner = ?", (scanner_id,)
            ).fetchone()
            if row[0] is not None and (best is None or row[0] < best):
                best = int(row[0])
        return best

    def _minute_step(self, now: float, *, over_cap: bool) -> bool:
        oldest = self._oldest_minute()
        if oldest is None:
            return False
        cut = int((now - self.long_window) // 60)
        if over_cap:
            # Over the cap the oldest minute goes, but never a minute of
            # the raw floor: the store keeps its last minutes in each case.
            cut = max(cut, min(oldest + 1, int((now - RAW_FLOOR_SECONDS) // 60)))
        if oldest >= cut:
            return False
        upper = min(cut, oldest + (1 if over_cap else 5))
        deleted = 0
        for scanner_id, _fields in self.scanner_ids.values():
            deleted += self.conn.execute(
                "DELETE FROM minutes WHERE scanner = ? AND minute < ?",
                (scanner_id, upper),
            ).rowcount
        self.counts.deleted_minutes += deleted
        if over_cap:
            self._cap_log("minute rows", deleted, now)
        return deleted > 0

    def _keep_from(self, now: float) -> float:
        """The time of the oldest data that the store keeps: the oldest
        minute row or raw record, else now."""
        times = []
        oldest = self._oldest_minute()
        if oldest is not None:
            times.append(oldest * 60.0)
        first = self._oldest_raw_t()
        if first is not None:
            # A record can arrive late: keep a margin before the time of the
            # oldest record by seq.
            times.append(first - RAW_LATE_SECONDS)
        return max(now - self.long_window, min(times, default=now))

    def _oldest_raw_t(self) -> float | None:
        """The time of the oldest raw record by seq (no index on the time)."""
        row = self.conn.execute("SELECT t FROM raw ORDER BY seq LIMIT 1").fetchone()
        return None if row is None else float(row[0])

    def _device_step(self, now: float) -> bool:
        conn = self.conn
        keep = self._keep_from(now)
        # ``last_seen`` on disk trails by up to one aggregate write. A device
        # with pending aggregates was heard again: it stays (and so do the
        # devices of the present set). Its row goes to disk with the next
        # aggregate write.
        candidates = conn.execute(
            "SELECT id, address FROM devices WHERE last_seen < ?"
            " ORDER BY last_seen LIMIT ?",
            (keep, ROW_CHUNK),
        ).fetchall()
        present = self.presence.devices
        rows = [
            (device_id, address)
            for device_id, address in candidates
            if device_id not in self.pending_devices and device_id not in present
        ]
        if not rows:
            return False
        conn.executemany("DELETE FROM devices WHERE id = ?", [(r[0],) for r in rows])
        conn.executemany("DELETE FROM pairs WHERE device = ?", [(r[0],) for r in rows])
        for _device_id, address in rows:
            self.addresses.pop(address, None)
        self.counts.deleted_devices += len(rows)
        return True

    def _payload_step(self, now: float) -> bool:
        conn = self.conn
        keep = self._keep_from(now)
        first = conn.execute("SELECT at FROM marks ORDER BY at LIMIT 1").fetchone()
        if first is not None:
            keep = min(keep, float(first[0]))
        keep -= PAYLOAD_MARGIN_SECONDS
        rows = conn.execute(
            "DELETE FROM payloads WHERE id IN"
            " (SELECT id FROM payloads WHERE last_used < ?"
            " ORDER BY last_used LIMIT ?) RETURNING hash",
            (keep, ROW_CHUNK),
        ).fetchall()
        for (key,) in rows:
            self.payloads.pop(key, None)
        self.counts.deleted_payloads += len(rows)
        return bool(rows)

    def _vacuum_step(self) -> None:
        """Give free pages back to the disk in small steps."""
        conn = self.conn
        free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
        if free > 0 and (
            free > pages // 10 or pages * self.page_size > self.config.disk_cap_mb * MIB
        ):
            conn.execute(f"PRAGMA incremental_vacuum({min(free, 4096)})")

    # ---------------------------------------------------------------- stats

    def refresh_stats(self, now: float, *, force: bool = False) -> None:
        counts = self.counts
        conn = self.conn
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
        free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        counts.file_bytes = pages * self.page_size
        counts.wal_bytes = self._wal_bytes()
        counts.used_bytes = (pages - free) * self.page_size
        counts.present = len(self.presence.devices)
        if force or now - self._stats_at >= 10:  # noqa: PLR2004
            self._stats_at = now
            first = conn.execute("SELECT at FROM marks ORDER BY at LIMIT 1").fetchone()
            counts.oldest_raw_at = None if first is None else float(first[0])
            oldest = self._oldest_minute()
            counts.oldest_minute_at = None if oldest is None else oldest * 60.0
            counts.devices = int(
                conn.execute("SELECT count(*) FROM devices").fetchone()[0]
            )

    def close(self, now: float) -> None:
        """Stop the session. The stop marker goes first, so that a slow
        step after it cannot lose it. The checkpoint is passive: it never
        waits for a reader."""
        conn = self.conn
        with contextlib.suppress(sqlite3.Error):
            conn.execute(
                "UPDATE sessions SET stopped_at = ?,"
                " last_write_at = coalesce(?, last_write_at) WHERE id = ?",
                (now, self.last_write_at, self.session),
            )
        with contextlib.suppress(sqlite3.Error):
            for reason in list(self.open_gaps):
                self.note_gap("close", reason, now)
            if self.pending_gaps:
                self.write_gaps()
        with contextlib.suppress(sqlite3.Error):
            if self.pending_minutes or self.pending_devices:
                self.write_aggregates(now)
        with contextlib.suppress(sqlite3.Error):
            conn.execute(
                "DELETE FROM sessions"
                " WHERE coalesce(stopped_at, last_write_at, started_at) < ?",
                (now - self.long_window,),
            )
            conn.execute(
                "DELETE FROM gaps WHERE coalesce(ended_at, started_at) < ?",
                (now - self.long_window,),
            )
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        conn.close()


def _when(at: float | None) -> str:
    if at is None:
        return "none"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(at))


class RadioStore:
    """The radio store component and ``RadioSink`` of the link.

    Start it before the link and stop it after the link.
    """

    name = "radio"

    def __init__(
        self, config: RadioConfig | None = None, path: Path | None = None
    ) -> None:
        self.config = config or RadioConfig()
        self.path = path
        self.budget = Budget.of(self.config.memory_cap_mb)
        self._buffer: deque[RadioBatch] = deque()
        self._buffered = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._writer: Writer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._readers: ThreadPoolExecutor | None = None
        self._local = threading.local()
        # Each reader connection, to close them at the stop.
        self._reader_conns: list[sqlite3.Connection] = []
        # Gap notes for the writer (``Writer.note_gap``), under ``_lock``.
        self._gap_notes: list[tuple[str, str, float, float | None]] = []
        self._drop_from: float | None = None
        self._link_down = False
        # The gone sweep waits while the link is down (TASK-254.3 M-1), and
        # from ``open`` until the first link-up or the first records (M-3).
        # ``_link_up_at``: the link came back; the writer gives each present
        # device one ``gone_after_seconds`` from that time. ``_link_up``:
        # the link is up now.
        self._sweep_held = False
        self._link_up_at: float | None = None
        self._link_up = False
        self._startup_events: list[RadioEvent] = []
        self._opened_at = 0.0
        self._retention_at = float("-inf")
        self._batch_listeners: list[BatchListener] = []
        self._event_listeners: list[EventListener] = []
        self._failed_listeners: set[int] = set()
        self._snapshot: dict[str, Any] = {}
        self.messages = 0
        self.received = 0
        self.invalid = 0
        self.dropped = 0
        self._last_drop_log = 0.0
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        # The reason when the store could not open.
        self.error: str | None = None

    # ------------------------------------------------------------ lifecycle

    async def start(self, ctx: AppContext) -> None:
        self.config = ctx.config.section("radio", RadioConfig)
        self.budget = Budget.of(self.config.memory_cap_mb)
        if self.path is None:
            self.path = ctx.config.data_dir / STORE_DIR / STORE_FILE
        try:
            await self.open()
        except Exception as err:
            # A broken store file must not stop the app: the store stays
            # closed, and the link records are dropped and counted.
            self.error = f"{type(err).__name__}: {err}"
            _LOG.exception("the radio store could not open %s", self.path)

    async def open(self) -> None:
        """Open the file and start the writer thread (the tests call it
        without an app context)."""
        if self.path is None:
            msg = "the radio store needs a path"
            raise RuntimeError(msg)
        self._loop = asyncio.get_running_loop()
        self._stop.clear()
        self._ready.clear()
        with self._lock:
            # No record can come before the link is up: hold the sweep, so
            # that a slow reconnect after an app restart gives no gone
            # events for the devices that ``seed`` kept present.
            if not self._link_up:
                self._sweep_held = True
        self._thread = threading.Thread(
            target=self._run, name="radio-writer", daemon=True
        )
        self._thread.start()
        await asyncio.to_thread(self._ready.wait)
        if self._start_error is not None:
            error, self._start_error = self._start_error, None
            raise error
        self._readers = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="radio-read"
        )
        writer = self._writer
        self._startup_events = [] if writer is None else list(writer.startup_events)
        self._opened_at = time.monotonic()
        if self._startup_events:
            for listener in list(self._event_listeners):
                self._loop.call_soon(self._call, listener, self._startup_events)
        _LOG.info(
            "radio store %s open: raw window %s min, long window %s days,"
            " disk cap %d MB,"
            " memory cap %d MB",
            self.path,
            self.config.raw_window_minutes,
            self.config.long_window_days,
            self.config.disk_cap_mb,
            self.config.memory_cap_mb,
        )

    async def stop(self) -> None:
        """Stop the reads, then the writer, inside the stop time of the app
        (``COMPONENT_STOP_SECONDS``). A running read does not hold the
        writer: its checkpoint is passive."""
        readers = self._readers
        self._readers = None
        if readers is not None:
            readers.shutdown(wait=False, cancel_futures=True)
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join, STOP_JOIN_SECONDS)
        self._thread = None
        if readers is not None:
            # Close the reader connections when no read runs.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.to_thread(readers.shutdown, wait=True), READ_STOP_SECONDS
                )
                self._close_readers()

    def _close_readers(self) -> None:
        with self._lock:
            conns, self._reader_conns = self._reader_conns, []
        for conn in conns:
            with contextlib.suppress(sqlite3.Error):
                conn.close()

    # ------------------------------------------------------------- the sink

    def add(self, batch: RadioBatch) -> None:
        """Take the records of one link message (on the event loop)."""
        self.messages += 1
        self.invalid += batch.invalid
        count = len(batch.records)
        self.received += count
        if not count:
            return
        now = time.time()
        with self._lock:
            self._release_sweep(now)
            if self._link_down:
                self._link_down = False
                self._gap_notes.append(("close", "link_down", now, None))
            if (
                self._thread is None
                or self._buffered + count > self.budget.buffer_records
            ):
                self.dropped += count
                if self._drop_from is None:
                    self._drop_from = now
                drop = True
            else:
                self._buffer.append(batch)
                self._buffered += count
                drop = False
        if drop and now - self._last_drop_log >= LOG_EVERY_SECONDS:
            self._last_drop_log = now
            _LOG.warning(
                "the radio store buffer is full (%d records): it dropped %d"
                " records in all",
                self.budget.buffer_records,
                self.dropped,
            )

    def link_state(self, up: bool) -> None:
        """The link to HA went up or down (on the event loop).

        When the link goes down after records came in this run, a gap row
        (``link_down``) opens. The next records close it. With the tap off,
        no records come, and the call does nothing.

        The gone sweep waits while the link is down, because no record can
        come. When the link comes back (or records come), each present
        device gets one ``gone_after_seconds`` from that time before the
        sweep can report it gone. So an HA restart gives no ``device_gone``
        or ``identity_gone`` events. The sweep also waits from ``open``
        until the first link-up or the first records, so an app restart
        with a slow reconnect gives none either."""
        with self._lock:
            self._link_up = up
            if up:
                self._release_sweep(time.time())
            else:
                self._sweep_held = True
            if up or self._link_down or self.received == 0:
                return
            self._link_down = True
            if len(self._gap_notes) < PENDING_GAPS:
                self._gap_notes.append(("open", "link_down", time.time(), None))
        self._wake.set()

    def _release_sweep(self, now: float) -> None:
        """The link is up again: end the hold of the sweep (under
        ``_lock``)."""
        if self._sweep_held:
            self._sweep_held = False
            self._link_up_at = now

    def stats(self) -> dict[str, Any]:
        """The counts for the diagnostics. No query: the writer updates a
        copy after each write."""
        store = dict(self._snapshot)
        return {
            "messages": self.messages,
            "records": self.received,
            "invalid": self.invalid,
            "dropped": self.dropped,
            "buffered": self._buffered,
            "path": None if self.path is None else str(self.path),
            "error": self.error,
            "retention": {
                "raw_window_minutes": self.config.raw_window_minutes,
                "long_window_days": self.config.long_window_days,
                "disk_cap_mb": self.config.disk_cap_mb,
                "memory_cap_mb": self.config.memory_cap_mb,
                "gone_after_seconds": self.config.gone_after_seconds,
                "flush_seconds": self.config.flush_seconds,
            },
            "store": store,
        }

    # ------------------------------------------------------------ listeners

    def subscribe(self, listener: BatchListener) -> Callable[[], None]:
        """Call ``listener`` on the loop with each written ``StoredBatch``.
        It must return at once. Return the unsubscribe function."""
        self._batch_listeners.append(listener)
        return lambda: self._remove(self._batch_listeners, listener)

    def subscribe_events(self, listener: EventListener) -> Callable[[], None]:
        """Call ``listener`` on the loop with the derived events of each
        write and sweep. It must return at once.

        A listener that subscribes in the first ``STARTUP_EVENTS_SECONDS``
        after the open also gets the ``restart`` events of the open. Read
        ``present()`` for the present devices and identities."""
        self._event_listeners.append(listener)
        loop = self._loop
        if (
            self._startup_events
            and loop is not None
            and time.monotonic() - self._opened_at < STARTUP_EVENTS_SECONDS
        ):
            loop.call_soon(self._call, listener, self._startup_events)
        return lambda: self._remove(self._event_listeners, listener)

    @staticmethod
    def _remove(items: list[Any], listener: Any) -> None:
        with contextlib.suppress(ValueError):
            items.remove(listener)

    def _has_listeners(self) -> bool:
        return bool(self._batch_listeners or self._event_listeners)

    def _deliver(self, stored: StoredBatch | None, events: list[RadioEvent]) -> None:
        if stored is not None:
            for listener in list(self._batch_listeners):
                self._call(listener, stored)
        if events:
            for event_listener in list(self._event_listeners):
                self._call(event_listener, events)

    def _call(self, listener: Callable[[Any], None], value: Any) -> None:
        try:
            listener(value)
        except Exception:
            if id(listener) not in self._failed_listeners:
                self._failed_listeners.add(id(listener))
                _LOG.exception("a radio store listener failed")

    # ---------------------------------------------------------------- reads

    def _reader(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            assert self.path is not None  # noqa: S101 - open() checks it
            conn = connect(
                self.path, cache_kib=self.budget.reader_cache_kib, read_only=True
            )
            self._local.conn = conn
            with self._lock:
                self._reader_conns.append(conn)
        return conn

    async def _read[T](self, fn: Callable[..., T], /, **kwargs: Any) -> T:
        readers = self._readers
        if readers is None:
            msg = "the radio store is not open"
            raise RuntimeError(msg)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(readers, lambda: fn(self._reader(), **kwargs))

    async def scanners(self) -> list[dict[str, Any]]:
        """All scanners, with their HA device and area."""
        return await self._read(queries.scanners)

    async def devices(self, **filters: Any) -> list[dict[str, Any]]:
        """The devices for the filters of ``reader.devices``."""
        return await self._read(queries.devices, **filters)

    async def device(self, address: str) -> dict[str, Any] | None:
        """One device in full (``reader.device``)."""
        return await self._read(queries.device, address=address)

    async def history(self, **kwargs: Any) -> dict[str, Any]:
        """The RSSI history (``reader.history``)."""
        return await self._read(queries.history, **kwargs)

    async def pair_count(self, **kwargs: Any) -> int:
        """The devices that a scanner heard in a range, up to a cap
        (``reader.pair_count``)."""
        return await self._read(queries.pair_count, **kwargs)

    async def records_after(self, **kwargs: Any) -> dict[str, Any]:
        """The raw records after a seq or a time (``reader.records_after``)."""
        return await self._read(queries.records_after, **kwargs)

    async def gaps(self, **kwargs: Any) -> list[dict[str, Any]]:
        """The times without data: between the runs of the store, and the
        gap rows (``reader.gaps``)."""
        return await self._read(queries.gaps, **kwargs)

    async def present(self) -> dict[str, list[dict[str, Any]]]:
        """The present devices and identities now.

        ``devices``: address, identity (``{id, name}`` or ``None``),
        last_seen (the time of the last record), the last heard first.
        ``identities``: id, name, devices (the present addresses),
        last_seen. No query: a copy of the set of the writer."""
        writer = self._writer
        if writer is None or self._readers is None:
            msg = "the radio store is not open"
            raise RuntimeError(msg)
        return writer.presence.snapshot()

    async def last_seq(self) -> int:
        """The highest seq that the writer gave, 0 for an empty store. No
        query: the next seq of the writer, less one. A stream resume
        (TASK-254.4) uses it to find a resume seq that the store never
        gave."""
        writer = self._writer
        if writer is None or self._readers is None:
            msg = "the radio store is not open"
            raise RuntimeError(msg)
        return writer.next_seq - 1

    # --------------------------------------------------------- writer thread

    def _take(
        self, now: float
    ) -> tuple[list[RadioBatch], list[tuple[str, str, float, float | None]]]:
        with self._lock:
            batches = list(self._buffer)
            self._buffer.clear()
            self._buffered = 0
            notes, self._gap_notes = self._gap_notes, []
            if self._drop_from is not None:
                notes.append(("span", "dropped", self._drop_from, now))
                self._drop_from = None
        return batches, notes

    def _run(self) -> None:
        assert self.path is not None  # noqa: S101 - open() checks it
        try:
            writer = Writer(self.path, self.config, self.budget)
        except BaseException as err:
            self._start_error = err
            self._thread = None
            self._ready.set()
            return
        self._writer = writer
        self._snapshot = writer.counts.snapshot()
        self._ready.set()
        interval = max(0.05, float(self.config.flush_seconds))
        try:
            while not self._stop.is_set():
                self._wake.wait(interval)
                self._wake.clear()
                self._round(writer)
            self._round(writer, retention=False)
        finally:
            with self._lock:
                self._thread = None
            writer.close(time.time())
            self._writer = None

    def _round(self, writer: Writer, *, retention: bool = True) -> None:
        now = time.time()
        stored: StoredBatch | None = None
        events: list[RadioEvent] = []
        batches, notes = self._take(now)
        for note in notes:
            writer.note_gap(*note)
        try:
            stored, events = writer.write(batches, now)
        except Exception:
            writer.counts.write_errors += 1
            with self._lock:
                self.dropped += sum(len(b.records) for b in batches)
            if batches:
                writer.note_gap(
                    "span",
                    "write_failed",
                    writer.last_write_at or writer.counts.session_started_at or now,
                    now,
                )
            _LOG.exception("the radio store could not write %d messages", len(batches))
        with self._lock:
            held = self._sweep_held
            grace_from, self._link_up_at = self._link_up_at, None
        events += writer.sweep(now, held=held, grace_from=grace_from)
        if retention and now - self._retention_at >= RETENTION_EVERY_SECONDS:
            self._retention_at = now
            try:
                writer.retention(now)
            except Exception:
                _LOG.exception("the radio store retention failed")
        writer.refresh_stats(now)
        self._snapshot = writer.counts.snapshot()
        if (stored is not None or events) and self._has_listeners():
            loop = self._loop
            if loop is not None:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._deliver, stored, events)
