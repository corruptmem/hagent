"""The load test of the radio store (TASK-254.2). It runs only on request:

    HAGENT_RADIO_LOAD_TEST=1 scripts/heavy uv run pytest \\
        components/hagentd/tests/test_radio_load.py -s

Three parts:

- ``test_ingest_at_ten_times_the_live_rate``: 5000 records a second (10
  times the rate measured on 2026-12-18) from 33 scanners, through the link
  sink and the writer thread, with rotating random addresses and a small
  disk cap. It checks that the disk cap holds, that the oldest data goes
  first, that the app logs it, and that the memory of the process stays
  flat.
- ``test_write_rate_at_the_live_rate``: the disk writes (``write_bytes``
  of the process) at the live rate, from a store already full to its long
  window, so that the retention deletes old minute rows all the time.
- ``test_query_times_on_ten_days``: 10 days of synthetic minute rows at
  6000 active pairs (about 86 million rows, about 3.9 GB), then the two
  target queries of AC3.

Settings (environment): ``HAGENT_RADIO_LOAD_SECONDS`` (default 300),
``HAGENT_RADIO_LOAD_RATE`` (5000), ``HAGENT_RADIO_LOAD_CAP_MB`` (30),
``HAGENT_RADIO_LOAD_DAYS`` (10), ``HAGENT_RADIO_LOAD_PAIRS`` (6000),
``HAGENT_RADIO_LOAD_REPORT`` (a JSON file for the figures). The write-rate
part: ``HAGENT_RADIO_RATE_SECONDS`` (360), ``HAGENT_RADIO_RATE_RATE`` (500),
``HAGENT_RADIO_RATE_DAYS`` (1).

The addresses, scanners and areas are made up.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import statistics
import time
from pathlib import Path
from typing import Any

import pytest
from hagent_app.radio import RadioConfig, parse_batch
from hagent_app.radio import reader as queries
from hagent_app.radio.schema import connect, open_writer
from hagent_app.radio.store import MIB, RadioStore

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("HAGENT_RADIO_LOAD_TEST") != "1",
        reason="load test: set HAGENT_RADIO_LOAD_TEST=1",
    ),
    pytest.mark.timeout(7200),
]

SCANNERS = 33
DEVICES = 614
MESSAGE_RECORDS = 700


def _env(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _report(key: str, value: dict[str, Any]) -> None:
    print(f"\n{key}: {json.dumps(value, indent=1)}")
    path = os.environ.get("HAGENT_RADIO_LOAD_REPORT")
    if path:
        file = Path(path)
        data = json.loads(file.read_text()) if file.exists() else {}
        data[key] = value
        file.write_text(json.dumps(data, indent=1))


def _rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


def _scanner(i: int) -> dict[str, Any]:
    return {
        "source": f"AA:BB:CC:00:01:{i:02X}",
        "name": f"Proxy {i}",
        "device_id": f"dev-proxy-{i}",
        "area_id": f"area-{i % 12}",
        "connectable": True,
    }


class Fleet:
    """Made-up devices. A quarter are phones with a random address that
    changes every 15 minutes (in load time: every 60 s), so the number of
    addresses grows all the time. A tenth change a counter in their
    payload at each advert."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.rotation = 0
        self.devices = list(range(DEVICES))
        self.hearers = {d: rng.sample(range(SCANNERS), 10) for d in self.devices}

    def address(self, device: int) -> str:
        if device % 4 == 0:  # a phone with a rotating random address
            turn = self.rotation
            return (
                f"4{turn % 4}:{turn // 4 % 256:02X}:00:00:"
                f"{device // 256:02X}:{device % 256:02X}"
            )
        return f"02:00:00:00:{device // 256:02X}:{device % 256:02X}"

    def record(self, device: int, now: float) -> dict[str, Any]:
        counter = self.rng.randrange(256) if device % 10 == 1 else 0
        return {
            "address": self.address(device),
            "rssi": -40 - self.rng.randrange(60),
            "tx_power": None,
            "name": None if device % 3 else f"Tag {device}",
            "manufacturer_data": {"76": f"1005{counter:02x}1c"} if device % 2 else {},
            "service_data": {},
            "service_uuids": [],
            "raw": f"02010607ff4c001005{counter:02x}1c",
            "connectable": True,
            "time": now - self.rng.random(),
            "identity": (
                {"id": f"irk-{device:016x}", "name": f"Phone {device}"}
                if device % 4 == 0
                else None
            ),
        }

    def messages(self, count: int, now: float) -> list[dict[str, Any]]:
        by_scanner: dict[int, list[dict[str, Any]]] = {}
        for _ in range(count):
            device = self.rng.randrange(DEVICES)
            scanner = self.rng.choice(self.hearers[device])
            by_scanner.setdefault(scanner, []).append(self.record(device, now))
        out: list[dict[str, Any]] = []
        current: list[dict[str, Any]] = []
        size = 0
        for scanner, records in by_scanner.items():
            for start in range(0, len(records), MESSAGE_RECORDS):
                part = records[start : start + MESSAGE_RECORDS]
                current.append({**_scanner(scanner), "records": part})
                size += len(part)
                if size >= MESSAGE_RECORDS:
                    out.append({"source": "bluetooth", "scanners": current})
                    current, size = [], 0
        if current:
            out.append({"source": "bluetooth", "scanners": current})
        return out


async def test_ingest_at_ten_times_the_live_rate(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    seconds = int(_env("HAGENT_RADIO_LOAD_SECONDS", 300))
    rate = int(_env("HAGENT_RADIO_LOAD_RATE", 5000))
    cap_mb = int(_env("HAGENT_RADIO_LOAD_CAP_MB", 30))
    caplog.set_level(logging.WARNING, logger="hagent_app.radio.store")
    config = RadioConfig(disk_cap_mb=cap_mb, raw_window_minutes=120)
    path = tmp_path / "radio" / "radio.sqlite"
    store = RadioStore(config, path)
    await store.open()
    events: list[int] = [0]
    store.subscribe_events(lambda batch: events.__setitem__(0, events[0] + len(batch)))
    fleet = Fleet(random.Random(254))  # noqa: S311 - test data
    samples: list[dict[str, float]] = []
    add_ms: list[float] = []
    started = time.monotonic()
    rss_start = _rss_mb()
    try:
        for tick in range(seconds):
            due = started + tick
            await asyncio.sleep(max(0.0, due - time.monotonic()))
            if tick % 60 == 0:
                fleet.rotation += 1
            for message in fleet.messages(rate, time.time()):
                batch = parse_batch(message)
                before = time.perf_counter()
                store.add(batch)
                add_ms.append((time.perf_counter() - before) * 1000)
            if tick % 10 == 0:
                snap = store.stats()["store"]
                samples.append(
                    {
                        "t": tick,
                        "rss_mb": round(_rss_mb(), 1),
                        "used_mb": round(snap.get("used_bytes", 0) / MIB, 1),
                        "file_mb": round(snap.get("file_bytes", 0) / MIB, 1),
                        "wal_mb": round(snap.get("wal_bytes", 0) / MIB, 1),
                        "write_ms": snap.get("last_write_ms", 0.0),
                        "devices": snap.get("devices") or 0,
                    }
                )
        await asyncio.sleep(2 * config.flush_seconds + 0.5)
        stats = store.stats()
        snap = stats["store"]
        oldest = await store.records_after(after_seq=0, limit=1)
    finally:
        await store.stop()
    tables = _table_bytes(path)
    half = len(samples) // 2
    first_max = max(s["rss_mb"] for s in samples[1:half])
    last_max = max(s["rss_mb"] for s in samples[half:])
    result = {
        "seconds": seconds,
        "rate": rate,
        "cap_mb": cap_mb,
        "received": stats["records"],
        "written": snap["written"],
        "dropped": stats["dropped"],
        "records_per_second": snap["records_per_second"],
        "max_write_ms": snap["max_write_ms"],
        "write_ms_median": statistics.median(s["write_ms"] for s in samples),
        "add_ms_max": round(max(add_ms), 3),
        "add_ms_median": round(statistics.median(add_ms), 4),
        "used_mb_last": round(snap["used_bytes"] / MIB, 1),
        "file_mb_last": round(snap["file_bytes"] / MIB, 1),
        "cap_deletes": snap["cap_deletes"],
        "deleted_raw": snap["deleted_raw"],
        "deleted_minutes": snap["deleted_minutes"],
        "deleted_devices": snap["deleted_devices"],
        "devices_last": snap["devices"],
        "events": events[0],
        "rss_mb_start": round(rss_start, 1),
        "rss_mb_first_half_max": first_max,
        "rss_mb_second_half_max": last_max,
        "oldest_seq": oldest["oldest_seq"],
        "aggregate_writes": snap["aggregate_writes"],
        "wal_mb_max": max(s["wal_mb"] for s in samples),
        "tables": tables,
        "samples": samples,
    }
    _report("ingest", result)
    assert stats["dropped"] == 0
    assert snap["written"] == stats["records"]
    # The cap holds within one write of slack.
    assert snap["used_bytes"] <= cap_mb * MIB * 1.05
    assert max(s["used_mb"] for s in samples[half:]) <= cap_mb * 1.05
    assert snap["cap_deletes"] > 0
    assert "disk cap" in caplog.text
    # The oldest raw records went: the store keeps the newest ones.
    assert oldest["oldest_seq"] > 1
    # Memory stays flat: the second half grows by less than 32 MB.
    assert last_max - first_max < 32


def _fill(
    path: Path,
    days: float,
    pairs: int,
    rng: random.Random,
    hearers: dict[int, list[int]] | None = None,
) -> dict[str, Any]:
    """Write ``days`` of minute rows for ``pairs`` active pairs straight
    into a new store file, in minute order like the writer. ``hearers``
    gives the scanners of each device (default: random)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_writer(path, cache_kib=256 * 1024)
    conn.execute("PRAGMA synchronous = OFF")
    now = time.time()
    minutes = int(days * 1440)
    first_minute = int(now // 60) - minutes
    if hearers is None:
        per_device = max(1, round(pairs / DEVICES))
        hearers = {d: rng.sample(range(SCANNERS), per_device) for d in range(DEVICES)}
    conn.execute("BEGIN")
    for i in range(SCANNERS):
        s = _scanner(i)
        conn.execute(
            "INSERT INTO scanners (id, source, kind, name, device_id, area_id,"
            " connectable, first_seen, last_seen)"
            " VALUES (?, ?, 'bluetooth', ?, ?, ?, 1, ?, ?)",
            (i + 1, s["source"], s["name"], s["device_id"], s["area_id"], now, now),
        )
    for d in range(DEVICES):
        conn.execute(
            "INSERT INTO devices (id, address, kind, first_seen, last_seen)"
            " VALUES (?, ?, 'bluetooth', ?, ?)",
            (
                d + 1,
                f"02:00:00:00:{d // 256:02X}:{d % 256:02X}",
                first_minute * 60,
                now,
            ),
        )
        for hearer in hearers[d]:
            conn.execute(
                "INSERT INTO pairs (device, scanner, last_seen, rssi)"
                " VALUES (?, ?, ?, ?)",
                (d + 1, hearer + 1, now, -60),
            )
    conn.execute(
        "INSERT INTO payloads (id, hash, last_used, data) VALUES (1, 1, ?, '{}')",
        (now,),
    )
    conn.execute("COMMIT")
    pair_list = [(s + 1, d + 1) for d in range(DEVICES) for s in hearers[d]]
    started = time.monotonic()
    sql = "INSERT INTO minutes VALUES (?, ?, ?, ?, ?, ?, ?, 1)"
    for block in range(0, minutes, 60):
        conn.execute("BEGIN")
        rows = []
        for minute in range(
            first_minute + block, first_minute + min(block + 60, minutes)
        ):
            for sc, d in pair_list:
                n = rng.randrange(1, 12)
                rssi = -40 - rng.randrange(60)
                rows.append((sc, minute, d, rssi * n, n, rssi - 3, rssi + 3))
        conn.executemany(sql, rows)
        conn.execute("COMMIT")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    rows_total = minutes * len(pair_list)
    size = path.stat().st_size
    conn.close()
    tables = _table_bytes(path)
    return {
        "days": days,
        "pairs": len(pair_list),
        "minute_rows": rows_total,
        "file_mb": round(size / MIB, 1),
        "bytes_per_minute_row": tables["minutes"]["bytes_per_row"],
        "fill_seconds": round(time.monotonic() - started, 1),
        "now": now,
    }


def _write_bytes() -> int:
    """The bytes that this process caused to be written to storage."""
    for line in Path("/proc/self/io").read_text().splitlines():
        if line.startswith("write_bytes:"):
            return int(line.split()[1])
    return 0


async def test_write_rate_at_the_live_rate(tmp_path: Path) -> None:
    """The disk writes of the store in the steady state: a store already
    full to its long window, so that each minute the retention deletes the
    oldest minute rows while the writer adds new ones.

    To keep the fill cheap, the long window is one day (``_fill`` of one
    day at the live pair count, about 8.8 million minute rows). The rows of
    one minute and their delete do not depend on the window length; the
    B-tree is one level smaller than for 10 days. The raw window is short,
    so that the raw deletes also reach their steady state."""
    seconds = int(_env("HAGENT_RADIO_RATE_SECONDS", 360))
    rate = int(_env("HAGENT_RADIO_RATE_RATE", 500))
    days = _env("HAGENT_RADIO_RATE_DAYS", 1)
    warmup = 60
    fleet = Fleet(random.Random(254))  # noqa: S311 - test data
    path = tmp_path / "radio" / "radio.sqlite"
    fill = _fill(path, days, 0, random.Random(2542), hearers=fleet.hearers)  # noqa: S311
    config = RadioConfig(raw_window_minutes=2, long_window_days=days)
    store = RadioStore(config, path)
    await store.open()
    started = time.monotonic()
    marks: dict[str, int] = {}
    try:
        for tick in range(seconds):
            due = started + tick
            await asyncio.sleep(max(0.0, due - time.monotonic()))
            if tick == warmup:
                marks["from"] = _write_bytes()
                marks["deleted_minutes"] = store.stats()["store"]["deleted_minutes"]
                marks["aggregate_writes"] = store.stats()["store"]["aggregate_writes"]
            if tick % 60 == 0:
                fleet.rotation += 1
            for message in fleet.messages(rate, time.time()):
                store.add(parse_batch(message))
        marks["to"] = _write_bytes()
        stats = store.stats()
    finally:
        await store.stop()
    snap = stats["store"]
    span = seconds - warmup
    result = {
        "seconds": seconds,
        "measured_seconds": span,
        "rate": rate,
        "fill": {k: v for k, v in fill.items() if k != "now"},
        "write_kib_per_second": round((marks["to"] - marks["from"]) / 1024 / span, 1),
        "gb_per_day": round((marks["to"] - marks["from"]) / span * 86400 / 1e9, 1),
        "deleted_minutes_measured": snap["deleted_minutes"] - marks["deleted_minutes"],
        "aggregate_writes_measured": snap["aggregate_writes"]
        - marks["aggregate_writes"],
        "last_aggregate_rows": snap["last_aggregate_rows"],
        "dropped": stats["dropped"],
        "written": snap["written"],
        "max_write_ms": snap["max_write_ms"],
    }
    _report("write_rate", result)
    assert stats["dropped"] == 0
    # The retention deleted old minute rows during the measurement.
    assert result["deleted_minutes_measured"] > 0


def _table_bytes(path: Path) -> dict[str, Any]:
    """The bytes of each table and index (``dbstat``) and the bytes per row
    of each table with its indexes."""
    conn = connect(path, cache_kib=4096, read_only=True)
    sizes = dict(conn.execute("SELECT name, sum(pgsize) FROM dbstat GROUP BY name"))
    owners = dict(
        conn.execute(
            "SELECT name, tbl_name FROM sqlite_schema WHERE type IN ('table', 'index')"
        )
    )
    out: dict[str, Any] = {}
    for table in ("raw", "minutes", "devices", "pairs", "payloads", "marks"):
        rows = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608
        size = sum(v for k, v in sizes.items() if owners.get(k, k) == table)
        out[table] = {
            "rows": rows,
            "mb": round(size / MIB, 2),
            "bytes_per_row": round(size / rows, 1) if rows else None,
        }
    conn.close()
    return out


def _drop_file_cache(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def _timed(fn: Any, **kwargs: Any) -> tuple[float, Any]:
    started = time.perf_counter()
    value = fn(**kwargs)
    return round((time.perf_counter() - started) * 1000, 1), value


def test_query_times_on_ten_days(tmp_path: Path) -> None:
    days = _env("HAGENT_RADIO_LOAD_DAYS", 10)
    pairs = int(_env("HAGENT_RADIO_LOAD_PAIRS", 6000))
    path = tmp_path / "radio.sqlite"
    fill = _fill(path, days, pairs, random.Random(2542))  # noqa: S311 - test data
    now = fill.pop("now")
    times: dict[str, Any] = {}
    # A cold read, then a warm one. Before the cold read, the test drops
    # the pages of the file from the OS file cache (posix_fadvise).
    for label in ("cold", "warm"):
        if label == "cold":
            _drop_file_cache(path)
        conn = connect(path, cache_kib=8 * 1024, read_only=True)
        # ``history`` returns at most MAX_ROWS rows; the full minute rows of
        # one device over 10 days are about three times as many. Time the
        # query of ``history`` without that bound.
        device_id = conn.execute(
            "SELECT id FROM devices WHERE address = '02:00:00:00:01:2C'"
        ).fetchone()[0]
        ms, rows = _timed(
            queries._minute_history,
            conn=conn,
            device_id=device_id,
            scanner_id=None,
            since=now - days * 86400,
            until=now,
            bucket=1,
            limit=10**7,
        )
        times[f"device_{days:g}_days_{label}_ms"] = ms
        times["device_rows"] = len(rows)
        ms, value = _timed(
            queries.history,
            conn=conn,
            device="02:00:00:00:01:2C",
            since=now - days * 86400,
            until=now,
            limit=queries.MAX_ROWS,
        )
        times[f"device_{days:g}_days_max_rows_{label}_ms"] = ms
        ms, value = _timed(
            queries.history,
            conn=conn,
            device="02:00:00:00:01:2C",
            since=now - days * 86400,
            until=now,
            bucket_minutes=60,
        )
        times[f"device_{days:g}_days_hourly_{label}_ms"] = ms
        ms, value = _timed(
            queries.history,
            conn=conn,
            scanner=_scanner(7)["source"],
            since=now - 3600,
            until=now,
            limit=queries.MAX_ROWS,
        )
        times[f"scanner_hour_{label}_ms"] = ms
        times["scanner_hour_rows"] = len(value["rows"])
        ms, _ = _timed(queries.devices, conn=conn, since=now - 3600, area="area-3")
        times[f"devices_in_area_{label}_ms"] = ms
        ms, _ = _timed(queries.device, conn=conn, address="02:00:00:00:01:2C")
        times[f"device_full_{label}_ms"] = ms
        conn.close()
    _report("queries", {**fill, **times})
    assert times[f"device_{days:g}_days_warm_ms"] < 1000
    assert times["scanner_hour_warm_ms"] < 1000
