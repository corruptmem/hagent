"""The radio store (TASK-254.2, ``hagent_app.radio.store``).

The addresses, scanners, areas and identities are made up.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.radio import RadioBatch, RadioConfig, Scanner
from hagent_app.radio import reader as queries
from hagent_app.radio.schema import connect
from hagent_app.radio.store import Budget, RadioEvent, RadioStore, StoredBatch, Writer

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
    assert [d["address"] for d in queries.devices(conn, scanner=DEN.source)] == [
        "02:00:00:00:00:01"
    ]
    assert [d["address"] for d in queries.devices(conn, area="den")] == [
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
    writer.write([batch((HALL, rec(address, T0 + 10, -60)))], T0 + 11)
    writer.write([batch((HALL, rec(address, T0 + 70, -80)))], T0 + 71)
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
    assert first is not None
    assert second is not None
    conn = read(writer)
    page = queries.records_after(conn, after_seq=0)
    assert [r["seq"] for r in page["records"]] == [1, 2, 3]
    # The live fan-out and the read give the same records.
    assert page["records"] == first.views() + second.views()
    assert page["records"][0]["identity"] == PHONE
    assert queries.records_after(conn, after_seq=1, limit=1)["records"][0]["seq"] == 2
    assert queries.records_after(conn, after_seq=3)["records"] == []
    assert queries.records_after(conn, after_seq=3)["last_seq"] == 3
    # A time maps to the first write at or after it.
    assert [r["seq"] for r in queries.records_after(conn, since=T0 + 3)["records"]] == [
        2,
        3,
    ]
    assert queries.records_after(conn, since=T0 + 99)["records"] == []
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


def test_disk_cap_deletes_oldest_raw_first_then_minutes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config = RadioConfig(raw_window_minutes=600, long_window_days=10, disk_cap_mb=1)
    w = Writer(tmp_path / "r.sqlite", config, Budget.of(16))
    # 40 minutes of records: more than 1 MB of raw records and minute rows.
    for minute in range(40):
        at = T0 + minute * 60
        records = [
            (HALL, rec(f"02:00:00:00:{minute:02x}:{i:02x}", at + i * 0.1, -60 - i % 30))
            for i in range(250)
        ]
        w.write([batch(*records)], at)
    now = T0 + 40 * 60
    assert w.used_bytes() > MB
    caplog.set_level(logging.WARNING, logger="hagent_app.radio.store")
    for _ in range(200):
        w.retention(now)
        if w.used_bytes() <= MB:
            break
    assert w.used_bytes() <= MB
    conn = read(w)
    oldest_raw = conn.execute("SELECT min(t) FROM raw").fetchone()[0]
    # The raw floor (5 minutes) holds before minute rows go.
    assert oldest_raw >= now - 300 - 60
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
    assert Budget.of(128).address_cache == 2 * Budget.of(64).address_cache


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
        conn, device="02:00:00:00:00:01", since=T0, until=T0 + 10**9, resolution="raw"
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
    """The two target queries of AC3: one device over the long window and
    all devices of one scanner over one hour. Each one reads an index range,
    never the whole table."""
    writer.write([batch((HALL, rec("02:00:00:00:00:01", T0)))], T0)
    conn = read(writer)
    device_plan = _plan(
        conn,
        "SELECT m.minute, m.scanner, m.device, m.rssi_sum, m.n, m.rssi_min, m.rssi_max"
        " FROM minutes m WHERE m.device = ? AND m.minute >= ? AND m.minute < ?"
        " ORDER BY m.minute LIMIT ?",
        (1, 0, 10, 10),
    )
    assert (
        "USING INDEX minutes_device (device=? AND minute>? AND minute<?)" in device_plan
    )
    assert "SCAN" not in device_plan
    scanner_plan = _plan(
        conn,
        "SELECT m.minute, m.scanner, m.device, m.rssi_sum, m.n, m.rssi_min, m.rssi_max"
        " FROM minutes m WHERE m.scanner = ? AND m.minute >= ? AND m.minute < ?"
        " ORDER BY m.minute LIMIT ?",
        (1, 0, 10, 10),
    )
    assert "USING PRIMARY KEY (scanner=? AND minute>? AND minute<?)" in scanner_plan
    assert "SCAN" not in scanner_plan
    raw_plan = _plan(
        conn,
        "SELECT r.t FROM raw r WHERE r.device = ? AND r.t >= ? AND r.t < ?"
        " ORDER BY r.t",
        (1, 0, 10),
    )
    assert "raw_device (device=? AND t>? AND t<?)" in raw_plan
    resume_plan = _plan(
        conn, "SELECT seq FROM raw WHERE seq > ? ORDER BY seq LIMIT 10", (0,)
    )
    assert "USING INTEGER PRIMARY KEY" in resume_plan
    conn.close()


# --------------------------------------------------------- the store component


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
    store.add(batch((HALL, rec("02:00:00:00:00:01", T0))))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if batches:
            break
    assert [r[0] for r in batches[0].records] == [1]
    assert [e.kind for e in events] == ["device_new"]
    unsubscribe()
    assert (await store.device("02:00:00:00:00:01")) is not None
    assert [s["source"] for s in await store.scanners()] == [HALL.source]
    assert len(await store.devices(limit=5)) == 1
    page = await store.records_after(after_seq=0)
    assert page["records"] == batches[0].views()
    history = await store.history(device="02:00:00:00:00:01", since=T0, until=T0 + 60)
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


async def test_full_buffer_drops_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = RadioStore(RadioConfig(flush_seconds=60), tmp_path / "radio.sqlite")
    store.budget = Budget(
        1024, 1024, buffer_records=2, address_cache=10, payload_cache=10, present_cap=10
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
