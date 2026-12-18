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
  writes the buffer in one transaction, computes the derived events, runs
  a small step of retention and checks the disk cap.
- The reads run on two reader threads with their own connections.
- After each write, the loop gets the written records (``StoredBatch``)
  and the derived events through ``call_soon_threadsafe``. The listeners
  run on the loop and must return at once. The store keeps no queue for
  them.

Derived events (``RadioEvent``):

- ``device_new``: the store hears an address that is not present. ``first``
  is true when the store has no earlier record of it.
- ``device_gone``: a present address had no record for
  ``gone_after_seconds``, or the present set reached its cap.
- ``identity_seen``: the first present address of a resolved identity.
- ``identity_gone``: the last present address of an identity goes.

Caps:

- Disk: the used size of the file (its pages less the free pages) plus the
  WAL file. Over ``disk_cap_mb``, the store deletes the oldest raw records
  down to a raw floor of 1 minute, then the oldest minute rows, the
  devices and the payloads. It logs each step. A file does not get smaller
  when rows go: the store gives free pages back to the disk in small steps
  (incremental vacuum).
- Memory: ``memory_cap_mb`` sizes the SQLite page caches, the write
  buffer and the caches of the writer (``Budget``). Each has a fixed
  bound, so memory stays flat when the data grows.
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
from dataclasses import asdict, dataclass, field, fields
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
# Over the disk cap, the raw records go first, down to this window. Then
# the minute rows go, but never those of this window.
RAW_FLOOR_SECONDS = 60.0
# The writer writes the minute rows, the pairs and the device times from
# memory this often. Each write touches one page for each active device,
# so a write each second wrote about 3 MB a second at the live rate.
AGGREGATE_SECONDS = 60.0
# A raw record can reach the store this much after an older one.
RAW_LATE_SECONDS = 600.0
# The writer refreshes the last use of a cached payload this often. The
# payload retention keeps a margin of one hour over it.
PAYLOAD_TOUCH_SECONDS = 600.0
PAYLOAD_MARGIN_SECONDS = 3600.0
# The longest time of one retention round after a write.
RETENTION_BUDGET_SECONDS = 0.15
RAW_CHUNK = 20_000
ROW_CHUNK = 2000
# The memory estimates of the budget (measured in the tests: about 1.3 KB
# for a parsed link record, about 200 bytes for a cache entry).
RECORD_BYTES = 1500
CACHE_ENTRY_BYTES = 200
LOG_EVERY_SECONDS = 60.0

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

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class StoredBatch:
    """The records of one write, with their seq, in seq order."""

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
    last_at: float
    identity_id: str | None
    identity_name: str | None
    address: str


class Presence:
    """The present devices and identities, with a cap, for the derived
    events. The order is the order of the last record (the oldest first)."""

    def __init__(self, cap: int, gone_after: float) -> None:
        self.cap = cap
        self.gone_after = gone_after
        self.devices: OrderedDict[int, _Present] = OrderedDict()
        self.identities: dict[str, int] = {}
        self.evicted = 0

    def seed(
        self, rows: Sequence[tuple[int, str, str | None, str | None, float]]
    ) -> None:
        """Load the devices of the last ``gone_after`` at the start, so that
        a short restart does not report each device as new."""
        for device_id, address, identity_id, identity_name, last_at in rows:
            self.devices[device_id] = _Present(
                last_at, identity_id, identity_name, address
            )
            if identity_id is not None:
                self.identities[identity_id] = self.identities.get(identity_id, 0) + 1

    def heard(  # noqa: PLR0913
        self,
        device_id: int,
        address: str,
        identity: dict[str, Any] | None,
        now: float,
        *,
        first: bool,
        events: list[RadioEvent],
    ) -> None:
        entry = self.devices.get(device_id)
        identity_id = identity["id"] if identity else None
        identity_name = identity["name"] if identity else None
        if entry is None:
            entry = _Present(now, None, None, address)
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

    def sweep(self, now: float, events: list[RadioEvent]) -> None:
        limit = now - self.gone_after
        while self.devices:
            device_id, entry = next(iter(self.devices.items()))
            if entry.last_at >= limit:
                break
            self.devices.popitem(last=False)
            self._gone(device_id, entry, now, "silent", events)

    def forget(self, device_id: int) -> None:
        entry = self.devices.pop(device_id, None)
        if entry is not None and entry.identity_id is not None:
            self._drop_identity(entry.identity_id)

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
        self.next_seq = self._meta_int("next_seq", 1)
        # The aggregates that wait for their write (``write_aggregates``).
        self.pending_minutes: dict[tuple[int, int, int], list[Any]] = {}
        self.pending_pairs: dict[tuple[int, int], tuple[float, int]] = {}
        self.pending_devices: dict[int, _Seen] = {}
        self._last_cap_log = 0.0
        self._cap_logged: dict[str, int] = {}
        self._stats_at = 0.0
        now = time.time() if now is None else now
        self.session = int(
            self.conn.execute(
                "INSERT INTO sessions (started_at) VALUES (?) RETURNING id", (now,)
            ).fetchone()[0]
        )
        self.counts.session_started_at = now
        self.aggregated_at = now
        self._load_scanners()
        self._recover()
        if self.pending_minutes:
            self.write_aggregates(now)
        self.presence.seed(
            self.conn.execute(
                "SELECT id, address, identity_id, identity_name, last_seen FROM devices"
                " WHERE last_seen >= ? ORDER BY last_seen LIMIT ?",
                (now - config.gone_after_seconds, budget.present_cap),
            ).fetchall()
        )
        self.refresh_stats(now, force=True)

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
        records = [
            (batch.source, scanner, record)
            for batch in batches
            for scanner, record in batch.records
        ]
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
        for device_id, address, identity, first in heard:
            self.presence.heard(
                device_id, address, identity, now, first=first, events=events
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
        self.next_seq = self._meta_int("next_seq", 1)
        self._recover()

    def _write(
        self, records: list[tuple[str, Scanner, dict[str, Any]]], now: float
    ) -> tuple[
        list[tuple[int, Scanner, dict[str, Any]]],
        list[tuple[int, str, dict[str, Any] | None, bool]],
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
        conn.execute(
            "INSERT OR REPLACE INTO marks (at, seq) VALUES (?, ?)", (now, self.next_seq)
        )
        self._set_meta("next_seq", seq)
        conn.execute(
            "UPDATE sessions SET last_write_at = ? WHERE id = ?", (now, self.session)
        )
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
        devices = self.pending_devices
        for _seq, t, _scanner, device_id, _rssi, _payload in rows:
            seen = devices.get(device_id)
            if seen is None:
                devices[device_id] = _Seen("", t, t)
            else:
                seen.last_t = max(seen.last_t, t)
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
    ) -> tuple[dict[str, int], list[tuple[int, str, dict[str, Any] | None, bool]]]:
        conn = self.conn
        cache = self.addresses
        ids: dict[str, int] = {}
        heard: list[tuple[int, str, dict[str, Any] | None, bool]] = []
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
            heard.append((device_id, address, identity, first))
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

    def sweep(self, now: float) -> list[RadioEvent]:
        """The ``device_gone`` and ``identity_gone`` events up to now."""
        events: list[RadioEvent] = []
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
        ``RAW_FLOOR_SECONDS``."""
        deadline = time.perf_counter() + budget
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
        conn.execute(
            "DELETE FROM marks WHERE at IN (SELECT at FROM marks WHERE seq < ?"
            " ORDER BY at LIMIT ?) AND seq < ?",
            (upper, ROW_CHUNK, upper),
        )
        self.counts.deleted_raw += deleted
        if over_cap:
            self._cap_log("raw records", deleted, now)
        return deleted > 0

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
        rows = conn.execute(
            "DELETE FROM devices WHERE id IN"
            " (SELECT id FROM devices WHERE last_seen < ?"
            " ORDER BY last_seen LIMIT ?) RETURNING id, address",
            (keep, ROW_CHUNK),
        ).fetchall()
        if not rows:
            return False
        conn.executemany("DELETE FROM pairs WHERE device = ?", [(r[0],) for r in rows])
        for device_id, address in rows:
            self.addresses.pop(address, None)
            self.presence.forget(device_id)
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
        with contextlib.suppress(sqlite3.Error):
            if self.pending_minutes or self.pending_devices:
                self.write_aggregates(now)
            self.conn.execute(
                "UPDATE sessions SET stopped_at = ? WHERE id = ?", (now, self.session)
            )
            self.conn.execute(
                "DELETE FROM sessions"
                " WHERE coalesce(stopped_at, last_write_at, started_at) < ?",
                (now - self.long_window,),
            )
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.close()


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
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join, 30)
        self._thread = None
        readers = self._readers
        self._readers = None
        if readers is not None:
            await asyncio.to_thread(readers.shutdown, wait=True)

    # ------------------------------------------------------------- the sink

    def add(self, batch: RadioBatch) -> None:
        """Take the records of one link message (on the event loop)."""
        self.messages += 1
        self.invalid += batch.invalid
        count = len(batch.records)
        self.received += count
        if not count:
            return
        with self._lock:
            if (
                self._thread is None
                or self._buffered + count > self.budget.buffer_records
            ):
                self.dropped += count
                drop = True
            else:
                self._buffer.append(batch)
                self._buffered += count
                drop = False
        if drop:
            now = time.time()
            if now - self._last_drop_log >= LOG_EVERY_SECONDS:
                self._last_drop_log = now
                _LOG.warning(
                    "the radio store buffer is full (%d records): it dropped %d"
                    " records in all",
                    self.budget.buffer_records,
                    self.dropped,
                )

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
        write and sweep. It must return at once."""
        self._event_listeners.append(listener)
        return lambda: self._remove(self._event_listeners, listener)

    @staticmethod
    def _remove(items: list[Any], listener: Any) -> None:
        with contextlib.suppress(ValueError):
            items.remove(listener)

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

    async def records_after(self, **kwargs: Any) -> dict[str, Any]:
        """The raw records after a seq or a time (``reader.records_after``)."""
        return await self._read(queries.records_after, **kwargs)

    async def gaps(self, **kwargs: Any) -> list[dict[str, Any]]:
        """The gaps between the runs of the store (``reader.gaps``)."""
        return await self._read(queries.gaps, **kwargs)

    # --------------------------------------------------------- writer thread

    def _take(self) -> list[RadioBatch]:
        with self._lock:
            batches = list(self._buffer)
            self._buffer.clear()
            self._buffered = 0
        return batches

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
        batches = self._take()
        try:
            stored, events = writer.write(batches, now)
        except Exception:
            writer.counts.write_errors += 1
            self.dropped += sum(len(b.records) for b in batches)
            _LOG.exception("the radio store could not write %d messages", len(batches))
        events += writer.sweep(now)
        if retention:
            try:
                writer.retention(now)
            except Exception:
                _LOG.exception("the radio store retention failed")
        writer.refresh_stats(now)
        self._snapshot = writer.counts.snapshot()
        if stored is not None or events:
            loop = self._loop
            if loop is not None:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._deliver, stored, events)
