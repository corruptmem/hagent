"""The read queries of the radio store (TASK-254.2).

Each function takes a read connection to the store file and returns plain
JSON values. ``RadioStore`` runs them on its reader threads. The writer
never waits for a reader: the file uses WAL mode.

Times are Unix seconds. A device is one address: a phone that changes its
random address shows as several devices with the same resolved identity.

Memory: the store memory cap (``memory_cap_mb``) does not count the results
of the reads. ``MAX_ROWS`` bounds the rows of one ``history`` call, and
``MAX_RAW_SECONDS`` bounds the time range of a raw read.
"""

from __future__ import annotations

import json
import sqlite3
import time
from itertools import pairwise
from typing import Any, Literal

PAYLOAD_FIELDS = (
    "tx_power",
    "name",
    "manufacturer_data",
    "service_data",
    "service_uuids",
    "raw",
    "connectable",
)

Resolution = Literal["raw", "minute"]
# The raw records of this last time overlay the pairs in ``device``.
RECENT_SECONDS = 180.0
# A raw record reaches the store after its advert time; the clocks of HA and
# the app can also differ. Raw reads by time widen their seq range by this,
# and the device retention keeps this margin before the oldest raw record.
# Each second of margin adds about 500 records to the scan of a raw read.
RAW_LATE_SECONDS = 120.0
# The default and the most rows of one ``history`` call. One device over
# 10 days at minute resolution has about 144 000 rows: ask for buckets.
DEFAULT_ROWS = 10_000
MAX_ROWS = 50_000
# The longest time range of a raw history: the raw table has no index by
# device or scanner, so a raw read scans each record of its range.
MAX_RAW_SECONDS = 3600.0


def _identity(identity_id: Any, identity_name: Any) -> dict[str, Any] | None:
    if identity_id is None:
        return None
    return {"id": identity_id, "name": identity_name}


def _manufacturers(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part.isdigit()]


def _payload(data: str | None) -> dict[str, Any]:
    """The payload fields and the record identity of a stored payload."""
    value = json.loads(data) if data is not None else None
    if not isinstance(value, dict):
        value = {}
    out = {key: value.get(key) for key in PAYLOAD_FIELDS}
    out["identity"] = value.get("identity")
    return out


def scanners(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All scanners, with their HA device and area."""
    rows = conn.execute(
        "SELECT source, kind, name, device_id, area_id, connectable, first_seen,"
        " last_seen FROM scanners ORDER BY source"
    ).fetchall()
    return [
        {
            "source": source,
            "kind": kind,
            "name": name,
            "device_id": device_id,
            "area_id": area_id,
            "connectable": bool(connectable),
            "first_seen": first_seen,
            "last_seen": last_seen,
        }
        for (
            source,
            kind,
            name,
            device_id,
            area_id,
            connectable,
            first_seen,
            last_seen,
        ) in rows
    ]


def devices(  # noqa: PLR0913 - each filter is a keyword
    conn: sqlite3.Connection,
    *,
    since: float | None = None,
    identity: str | None = None,
    resolved: bool | None = None,
    manufacturer: int | None = None,
    scanner: str | None = None,
    area: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """The devices that match each given filter, the last heard first.

    - ``since``: heard at or after this time.
    - ``identity``: with this resolved identity ID.
    - ``resolved``: ``True`` only devices with a resolved identity,
      ``False`` only devices without one.
    - ``manufacturer``: with this manufacturer ID in the last advert that
      had manufacturer data (Apple is 76).
    - ``scanner``: heard by this scanner (its source) at or after
      ``since`` (default: the last hour).
    - ``area``: heard by a scanner in this HA area at or after ``since``
      (default: the last hour).

    The device times and the scanner filters read the minute rows and the
    device table. The writer writes them once a minute, so they trail the
    raw records by up to ``AGGREGATE_SECONDS`` (60 s).

    ``strongest`` is the scanner with the highest last RSSI among the
    scanners that heard the device in the last minute before its last
    record.
    """
    where: list[str] = []
    args: list[Any] = []
    if since is not None:
        where.append("d.last_seen >= ?")
        args.append(since)
    if identity is not None:
        where.append("d.identity_id = ?")
        args.append(identity)
    if resolved is True:
        where.append("d.identity_id IS NOT NULL")
    elif resolved is False:
        where.append("d.identity_id IS NULL")
    if manufacturer is not None:
        where.append("instr(d.manufacturers, ?) > 0")
        args.append(f",{int(manufacturer)},")
    first_minute = int((since if since is not None else time.time() - 3600) // 60)
    if scanner is not None:
        where.append(
            "d.id IN (SELECT m.device FROM minutes m WHERE m.scanner ="
            " (SELECT id FROM scanners WHERE source = ?) AND m.minute >= ?)"
        )
        args += [scanner.upper(), first_minute]
    if area is not None:
        where.append(
            "d.id IN (SELECT m.device FROM minutes m WHERE m.scanner IN"
            " (SELECT id FROM scanners WHERE area_id = ?) AND m.minute >= ?)"
        )
        args += [area, first_minute]
    sql = (
        "SELECT d.address, d.kind, d.first_seen, d.last_seen, d.identity_id,"
        " d.identity_name, d.name, d.manufacturers,"
        " (SELECT s.source FROM pairs p JOIN scanners s ON s.id = p.scanner"
        "  WHERE p.device = d.id AND p.last_seen >= d.last_seen - 60"
        "  ORDER BY p.rssi DESC LIMIT 1),"
        " (SELECT count(*) FROM pairs p WHERE p.device = d.id)"
        " FROM devices d"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.last_seen DESC LIMIT ?"
    args.append(max(0, int(limit)))
    return [
        {
            "address": address,
            "kind": kind,
            "first_seen": first_seen,
            "last_seen": last_seen,
            "identity": _identity(identity_id, identity_name),
            "name": name,
            "manufacturer_ids": _manufacturers(manufacturers),
            "strongest": strongest,
            "scanners": count,
        }
        for (
            address,
            kind,
            first_seen,
            last_seen,
            identity_id,
            identity_name,
            name,
            manufacturers,
            strongest,
            count,
        ) in conn.execute(sql, args)
    ]


def device(conn: sqlite3.Connection, address: str) -> dict[str, Any] | None:
    """One device in full: its times, its identity, the scanners that
    heard it with the last RSSI of each, and its last payload. The store
    keeps each address in upper case; the read compares in upper case."""
    row = conn.execute(
        "SELECT id, address, kind, first_seen, last_seen, identity_id, identity_name,"
        " name, manufacturers FROM devices WHERE address = ?",
        (address.upper(),),
    ).fetchone()
    if row is None:
        return None
    (
        device_id,
        address,
        kind,
        first_seen,
        last_seen,
        identity_id,
        identity_name,
        name,
        manufacturers,
    ) = row
    heard = {
        source: [source, scanner_name, area_id, seen, rssi]
        for source, scanner_name, area_id, seen, rssi in conn.execute(
            "SELECT s.source, s.name, s.area_id, p.last_seen, p.rssi FROM pairs p"
            " JOIN scanners s ON s.id = p.scanner WHERE p.device = ?",
            (device_id,),
        )
    }
    # The pairs and the device time trail by up to one aggregate write: the
    # raw records of the last minutes give the newest values.
    lo, hi = seq_range(conn, time.time() - RECENT_SECONDS, None, margin=0.0)
    payload = None
    recent = conn.execute(
        "SELECT r.t, s.source, s.name, s.area_id, r.rssi, r.payload FROM raw r"
        " JOIN scanners s ON s.id = r.scanner"
        " WHERE r.seq >= ? AND r.seq < ? AND r.device = ? ORDER BY r.seq",
        (lo, hi, device_id),
    ).fetchall()
    for t, source, scanner_name, area_id, rssi, payload_id in recent:
        old = heard.get(source)
        if old is None or t >= old[3]:
            heard[source] = [source, scanner_name, area_id, t, rssi]
        last_seen = max(last_seen, t)
        payload = payload_id
    if payload is not None:
        payload_row = conn.execute(
            "SELECT data FROM payloads WHERE id = ?", (payload,)
        ).fetchone()
    else:
        payload_row = conn.execute(
            "SELECT p.data FROM minutes m JOIN payloads p ON p.id = m.payload"
            " WHERE m.device = ? ORDER BY m.minute DESC LIMIT 1",
            (device_id,),
        ).fetchone()
    return {
        "address": address,
        "kind": kind,
        "first_seen": first_seen,
        "last_seen": last_seen,
        "identity": _identity(identity_id, identity_name),
        "name": name,
        "manufacturer_ids": _manufacturers(manufacturers),
        "scanners": [
            {
                "source": source,
                "name": scanner_name,
                "area_id": area_id,
                "last_seen": seen,
                "rssi": rssi,
            }
            for source, scanner_name, area_id, seen, rssi in sorted(
                heard.values(), key=lambda item: -item[3]
            )
        ],
        "payload": None if payload_row is None else _payload(payload_row[0]),
    }


def seq_range(
    conn: sqlite3.Connection,
    since: float | None,
    until: float | None,
    *,
    margin: float = RAW_LATE_SECONDS,
) -> tuple[int, int]:
    """The seq range of the raw records that the store wrote from
    ``margin`` before ``since`` to ``margin`` after ``until`` (``None``: no
    bound). A record arrives after its advert time, and the clocks of HA
    and the app can differ: the margin covers both. The marks are coarse,
    so the range can be a few seconds wider."""
    lo = 0
    if since is not None:
        row = conn.execute(
            "SELECT seq FROM marks WHERE at <= ? ORDER BY at DESC LIMIT 1",
            (since - margin,),
        ).fetchone()
        lo = 0 if row is None else int(row[0])
    hi = 2**62
    if until is not None:
        row = conn.execute(
            "SELECT seq FROM marks WHERE at > ? ORDER BY at LIMIT 1",
            (until + margin,),
        ).fetchone()
        hi = 2**62 if row is None else int(row[0])
    return lo, hi


def _id(conn: sqlite3.Connection, table: str, column: str, value: str) -> int | None:
    row = conn.execute(
        f"SELECT id FROM {table} WHERE {column} = ?",  # noqa: S608 - fixed names
        (value,),
    ).fetchone()
    return None if row is None else int(row[0])


def history(  # noqa: PLR0913 - each filter is a keyword
    conn: sqlite3.Connection,
    *,
    since: float,
    until: float,
    device: str | None = None,
    scanner: str | None = None,
    resolution: Resolution = "minute",
    bucket_minutes: int = 1,
    limit: int = DEFAULT_ROWS,
) -> dict[str, Any]:
    """The RSSI history of one device, one scanner, or one pair, from
    ``since`` up to and without ``until``, in time order.

    - ``resolution="raw"``: each raw record (``time``, ``scanner``,
      ``address``, ``rssi``). Only the raw window has them. The range can
      be at most ``MAX_RAW_SECONDS`` (1 hour); a longer range raises
      ``ValueError``.
    - ``resolution="minute"``: the minute rows (``time`` is the start of the
      bucket; ``rssi_mean``, ``rssi_min``, ``rssi_max``, ``count``).
      ``bucket_minutes`` joins that many minutes into one row for each
      scanner and device. The writer writes the minute rows once a minute,
      so the last minute or two can be missing or partial: the raw records
      have them.

    ``limit`` is at most ``MAX_ROWS``. ``truncated`` is true when the limit
    cut the rows. ``gaps`` lists the times inside the range without data
    (``gaps``). The result is not part of the store memory cap.
    """
    if device is None and scanner is None:
        msg = "give a device, a scanner or both"
        raise ValueError(msg)
    if resolution == "raw" and until - since > MAX_RAW_SECONDS:
        msg = (
            f"a raw history covers at most {MAX_RAW_SECONDS / 60:g} minutes;"
            " use resolution='minute' for a longer range"
        )
        raise ValueError(msg)
    device_id = (
        None if device is None else _id(conn, "devices", "address", device.upper())
    )
    scanner_id = (
        None if scanner is None else _id(conn, "scanners", "source", scanner.upper())
    )
    gap_list = gaps(conn, since=since, until=until)
    if (device is not None and device_id is None) or (
        scanner is not None and scanner_id is None
    ):
        return {"rows": [], "truncated": False, "gaps": gap_list}
    limit = min(max(0, int(limit)), MAX_ROWS)
    if resolution == "raw":
        rows = _raw_history(conn, device_id, scanner_id, since, until, limit + 1)
    else:
        rows = _minute_history(
            conn,
            device_id,
            scanner_id,
            since,
            until,
            max(1, int(bucket_minutes)),
            limit + 1,
        )
    truncated = len(rows) > limit
    return {"rows": rows[:limit], "truncated": truncated, "gaps": gap_list}


def pair_count(
    conn: sqlite3.Connection,
    *,
    scanner: str,
    since: float,
    until: float,
    cap: int,
) -> int:
    """The devices that ``scanner`` heard from ``since`` up to ``until``
    (each minute row that overlaps the range), at most ``cap``. The count
    stops at ``cap``, so a busy scanner costs at most ``cap`` distinct
    devices of the ``minutes_scanner`` index. It is the number of scanner
    and device pairs of a scanner history read."""
    scanner_id = _id(conn, "scanners", "source", scanner.upper())
    if scanner_id is None:
        return 0
    first = int(since // 60)
    last = int(-(-until // 60))
    row = conn.execute(
        "SELECT count(*) FROM (SELECT DISTINCT m.device FROM minutes m"
        " WHERE m.scanner = ? AND m.minute >= ? AND m.minute < ? LIMIT ?)",
        (scanner_id, first, last, max(0, int(cap))),
    ).fetchone()
    return int(row[0])


def _raw_history(  # noqa: PLR0913, PLR0917 - internal
    conn: sqlite3.Connection,
    device_id: int | None,
    scanner_id: int | None,
    since: float,
    until: float,
    limit: int,
) -> list[dict[str, Any]]:
    """The raw table has no index by device or scanner: read the seq range
    of the time range and filter it."""
    lo, hi = seq_range(conn, since, until)
    where = "r.seq >= ? AND r.seq < ?"
    args: list[Any] = [lo, hi]
    if device_id is not None:
        where += " AND r.device = ?"
        args.append(device_id)
    if scanner_id is not None:
        where += " AND r.scanner = ?"
        args.append(scanner_id)
    sql = (
        "SELECT r.t, s.source, d.address, r.rssi FROM raw r"  # noqa: S608 - fixed parts
        " JOIN scanners s ON s.id = r.scanner JOIN devices d ON d.id = r.device"
        f" WHERE {where} AND r.t >= ? AND r.t < ? ORDER BY r.t LIMIT ?"
    )
    return [
        {"time": t, "scanner": source, "address": address, "rssi": rssi}
        for t, source, address, rssi in conn.execute(sql, [*args, since, until, limit])
    ]


def _minute_history(  # noqa: PLR0913, PLR0917 - internal
    conn: sqlite3.Connection,
    device_id: int | None,
    scanner_id: int | None,
    since: float,
    until: float,
    bucket: int,
    limit: int,
) -> list[dict[str, Any]]:
    # Each minute that overlaps the range.
    first = int(since // 60)
    last = int(-(-until // 60))
    if device_id is not None:
        where = "m.device = ? AND m.minute >= ? AND m.minute < ?"
        args: list[Any] = [device_id, first, last]
        if scanner_id is not None:
            where += " AND m.scanner = ?"
            args.append(scanner_id)
    else:
        where = "m.scanner = ? AND m.minute >= ? AND m.minute < ?"
        args = [scanner_id, first, last]
    if bucket == 1:
        sql = (
            "SELECT m.minute, m.scanner, m.device, m.rssi_sum, m.n, m.rssi_min,"  # noqa: S608
            f" m.rssi_max FROM minutes m WHERE {where} ORDER BY m.minute LIMIT ?"
        )
    else:
        sql = (
            "SELECT (m.minute / ?) * ?, m.scanner, m.device, sum(m.rssi_sum),"  # noqa: S608
            " sum(m.n), min(m.rssi_min), max(m.rssi_max) FROM minutes m"
            f" WHERE {where} GROUP BY 1, m.scanner, m.device ORDER BY 1 LIMIT ?"
        )
        args = [bucket, bucket, *args]
    rows = conn.execute(sql, [*args, limit]).fetchall()
    sources = dict(conn.execute("SELECT id, source FROM scanners").fetchall())
    addresses = _addresses(conn, {row[2] for row in rows})
    return [
        {
            "time": minute * 60,
            "scanner": sources.get(scanner),
            "address": addresses.get(dev),
            "rssi_mean": rssi_sum / n,
            "rssi_min": rssi_min,
            "rssi_max": rssi_max,
            "count": n,
        }
        for minute, scanner, dev, rssi_sum, n, rssi_min, rssi_max in rows
    ]


def _addresses(conn: sqlite3.Connection, ids: set[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    chunk = list(ids)
    for start in range(0, len(chunk), 500):
        part = chunk[start : start + 500]
        marks = ",".join("?" * len(part))
        out.update(
            conn.execute(
                f"SELECT id, address FROM devices WHERE id IN ({marks})",  # noqa: S608
                part,
            ).fetchall()
        )
    return out


def records_after(
    conn: sqlite3.Connection,
    *,
    after_seq: int | None = None,
    since: float | None = None,
    limit: int = 1000,
) -> dict[str, Any]:
    """The raw records after the seq ``after_seq`` in seq order (the order
    of the writes), or from the last mark at or before ``since``.

    The writer writes a mark at most every few seconds (``MARK_SECONDS`` of
    the store), so a read by ``since`` can start with records that the
    store wrote up to that much before ``since``. A consumer drops them by
    their seq.

    Each record has the fields of the link record (``docs/link.md``) plus
    ``seq`` and ``scanner``. ``last_seq`` is the seq to give as
    ``after_seq`` in the next call. ``missed`` is true when retention
    already deleted records after ``after_seq``.
    """
    oldest_row = conn.execute("SELECT min(seq) FROM raw").fetchone()
    oldest = None if oldest_row is None else oldest_row[0]
    if after_seq is None:
        if since is None:
            msg = "give after_seq or since"
            raise ValueError(msg)
        mark = conn.execute(
            "SELECT seq FROM marks WHERE at <= ? ORDER BY at DESC LIMIT 1", (since,)
        ).fetchone()
        top = conn.execute("SELECT max(seq) FROM raw").fetchone()[0]
        if mark is None:
            # Before the first mark: from the oldest record.
            after_seq = 0 if oldest is None else int(oldest) - 1
        elif top is not None and int(mark[0]) > int(top):
            # The last mark has no record yet: from the next write.
            after_seq = int(top)
        else:
            after_seq = int(mark[0]) - 1
    missed = oldest is not None and after_seq + 1 < oldest
    rows = conn.execute(
        "SELECT r.seq, r.t, s.source, d.address, r.rssi, p.data"
        " FROM raw r JOIN scanners s ON s.id = r.scanner"
        " JOIN devices d ON d.id = r.device LEFT JOIN payloads p ON p.id = r.payload"
        " WHERE r.seq > ? ORDER BY r.seq LIMIT ?",
        (after_seq, max(0, int(limit))),
    ).fetchall()
    records = [
        {
            "seq": seq,
            "scanner": source,
            "address": address,
            "rssi": rssi,
            "time": t,
            **_payload(data),
        }
        for seq, t, source, address, rssi, data in rows
    ]
    return {
        "records": records,
        "last_seq": records[-1]["seq"] if records else after_seq,
        "oldest_seq": oldest,
        "missed": missed,
    }


def gaps(
    conn: sqlite3.Connection, *, since: float | None = None, until: float | None = None
) -> list[dict[str, Any]]:
    """The times without data that touch the range, the oldest first.

    Between two runs of the store: ``from`` is the last write of the
    earlier run (its start when it wrote nothing), ``to`` is the start of
    the next run. ``reason`` is ``stopped`` after a clean stop, else
    ``unknown`` (a crash or a kill).

    Inside a run (the gap rows): ``reason`` is ``link_down`` (the link to
    HA was down), ``dropped`` (the write buffer was full) or
    ``write_failed``. ``to`` is ``None`` while the gap is open.
    """
    rows = conn.execute(
        "SELECT started_at, last_write_at, stopped_at FROM sessions ORDER BY id"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for (started, last_write, stopped), (next_start, _w, _s) in pairwise(rows):
        begin = last_write if last_write is not None else started
        if since is not None and next_start < since:
            continue
        if until is not None and begin >= until:
            continue
        out.append(
            {
                "from": begin,
                "to": next_start,
                "reason": "stopped" if stopped is not None else "unknown",
            }
        )
    where: list[str] = []
    args: list[float] = []
    if since is not None:
        where.append("(ended_at IS NULL OR ended_at >= ?)")
        args.append(since)
    if until is not None:
        where.append("started_at < ?")
        args.append(until)
    sql = "SELECT started_at, ended_at, reason FROM gaps"
    if where:
        sql += " WHERE " + " AND ".join(where)
    out.extend(
        {"from": begin, "to": end, "reason": reason}
        for begin, end, reason in conn.execute(sql, args)
    )
    out.sort(key=lambda gap: gap["from"])
    return out
