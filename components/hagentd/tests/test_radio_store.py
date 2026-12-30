"""The radio store (TASK-254.2, ``hagent_app.radio.store``).

The addresses, scanners, areas and identities are made up.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.radio import RadioBatch, RadioConfig, Scanner, parse_batch
from hagent_app.radio import reader as queries
from hagent_app.radio.schema import connect
from hagent_app.radio.store import Budget, RadioEvent, RadioStore, StoredBatch, Writer
from helpers.wait import polls, wait_until
from test_radio import message, record

T0 = 1_797_000_000.0  # 2026-12-11, a whole minute
HALL = Scanner("AA:BB:CC:00:00:01", "Hall proxy", "dev-hall", "hall", True)
DEN = Scanner("AA:BB:CC:00:00:02", "Den proxy", "dev-den", "den", False)
PHONE = {"id": "irk-0123456789abcdef", "name": "Test phone"}


def rec(address: str, t: float, rssi: int = -60, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "address": address,
        "rssi": rssi,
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
    base.update(extra)
    return base


def batch(*items: tuple[Scanner, dict[str, Any]]) -> RadioBatch:
    return RadioBatch(source="bluetooth", records=list(items))


@pytest.fixture
def writer(tmp_path: Path) -> Iterator[Writer]:
    config = RadioConfig()
    w = Writer(
        tmp_path / "radio" / "radio.sqlite", config, Budget.of(config.memory_cap_mb)
    )
    yield w
    w.close(T0)


def read(writer: Writer) -> sqlite3.Connection:
    return connect(writer.path, cache_kib=1024, read_only=True)


# ------------------------------------------------------------- write and read


def test_write_and_read_back(writer: Writer) -> None:
    stored, events = writer.write(
        [
            batch(
                (
                    HALL,
                    rec(
                        "02:00:00:00:00:01",
                        T0 + 1,
                        -50,
                        manufacturer_data={"76": "0215"},
                    ),
                ),
                (DEN, rec("02:00:00:00:00:01", T0 + 2, -80)),
                (HALL, rec("02:00:00:00:00:01", T0 + 3, -54, name="Tag")),
                (HALL, rec("42:00:00:00:00:02", T0 + 4, -70, identity=PHONE)),
            )
        ],
        T0 + 5,
    )
    writer.write_aggregates(T0 + 5)
    assert stored is not None
    assert [s for s, _sc, _r in stored.records] == [1, 2, 3, 4]
    kinds = [(e.kind, e.address, e.first) for e in events]
    assert kinds == [
        ("device_new", "02:00:00:00:00:01", True),
        ("device_new", "42:00:00:00:00:02", True),
        ("identity_seen", "42:00:00:00:00:02", False),
    ]
    conn = read(writer)
    assert [s["source"] for s in queries.scanners(conn)] == [HALL.source, DEN.source]
    assert queries.scanners(conn)[0]["area_id"] == "hall"

    one = queries.device(conn, "02:00:00:00:00:01")
    assert one is not None
    assert (one["first_seen"], one["last_seen"]) == (T0 + 1, T0 + 3)
    assert one["name"] == "Tag"
    assert one["manufacturer_ids"] == [76]
    assert [(s["source"], s["rssi"]) for s in one["scanners"]] == [
        (HALL.source, -54),
        (DEN.source, -80),
    ]
    assert one["payload"]["name"] == "Tag"
    assert queries.device(conn, "02:00:00:00:00:99") is None

    # Filters.
    assert [d["address"] for d in queries.devices(conn)] == [
        "42:00:00:00:00:02",
        "02:00:00:00:00:01",
    ]
    assert [d["address"] for d in queries.devices(conn, resolved=True)] == [
        "42:00:00:00:00:02"
    ]
    assert [d["address"] for d in queries.devices(conn, identity=PHONE["id"])] == [
        "42:00:00:00:00:02"
    ]
    assert [d["address"] for d in queries.devices(conn, manufacturer=76)] == [
        "02:00:00:00:00:01"
    ]
    assert [
        d["address"] for d in queries.devices(conn, scanner=DEN.source, since=T0)
    ] == ["02:00:00:00:00:01"]
    assert [d["address"] for d in queries.devices(conn, area="den", since=T0)] == [
        "02:00:00:00:00:01"
    ]
    assert queries.devices(conn, since=T0 + 3.5, scanner=DEN.source) == []
    assert len(queries.devices(conn, limit=1)) == 1
    listed = queries.devices(conn, resolved=False)[0]
    assert listed["strongest"] == HALL.source
    assert listed["scanners"] == 2

    # History: raw and per minute.
    raw = queries.history(
        conn, device="02:00:00:00:00:01", since=T0, until=T0 + 60, resolution="raw"
    )
    assert [(r["scanner"], r["rssi"]) for r in raw["rows"]] == [
        (HALL.source, -50),
        (DEN.source, -80),
        (HALL.source, -54),
    ]
    minute = queries.history(conn, scanner=HALL.source, since=T0, until=T0 + 60)
    rows = {r["address"]: r for r in minute["rows"]}
    assert rows["02:00:00:00:00:01"]["rssi_mean"] == -52
    assert rows["02:00:00:00:00:01"]["count"] == 2
    assert (
        rows["02:00:00:00:00:01"]["rssi_min"],
        rows["02:00:00:00:00:01"]["rssi_max"],
    ) == (
        -54,
        -50,
    )
    assert queries.history(conn, device="nope", since=T0, until=T0 + 60)["rows"] == []
    with pytest.raises(ValueError, match="give a device"):
        queries.history(conn, since=T0, until=T0 + 60)
    conn.close()


def test_minute_rows_merge_across_writes_and_buckets(writer: Writer) -> None:
    address = "02:00:00:00:00:01"
    writer.write([batch((HALL, rec(address, T0 + 1, -40)))], T0 + 2)
    # The minute rows wait in memory; a second write of the same minute
    # merges into the row on disk.
    writer.write_aggregates(T0 + 2)
    writer.write([batch((HALL, rec(address, T0 + 10, -60)))], T0 + 11)
    writer.write([batch((HALL, rec(address, T0 + 70, -80)))], T0 + 71)
    writer.write_aggregates(T0 + 71)
    conn = read(writer)
    rows = queries.history(conn, device=address, since=T0, until=T0 + 120)["rows"]
    assert [(r["time"], r["count"], r["rssi_mean"]) for r in rows] == [
        (T0, 2, -50),
        (T0 + 60, 1, -80),
    ]
    joined = queries.history(
        conn, device=address, since=T0, until=T0 + 120, bucket_minutes=2
    )
    assert [(r["count"], r["rssi_min"], r["rssi_max"]) for r in joined["rows"]] == [
        (3, -80, -40)
    ]
    cut = queries.history(conn, device=address, since=T0, until=T0 + 120, limit=1)
    assert cut["truncated"] is True
    conn.close()


def test_records_after_seq_and_time(writer: Writer) -> None:
    first, _ = writer.write(
        [batch((HALL, rec("02:00:00:00:00:01", T0 + 1, identity=PHONE)))], T0 + 2
    )
    second, _ = writer.write(
        [
            batch(
                (DEN, rec("02:00:00:00:00:02", T0 + 3)),
                (HALL, rec("02:00:00:00:00:01", T0 + 4)),
            )
        ],
        T0 + 5,
    )
    # A mark at most each MARK_SECONDS: the write at T0 + 5 has none.
    third, _ = writer.write([batch((HALL, rec("02:00:00:00:00:03", T0 + 9)))], T0 + 9)
    assert first is not None
    assert second is not None
    assert third is not None
    conn = read(writer)
    assert conn.execute("SELECT at, seq FROM marks ORDER BY at").fetchall() == [
        (T0 + 2, 1),
        (T0 + 9, 4),
    ]
    page = queries.records_after(conn, after_seq=0, limit=3)
    assert [r["seq"] for r in page["records"]] == [1, 2, 3]
    # The live fan-out and the read give the same records.
    assert page["records"] == first.views() + second.views()
    assert page["records"][0]["identity"] == PHONE
    assert queries.records_after(conn, after_seq=1, limit=1)["records"][0]["seq"] == 2
    assert queries.records_after(conn, after_seq=4)["records"] == []
    assert queries.records_after(conn, after_seq=4)["last_seq"] == 4

    def since(at: float) -> list[int]:
        return [r["seq"] for r in queries.records_after(conn, since=at)["records"]]

    # A time maps to the last mark at or before it: the coarse marks can
    # give some records written before it, never fewer.
    assert since(T0 + 3) == [1, 2, 3, 4]
    assert since(T0 + 9) == [4]
    assert since(T0 + 99) == [4]
    # Before the first mark: from the oldest record.
    assert since(T0) == [1, 2, 3, 4]
    with pytest.raises(ValueError, match="after_seq or since"):
        queries.records_after(conn)
    conn.close()


# ------------------------------------------------------------------- retention


def test_retention_deletes_old_raw_and_minutes(tmp_path: Path) -> None:
    config = RadioConfig(raw_window_minutes=10, long_window_days=1)
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16))
    old, new = "02:00:00:00:00:01", "02:00:00:00:00:02"
    w.write([batch((HALL, rec(old, T0, -50)))], T0)
    w.write([batch((HALL, rec(new, T0 + 1200, -50)))], T0 + 1200)
    # Raw records go only after their aggregates are on disk.
    w.retention(T0 + 1200)
    assert w.counts.deleted_raw == 0
    w.write_aggregates(T0 + 1200)
    # 20 minutes later: the first raw record is outside the raw window.
    w.retention(T0 + 1200)
    conn = read(w)
    assert [
        r["address"] for r in queries.records_after(conn, after_seq=0)["records"]
    ] == [new]
    assert queries.records_after(conn, after_seq=0)["missed"] is True
    # Its minute row and its device stay for the long window.
    assert queries.device(conn, old) is not None
    assert queries.history(conn, device=old, since=T0, until=T0 + 60)["rows"]
    # Two days later the minute rows, the device and the payloads go.
    later = T0 + 2 * 86400
    w.write([batch((HALL, rec("02:00:00:00:00:03", later, -40)))], later)
    w.write_aggregates(later)
    # The writer thread sweeps before each retention round: a present
    # device stays.
    w.sweep(later)
    for _ in range(5):
        w.retention(later)
    assert queries.device(conn, old) is None
    assert queries.history(conn, device=new, since=T0, until=later)["rows"] == []
    assert conn.execute("SELECT count(*) FROM payloads").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM pairs").fetchone()[0] == 1
    assert w.counts.deleted_devices == 2
    assert old not in w.addresses
    conn.close()
    w.close(later)


def test_disk_cap_deletes_the_oldest_data_first(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Over the disk cap the oldest data goes first: here the old minute rows
    go before the newer raw records."""
    config = RadioConfig(raw_window_minutes=10, long_window_days=10)
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16))
    for minute in range(30):
        at = T0 + minute * 60
        records = [
            (HALL, rec(f"02:00:00:00:{minute:02x}:{i:02x}", at + i * 0.1, -60 - i % 30))
            for i in range(250)
        ]
        w.write([batch(*records)], at)
    now = T0 + 30 * 60
    w.write_aggregates(now)
    w.retention(now)
    conn = read(w)
    raw_before = conn.execute("SELECT count(*), min(t) FROM raw").fetchone()
    # The raw window keeps the last 10 minutes; the minute rows are older.
    assert raw_before[1] >= now - 11 * 60
    assert conn.execute("SELECT min(minute) FROM minutes").fetchone()[0] * 60 == T0
    w.config = RadioConfig(raw_window_minutes=10, long_window_days=10, disk_cap_mb=1)
    assert w.used_bytes() > MB
    caplog.set_level(logging.WARNING, logger="hagent_app.radio.store")
    for _ in range(500):
        w.retention(now)
        if w.used_bytes() <= MB:
            break
    assert w.used_bytes() <= MB
    raw_after = conn.execute("SELECT count(*), min(t) FROM raw").fetchone()
    oldest_minute = conn.execute("SELECT min(minute) FROM minutes").fetchone()[0]
    assert w.counts.deleted_minutes > 0
    # A raw record went only when no minute row was older than it.
    if raw_after[0] < raw_before[0]:
        assert oldest_minute is None or oldest_minute * 60 >= raw_before[1] - 60
    # The floor of 1 minute stays.
    assert conn.execute("SELECT max(t) FROM raw").fetchone()[0] >= now - 60
    assert w.counts.cap_deletes > 0
    assert "disk cap" in caplog.text
    conn.close()
    w.close(now)


MB = 1024 * 1024


# --------------------------------------------------------------------- events


def test_gone_and_identity_events(tmp_path: Path) -> None:
    config = RadioConfig(gone_after_seconds=300)
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16))
    a, b = "42:00:00:00:00:01", "43:00:00:00:00:02"
    _, events = w.write(
        [batch((HALL, rec(a, T0, identity=PHONE)), (HALL, rec(b, T0, identity=PHONE)))],
        T0,
    )
    assert [e.kind for e in events] == ["device_new", "identity_seen", "device_new"]
    _, events = w.write([batch((HALL, rec(b, T0 + 200, identity=PHONE)))], T0 + 200)
    assert events == []
    assert [e.kind for e in w.sweep(T0 + 301)] == ["device_gone"]
    gone = w.sweep(T0 + 501)
    assert [(e.kind, e.address) for e in gone] == [
        ("device_gone", b),
        ("identity_gone", b),
    ]
    assert gone[1].identity_id == PHONE["id"]
    # Back again: new, but not first.
    _, events = w.write([batch((HALL, rec(a, T0 + 600)))], T0 + 600)
    assert [(e.kind, e.first) for e in events] == [("device_new", False)]
    w.close(T0 + 600)


def test_present_set_has_a_cap(tmp_path: Path) -> None:
    w = Writer(tmp_path / "r.sqlite", RadioConfig(), Budget.of(16))
    w.presence.cap = 3
    _, events = w.write(
        [batch(*[(HALL, rec(f"02:00:00:00:00:{i:02x}", T0)) for i in range(5)])], T0
    )
    gone = [e for e in events if e.kind == "device_gone"]
    assert [e.reason for e in gone] == ["cap", "cap"]
    assert len(w.presence.devices) == 3
    w.close(T0)


def test_caches_stay_bounded(tmp_path: Path) -> None:
    budget = Budget(
        writer_cache_kib=1024,
        reader_cache_kib=1024,
        buffer_records=1000,
        address_cache=50,
        payload_cache=20,
        present_cap=40,
        bucket_cap=45,
    )
    w = Writer(tmp_path / "r.sqlite", RadioConfig(), budget)
    for n in range(10):
        w.write(
            [
                batch(
                    *[
                        (
                            HALL,
                            rec(f"02:00:00:00:{n:02x}:{i:02x}", T0 + n, raw=f"{n}{i}"),
                        )
                        for i in range(30)
                    ]
                )
            ],
            T0 + n,
        )
    assert len(w.addresses) == 50
    assert len(w.payloads) == 20
    assert len(w.presence.devices) == 40
    # The pending minute rows went to disk early at their cap.
    assert len(w.pending_minutes) < 45 + 30
    assert w.counts.aggregate_writes >= 5
    # An address that left the cache keeps its ID.
    w.write([batch((HALL, rec("02:00:00:00:00:00", T0 + 20)))], T0 + 20)
    conn = read(w)
    assert conn.execute("SELECT count(*) FROM devices").fetchone()[0] == 300
    conn.close()
    w.close(T0)


def test_budget_from_memory_cap() -> None:
    budget = Budget.of(64)
    assert budget.writer_cache_kib == 16 * 1024
    assert budget.reader_cache_kib == 8 * 1024
    assert budget.buffer_records > 10_000
    assert Budget.of(128).address_cache >= 2 * Budget.of(64).address_cache - 1


# ----------------------------------------------------------- restart and gaps


def test_restart_keeps_data_and_shows_the_gap(tmp_path: Path) -> None:
    path = tmp_path / "r.sqlite"
    w = Writer(path, RadioConfig(), Budget.of(16))
    w.write([batch((HALL, rec("02:00:00:00:00:01", T0)))], T0)
    w.close(T0 + 10)
    w = Writer(path, RadioConfig(), Budget.of(16), now=T0 + 90)
    # The device is still present after a short restart: no device_new.
    _, events = w.write([batch((HALL, rec("02:00:00:00:00:01", T0 + 100)))], T0 + 100)
    assert events == []
    assert w.next_seq == 3
    conn = read(w)
    assert [r["seq"] for r in queries.records_after(conn, after_seq=0)["records"]] == [
        1,
        2,
    ]
    gap = queries.gaps(conn)
    assert len(gap) == 1
    assert gap[0]["from"] == T0
    assert gap[0]["reason"] == "stopped"
    assert gap[0]["to"] > T0
    # A run that ends without a stop (a crash) shows as unknown.
    w.conn.close()
    w2 = Writer(path, RadioConfig(), Budget.of(16), now=T0 + 200)
    gaps = queries.gaps(conn)
    assert [g["reason"] for g in gaps] == ["stopped", "unknown"]
    assert gaps[1]["from"] == T0 + 100
    history = queries.history(
        conn, device="02:00:00:00:00:01", since=T0, until=T0 + 3600, resolution="raw"
    )
    assert len(history["gaps"]) == 2
    assert queries.gaps(conn, since=T0 + 10**10) == []
    conn.close()
    w2.close(T0)


def test_unknown_schema_version_refuses(tmp_path: Path) -> None:
    from hagent_app.radio.schema import RadioSchemaError  # noqa: PLC0415

    path = tmp_path / "r.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(RadioSchemaError):
        Writer(path, RadioConfig(), Budget.of(16))


# ---------------------------------------------------------------- query plans


def _plan(conn: sqlite3.Connection, sql: str, args: tuple[Any, ...]) -> str:
    return " | ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, args))


def test_target_queries_use_indexes(writer: Writer) -> None:
    """The two target queries of AC3 (the SQL of ``reader._minute_history``):
    one device over the long window is one range of the primary key, and all
    devices of one scanner over one hour is one range of the scanner index.
    Neither reads the whole table. The raw reads use seq ranges."""
    writer.write([batch((HALL, rec("02:00:00:00:00:01", T0)))], T0)
    conn = read(writer)
    select = (
        "SELECT m.minute, m.scanner, m.device, m.rssi_sum, m.n, m.rssi_min,"
        " m.rssi_max FROM minutes m WHERE "
    )
    device_plan = _plan(
        conn,
        select + "m.device = ? AND m.minute >= ? AND m.minute < ?"
        " ORDER BY m.minute LIMIT ?",
        (1, 0, 10, 10),
    )
    assert "USING PRIMARY KEY (device=? AND minute>? AND minute<?)" in device_plan
    assert "SCAN" not in device_plan
    assert "TEMP B-TREE" not in device_plan
    scanner_plan = _plan(
        conn,
        select + "m.scanner = ? AND m.minute >= ? AND m.minute < ?"
        " ORDER BY m.minute LIMIT ?",
        (1, 0, 10, 10),
    )
    assert (
        "USING INDEX minutes_scanner (scanner=? AND minute>? AND minute<?)"
        in scanner_plan
    )
    assert "SCAN" not in scanner_plan
    raw_plan = _plan(
        conn,
        "SELECT r.t FROM raw r WHERE r.seq >= ? AND r.seq < ? AND r.device = ?"
        " AND r.t >= ? AND r.t < ?",
        (0, 10, 1, 0, 10),
    )
    assert "USING INTEGER PRIMARY KEY (rowid>? AND rowid<?)" in raw_plan
    resume_plan = _plan(
        conn, "SELECT seq FROM raw WHERE seq > ? ORDER BY seq LIMIT 10", (0,)
    )
    assert "USING INTEGER PRIMARY KEY" in resume_plan
    conn.close()


def test_crash_recovers_the_pending_aggregates(tmp_path: Path) -> None:
    """The minute rows wait in memory for up to a minute. After a crash the
    next start builds them again from the raw records."""
    path = tmp_path / "r.sqlite"
    w = Writer(path, RadioConfig(), Budget.of(16), now=T0)
    address = "02:00:00:00:00:01"
    w.write(
        [batch((HALL, rec(address, T0 + 1, -50)), (DEN, rec(address, T0 + 2, -70)))],
        T0 + 3,
    )
    w.write_aggregates(T0 + 3)
    w.write(
        [
            batch(
                (
                    HALL,
                    rec(
                        address,
                        T0 + 4,
                        -60,
                        name="Tag",
                        identity=PHONE,
                        manufacturer_data={"76": "02"},
                    ),
                )
            )
        ],
        T0 + 5,
    )
    w.conn.close()  # a crash: no aggregate write, no stop
    w = Writer(path, RadioConfig(), Budget.of(16), now=T0 + 30)
    assert w.counts.recovered == 1
    conn = read(w)
    rows = queries.history(conn, device=address, since=T0, until=T0 + 60)["rows"]
    assert sorted((r["scanner"], r["count"]) for r in rows) == [
        (HALL.source, 2),
        (DEN.source, 1),
    ]
    one = queries.device(conn, address)
    assert one is not None
    assert one["last_seen"] == T0 + 4
    # M-6: the name, the identity and the manufacturer IDs of the lost
    # minute come back from the payloads.
    assert one["name"] == "Tag"
    assert one["identity"] == PHONE
    assert one["manufacturer_ids"] == [76]
    # The seq goes on after the raw records, not after the stale meta.
    assert w.next_seq == 4
    conn.close()
    w.close(T0 + 30)


# --------------------------------------------------------- the store component


class Clock:
    """The wall clock of the store. Only the test moves it, so the speed of the
    machine changes no result."""

    def __init__(self) -> None:
        self.now = T0
        # The time of each sweep that the writer thread finished.
        self.sweeps: list[float] = []

    def time(self) -> float:
        return self.now

    async def move(self, now: float) -> None:
        """Set the time. Return after a whole round of the writer at this time,
        with its events delivered."""
        self.now = now
        # One round can still run with the time before. The next one uses the new
        # time, and it queues its events before the sweep of the third one.
        done = len(self.sweeps) + 3
        await wait_until(lambda: len(self.sweeps) >= done)
        await asyncio.sleep(0)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    sweep = Writer.sweep

    def counted(self: Writer, now: float, **kwargs: Any) -> list[RadioEvent]:
        events = sweep(self, now, **kwargs)
        found.sweeps.append(now)
        return events

    monkeypatch.setattr(Writer, "sweep", counted)
    monkeypatch.setattr(
        "hagent_app.radio.store.time",
        SimpleNamespace(**{**vars(time), "time": found.time}),
    )
    return found


async def test_store_component_writes_and_fans_out(tmp_path: Path) -> None:
    store = RadioStore(RadioConfig(flush_seconds=0.05), tmp_path / "radio.sqlite")
    await store.open()
    batches: list[StoredBatch] = []
    events: list[RadioEvent] = []
    store.subscribe(batches.append)
    unsubscribe = store.subscribe_events(events.extend)

    def broken(_batch: StoredBatch) -> None:
        raise RuntimeError

    store.subscribe(broken)
    now = time.time()
    store.add(batch((HALL, rec("02:00:00:00:00:01", now))))
    await wait_until(lambda: bool(batches and events))
    assert [r[0] for r in batches[0].records] == [1]
    assert [e.kind for e in events] == ["device_new"]
    unsubscribe()
    assert (await store.device("02:00:00:00:00:01")) is not None
    assert [s["source"] for s in await store.scanners()] == [HALL.source]
    assert len(await store.devices(limit=5)) == 1
    page = await store.records_after(after_seq=0)
    assert page["records"] == batches[0].views()
    # The minute rows wait for the aggregate write: the raw records have
    # the newest data.
    history = await store.history(
        device="02:00:00:00:00:01", since=now - 60, until=now + 60, resolution="raw"
    )
    assert len(history["rows"]) == 1
    assert await store.gaps() == []
    stats = store.stats()
    assert stats["records"] == 1
    assert stats["store"]["written"] == 1
    assert stats["store"]["used_bytes"] > 0
    assert stats["retention"]["long_window_days"] == 10
    await store.stop()
    # A stopped store drops what it gets.
    store.add(batch((HALL, rec("02:00:00:00:00:02", T0))))
    assert store.dropped == 1
    with pytest.raises(RuntimeError, match="not open"):
        await store.scanners()


async def test_a_broken_file_does_not_stop_the_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "radio" / "radio.sqlite"
    path.parent.mkdir()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    store = RadioStore(path=path)
    config = SimpleNamespace(section=lambda _name, cls: cls(), data_dir=tmp_path)
    await store.start(SimpleNamespace(config=config))  # type: ignore[arg-type]
    assert "RadioSchemaError" in (store.stats()["error"] or "")
    assert "could not open" in caplog.text
    store.add(batch((HALL, rec("02:00:00:00:00:01", T0))))
    assert store.stats()["dropped"] == 1
    await store.stop()


async def test_full_buffer_drops_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = RadioStore(RadioConfig(flush_seconds=60), tmp_path / "radio.sqlite")
    store.budget = Budget(
        1024,
        1024,
        buffer_records=2,
        address_cache=10,
        payload_cache=10,
        present_cap=10,
        bucket_cap=10,
    )
    await store.open()
    caplog.set_level(logging.WARNING, logger="hagent_app.radio.store")
    store.add(
        batch(
            (HALL, rec("02:00:00:00:00:01", T0)), (HALL, rec("02:00:00:00:00:02", T0))
        )
    )
    store.add(batch((HALL, rec("02:00:00:00:00:03", T0))))
    assert store.dropped == 1
    assert "buffer is full" in caplog.text
    await store.stop()
    # The stop wrote the buffer.
    conn = connect(tmp_path / "radio.sqlite", cache_kib=1024, read_only=True)
    assert conn.execute("SELECT count(*) FROM raw").fetchone()[0] == 2
    assert conn.execute("SELECT stopped_at FROM sessions").fetchone()[0] is not None
    conn.close()


# ------------------------------------------------------- fix round 1 (review)


def test_retention_keeps_a_device_heard_again(tmp_path: Path) -> None:
    """I-1: the device row on disk has an old ``last_seen`` while its new
    time waits for the aggregate write. Retention must not delete it: that
    left orphan minute rows and raw records, and a second ``device_new``."""
    config = RadioConfig(long_window_days=0.01)  # 864 s
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16), now=T0)
    address = "02:00:00:00:00:01"
    w.write([batch((HALL, rec(address, T0)))], T0)
    w.write_aggregates(T0 + 1)
    w.write_aggregates(T0 + 810)
    w.write([batch((HALL, rec(address, T0 + 820)))], T0 + 820)
    for _ in range(3):
        w.retention(T0 + 870)
    conn = read(w)
    assert conn.execute("SELECT id, address FROM devices").fetchall() == [(1, address)]
    page = queries.records_after(conn, after_seq=0)
    assert [r["address"] for r in page["records"]] == [address]
    w.write_aggregates(T0 + 880)
    _, events = w.write([batch((HALL, rec(address, T0 + 880)))], T0 + 880)
    assert events == []
    orphans = conn.execute(
        "SELECT count(*) FROM minutes WHERE device NOT IN (SELECT id FROM devices)"
    ).fetchone()[0]
    assert orphans == 0
    one = queries.device(conn, address)
    assert one is not None
    assert one["first_seen"] == T0
    conn.close()
    w.close(T0 + 880)


def test_device_ids_are_never_given_twice(tmp_path: Path) -> None:
    """I-1: AUTOINCREMENT on devices and payloads."""
    config = RadioConfig(raw_window_minutes=1, long_window_days=0.01)
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16), now=T0)
    w.write([batch((HALL, rec("02:00:00:00:00:01", T0, raw="a")))], T0)
    w.write_aggregates(T0)
    # Past the long window and the payload margin of one hour.
    later = T0 + 5000
    w.sweep(later)
    for _ in range(5):
        w.retention(later)
    conn = read(w)
    assert conn.execute("SELECT count(*) FROM devices").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM payloads").fetchone()[0] == 0
    w.write([batch((HALL, rec("02:00:00:00:00:02", later, raw="b")))], later)
    assert conn.execute("SELECT id FROM devices").fetchall() == [(2,)]
    assert conn.execute("SELECT id FROM payloads").fetchall() == [(2,)]
    conn.close()
    w.close(later)


def test_history_limits(writer: Writer, monkeypatch: pytest.MonkeyPatch) -> None:
    """I-2 and M-3: a default and a hard maximum of rows, and no raw read
    over more than one hour."""
    address = "02:00:00:00:00:01"
    writer.write(
        [batch(*[(HALL, rec(address, T0 + i * 60)) for i in range(5)])], T0 + 300
    )
    writer.write_aggregates(T0 + 300)
    conn = read(writer)
    assert queries.DEFAULT_ROWS == 10_000
    assert queries.MAX_ROWS == 50_000
    monkeypatch.setattr(queries, "MAX_ROWS", 3)
    cut = queries.history(conn, device=address, since=T0, until=T0 + 600, limit=10**9)
    assert len(cut["rows"]) == 3
    assert cut["truncated"] is True
    with pytest.raises(ValueError, match="at most 60 minutes"):
        queries.history(
            conn, device=address, since=T0, until=T0 + 3601, resolution="raw"
        )
    raw = queries.history(
        conn, device=address, since=T0, until=T0 + 3600, resolution="raw"
    )
    assert len(raw["rows"]) == 3
    conn.close()


def test_restart_emits_gone_and_keeps_present(tmp_path: Path) -> None:
    """I-3: the devices that were present at the stop and are older than
    ``gone_after_seconds`` at the start go with reason ``restart``; the
    others stay present. ``last_seen`` is the time of the last record."""
    path = tmp_path / "r.sqlite"
    config = RadioConfig(gone_after_seconds=300)
    w = Writer(path, config, Budget.of(16), now=T0)
    a, b, c = "42:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03"
    w.write([batch((HALL, rec(c, T0 - 1)))], T0)
    w.write(
        [batch((HALL, rec(a, T0 + 99, identity=PHONE)), (HALL, rec(b, T0 + 199)))],
        T0 + 200,
    )
    w.close(T0 + 210)
    # 170 s after the stop: c (heard at T0 - 1) is older than 300 s.
    w = Writer(path, config, Budget.of(16), now=T0 + 380)
    gone = [(e.kind, e.address, e.reason, e.last_seen) for e in w.startup_events]
    assert gone == [("device_gone", c, "restart", T0 - 1)]
    present = w.presence.snapshot()
    assert [d["address"] for d in present["devices"]] == [b, a]
    assert present["identities"] == [
        {"id": PHONE["id"], "name": PHONE["name"], "devices": 1, "last_seen": T0 + 99}
    ]
    w.close(T0 + 390)
    # Much later: each device that was present goes, with the identity.
    w = Writer(path, config, Budget.of(16), now=T0 + 5000)
    kinds = [(e.kind, e.address, e.reason) for e in w.startup_events]
    assert kinds == [
        ("device_gone", a, "restart"),
        ("identity_gone", a, "restart"),
        ("device_gone", b, "restart"),
    ]
    assert w.startup_events[0].last_seen == T0 + 99
    assert w.presence.snapshot() == {"devices": [], "identities": []}
    w.close(T0 + 5000)


def test_seed_keeps_the_newest_devices(tmp_path: Path) -> None:
    """I-3: over the cap of the present set, the start keeps the newest."""
    path = tmp_path / "r.sqlite"
    w = Writer(path, RadioConfig(), Budget.of(16), now=T0)
    w.write(
        [batch(*[(HALL, rec(f"02:00:00:00:00:{i:02x}", T0 + i)) for i in range(6)])],
        T0 + 10,
    )
    w.close(T0 + 10)
    budget = Budget(1024, 1024, 1000, 1000, 1000, present_cap=3, bucket_cap=1000)
    w = Writer(path, RadioConfig(), budget, now=T0 + 20)
    assert [d["address"] for d in w.presence.snapshot()["devices"]] == [
        "02:00:00:00:00:05",
        "02:00:00:00:00:04",
        "02:00:00:00:00:03",
    ]
    # The oldest is at the front, so the sweep order holds.
    assert [e.address for e in w.sweep(T0 + 303.5)] == ["02:00:00:00:00:03"]
    w.close(T0 + 20)


def test_gap_rows(tmp_path: Path) -> None:
    """I-4: gap rows for a link outage, dropped records and a failed write,
    merged with the gaps between sessions. An open row survives a crash and
    ends at the end of its session."""
    path = tmp_path / "r.sqlite"
    w = Writer(path, RadioConfig(), Budget.of(16), now=T0)
    w.write([batch((HALL, rec("02:00:00:00:00:01", T0)))], T0)
    w.note_gap("open", "link_down", T0 + 10)
    w.note_gap("span", "dropped", T0 + 12, T0 + 13)
    w.write([], T0 + 14)
    conn = read(w)
    assert queries.gaps(conn) == [
        {"from": T0 + 10, "to": None, "reason": "link_down"},
        {"from": T0 + 12, "to": T0 + 13, "reason": "dropped"},
    ]
    w.note_gap("close", "link_down", T0 + 20)
    w.write([batch((HALL, rec("02:00:00:00:00:01", T0 + 20)))], T0 + 20)
    assert queries.gaps(conn, since=T0 + 15)[0] == {
        "from": T0 + 10,
        "to": T0 + 20,
        "reason": "link_down",
    }
    assert queries.gaps(conn, since=T0 + 21) == []
    # Open again, then a crash: the next start ends it at the last write.
    w.note_gap("open", "link_down", T0 + 30)
    w.write([batch((HALL, rec("02:00:00:00:00:01", T0 + 32)))], T0 + 32)
    w.conn.close()
    w = Writer(path, RadioConfig(), Budget.of(16), now=T0 + 100)
    gaps = queries.gaps(conn)
    assert [(g["from"], g["to"], g["reason"]) for g in gaps] == [
        (T0 + 10, T0 + 20, "link_down"),
        (T0 + 12, T0 + 13, "dropped"),
        (T0 + 30, T0 + 32, "link_down"),
        (T0 + 32, T0 + 100, "unknown"),
    ]
    # A history shows them too.
    history = queries.history(
        conn, device="02:00:00:00:00:01", since=T0, until=T0 + 200
    )
    assert len(history["gaps"]) == 4
    conn.close()
    w.close(T0 + 100)


def test_partly_deleted_write_keeps_its_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M-1: a raw delete can cut one write. The mark of that write stays
    (with its seq moved up), so that a read by time does not skip the
    records left."""
    import hagent_app.radio.store as store_module  # noqa: PLC0415

    monkeypatch.setattr(store_module, "RAW_CHUNK", 6)
    config = RadioConfig(raw_window_minutes=1)
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16), now=T0)
    for n in range(3):
        at = T0 + n * 10
        w.write(
            [batch(*[(HALL, rec(f"02:00:00:00:00:{i:02x}", at)) for i in range(4)])],
            at,
        )
    w.write_aggregates(T0 + 200)
    # One raw step deletes 6 records: the first write and half the second.
    assert w._raw_step(T0 + 200, over_cap=False)
    conn = read(w)
    assert conn.execute("SELECT at, seq FROM marks ORDER BY at").fetchall() == [
        (T0 + 10, 7),
        (T0 + 20, 9),
    ]
    page = queries.records_after(conn, since=T0 + 15)
    assert [r["seq"] for r in page["records"]] == [7, 8, 9, 10, 11, 12]
    assert page["missed"] is False
    conn.close()
    w.close(T0 + 200)


def test_close_does_not_wait_for_a_reader(writer: Writer) -> None:
    """M-2: the stop marker goes first and the checkpoint is passive: a
    reader with an open snapshot does not hold the close."""
    writer.write([batch((HALL, rec("02:00:00:00:00:01", T0)))], T0)
    conn = read(writer)
    conn.execute("BEGIN")
    conn.execute("SELECT count(*) FROM raw").fetchone()
    commands: list[str] = []
    writer.conn.set_trace_callback(commands.append)
    writer.close(T0 + 5)
    assert [sql for sql in commands if "wal_checkpoint" in sql.lower()] == [
        "PRAGMA wal_checkpoint(PASSIVE)"
    ]
    conn.execute("COMMIT")
    stopped = conn.execute("SELECT stopped_at, last_write_at FROM sessions").fetchone()
    assert stopped == (T0 + 5, T0)
    conn.close()
    # The fixture closes it again: a second close must be harmless.
    writer.conn = sqlite3.connect(":memory:")


def test_flush_writes_no_hot_rows(writer: Writer) -> None:
    """I-5: a write without aggregates touches neither ``meta`` nor
    ``sessions``; ``last_write_at`` and ``next_seq`` go with the
    aggregates."""
    writer.write([batch((HALL, rec("02:00:00:00:00:01", T0)))], T0)
    conn = read(writer)
    assert conn.execute("SELECT count(*) FROM meta").fetchone()[0] == 0
    assert conn.execute("SELECT last_write_at FROM sessions").fetchone()[0] is None
    writer.write_aggregates(T0 + 1)
    assert dict(conn.execute("SELECT key, value FROM meta").fetchall()) == {
        "aggregated_seq": "1",
        "next_seq": "2",
    }
    assert conn.execute("SELECT last_write_at FROM sessions").fetchone()[0] == T0
    conn.close()


async def test_store_present_link_gaps_and_startup_events(tmp_path: Path) -> None:
    """I-3 and I-4 through the component: ``present()``, the restart events
    for a listener that subscribes after the open, ``link_state`` and the
    gap row of a full buffer."""
    path = tmp_path / "radio.sqlite"
    config = RadioConfig(flush_seconds=0.05, gone_after_seconds=300)
    old = time.time() - 1000
    w = Writer(path, config, Budget.of(16), now=old)
    w.write([batch((HALL, rec("02:00:00:00:00:09", old, identity=PHONE)))], old)
    w.close(old + 1)
    store = RadioStore(config, path)
    await store.open()
    events: list[RadioEvent] = []
    store.subscribe_events(events.extend)
    await asyncio.sleep(0)
    assert [(e.kind, e.reason) for e in events] == [
        ("device_gone", "restart"),
        ("identity_gone", "restart"),
    ]
    # The tap is off: no records yet, so a link drop marks nothing.
    store.link_state(False)
    now = time.time()
    store.add(batch((HALL, rec("02:00:00:00:00:01", now))))
    for _ in polls():
        if (await store.present())["devices"]:
            break
        await asyncio.sleep(0.02)
    present = await store.present()
    assert [d["address"] for d in present["devices"]] == ["02:00:00:00:00:01"]
    assert present["identities"] == []
    store.link_state(False)
    store.link_state(True)
    store.add(batch((HALL, rec("02:00:00:00:00:01", time.time()))))
    # A full buffer drops records: a gap row.
    store.budget = Budget(1024, 1024, 1, 10, 10, 10, 10)
    store.add(
        batch(
            (HALL, rec("02:00:00:00:00:01", time.time())),
            (HALL, rec("02:00:00:00:00:02", time.time())),
        )
    )
    reasons: list[str] = []
    for _ in polls():
        reasons = [g["reason"] for g in await store.gaps()]
        if "dropped" in reasons and "link_down" in reasons:
            break
        await asyncio.sleep(0.02)
    assert reasons == ["stopped", "link_down", "dropped"]
    gaps = await store.gaps()
    assert gaps[1]["to"] is not None
    readers = list(store._reader_conns)
    assert readers
    await store.stop()
    # M-8: the stop closes the reader connections.
    assert store._reader_conns == []
    with pytest.raises(sqlite3.ProgrammingError):
        readers[0].execute("SELECT 1")
    with pytest.raises(RuntimeError, match="not open"):
        await store.present()


async def test_link_down_holds_the_gone_sweep(tmp_path: Path, clock: Clock) -> None:
    """TASK-254.3 M-1: while the link is down, a present device does not
    go. When the link comes back, it gets one ``gone_after_seconds`` from
    that time, then the sweep reports it gone (reason ``silent``)."""
    config = RadioConfig(flush_seconds=0.02, gone_after_seconds=300)
    store = RadioStore(config, tmp_path / "radio.sqlite")
    await store.open()
    events: list[RadioEvent] = []
    store.subscribe_events(events.extend)
    store.add(batch((HALL, rec("02:00:00:00:00:01", T0))))
    await clock.move(T0)
    assert [e.kind for e in events] == ["device_new"]
    store.link_state(False)
    # Three times the gone time with the link down: no event.
    up = T0 + 900
    await clock.move(up)
    assert [e.kind for e in events] == ["device_new"]
    store.link_state(True)
    await clock.move(up)
    # The last moment of the grace from the link-up time: still present.
    await clock.move(up + 300)
    assert [e.kind for e in events] == ["device_new"]
    assert (await store.present())["devices"]
    await clock.move(up + 300.5)
    assert [(e.kind, e.reason, e.at) for e in events] == [
        ("device_new", None, T0),
        ("device_gone", "silent", up + 300.5),
    ]
    assert (await store.present())["devices"] == []
    await store.stop()


async def test_open_holds_the_gone_sweep_until_the_link(
    tmp_path: Path, clock: Clock
) -> None:
    """TASK-254.3 M-3: after an app restart, ``seed`` keeps the present
    devices. The sweep waits until the link comes back, so a slow reconnect
    gives no gone event. At link-up each device gets one
    ``gone_after_seconds``."""
    path = tmp_path / "radio.sqlite"
    config = RadioConfig(flush_seconds=0.02, gone_after_seconds=300)
    store = RadioStore(config, path)
    await store.open()
    events: list[RadioEvent] = []
    store.subscribe_events(events.extend)
    # The first records end the hold of the open.
    store.add(batch((HALL, rec("02:00:00:00:00:01", T0))))
    await clock.move(T0)
    assert [e.kind for e in events] == ["device_new"]
    await store.stop()

    restarted = RadioStore(config, path)
    later: list[RadioEvent] = []
    restarted.subscribe_events(later.extend)
    await restarted.open()
    assert (await restarted.present())["devices"]
    # Past the gone time of the last record, with no link: no event.
    up = T0 + 900
    await clock.move(up)
    assert later == []
    assert (await restarted.present())["devices"]
    restarted.link_state(True)
    await clock.move(up)
    await clock.move(up + 300)
    assert later == []
    await clock.move(up + 300.5)
    assert [(e.kind, e.reason, e.at) for e in later] == [
        ("device_gone", "silent", up + 300.5)
    ]
    await restarted.stop()


def test_addresses_and_sources_are_upper_case(writer: Writer) -> None:
    """TASK-254.3 M-5: the store keeps each address and scanner source in
    upper case. A read finds them in either case."""
    lower = Scanner("aa:bb:cc:00:00:0a", "Lower proxy", "dev-low", "hall", True)
    address = "02:ab:cd:00:00:01"
    _, events = writer.write(
        [
            batch(
                (lower, rec(address, T0)),
                (HALL, rec(address.upper(), T0 + 1)),
            )
        ],
        T0 + 1,
    )
    assert [(e.kind, e.address) for e in events] == [("device_new", address.upper())]
    writer.write_aggregates(T0 + 61)
    conn = read(writer)
    assert [r[0] for r in conn.execute("SELECT address FROM devices")] == [
        address.upper()
    ]
    assert sorted(r[0] for r in conn.execute("SELECT source FROM scanners")) == [
        HALL.source,
        lower.source.upper(),
    ]
    for given in (address, address.upper()):
        found = queries.device(conn, given)
        assert found is not None
        assert found["address"] == address.upper()
    rows = queries.history(
        conn, device=address, scanner=lower.source, since=T0, until=T0 + 120
    )["rows"]
    assert [r["scanner"] for r in rows] == [lower.source.upper()]
    heard = queries.devices(conn, scanner=lower.source, since=T0)
    assert [d["address"] for d in heard] == [address.upper()]
    assert (
        queries.pair_count(conn, scanner=lower.source, since=T0, until=T0 + 120, cap=10)
        == 1
    )
    conn.close()


def test_pair_count_is_bounded(writer: Writer) -> None:
    """TASK-254.3 M-2: the count reads the minute rows of one scanner inside
    the range and stops at the cap."""
    writer.write(
        [batch(*[(HALL, rec(f"02:00:00:00:01:{i:02X}", T0 + i)) for i in range(5)])],
        T0 + 5,
    )
    writer.write(
        [batch(*[(HALL, rec(f"02:00:00:00:02:{i:02X}", T0 + 600)) for i in range(3)])],
        T0 + 600,
    )
    writer.write_aggregates(T0 + 700)
    conn = read(writer)

    def count(scanner: str, since: float, until: float, cap: int = 100) -> int:
        return queries.pair_count(
            conn, scanner=scanner, since=since, until=until, cap=cap
        )

    assert count(HALL.source, T0, T0 + 60) == 5
    assert count(HALL.source, T0, T0 + 900) == 8
    assert count(HALL.source, T0 + 300, T0 + 900) == 3
    assert count(HALL.source, T0, T0 + 900, cap=4) == 4
    assert count(DEN.source, T0, T0 + 900) == 0
    assert count("no-such-scanner", T0, T0 + 900) == 0
    conn.close()


def test_radio_time_range(writer: Writer) -> None:
    invalid = parse_batch(message(record("02:00:00:00:00:01", time=1e30)))
    assert invalid.invalid == 1 and not invalid.records
    writer.write([invalid], T0)
    good = parse_batch(message(record("02:00:00:00:00:01", time=T0)))
    stored, _ = writer.write([good], T0 + 1)
    assert stored is not None and len(stored.records) == 1
