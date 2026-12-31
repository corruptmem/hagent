"""The radio store (TASK-254.2, ``hagent_app.radio.store``).

The addresses, scanners, areas and identities are made up.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.radio import RadioBatch, RadioConfig, Scanner
from hagent_app.radio import reader as queries
from hagent_app.radio.schema import connect
from hagent_app.radio.store import Budget, RadioStore, Writer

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
