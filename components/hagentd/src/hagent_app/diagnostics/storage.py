"""On-demand storage report. Use a read snapshot off the app's SQLite worker."""

from __future__ import annotations

import random
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hagent_app.storage.retention import last_runs

# Leave time for worker handoff and the HTTP response within two seconds.
SCAN_SECONDS = 1.7
# A few large trees must not prevent measurement of all the smaller ones.
TABLE_SECONDS = 0.2
# Bound random reads and response size across dozens of shared tables.
SAMPLE_WINDOWS = 3
WINDOW_ROWS = 16
TOP_AGENTS = 5
# The numbers of these rows have large gaps (storage/numbers.py), so a sample of row IDs
# finds nothing. Read all rows. SQLite knows the length of a value without reading it.
_GAPS = {"machine_inbox"}
_COUNTERS = {"code_chat_posts": "chat", "room_messages": "room"}


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _sample(
    conn: sqlite3.Connection, table: str, columns: list[str]
) -> dict[str, int] | None:
    """Probe a repeatable sample of row IDs. A gap contributes zero bytes."""
    name = _quote(table)
    # Separate min and max let SQLite seek to the two ends of the tree.
    first = conn.execute(f"SELECT min(rowid) FROM {name}").fetchone()[0]  # noqa: S608 - quoted schema name
    if first is None:
        return {}
    last = conn.execute(f"SELECT max(rowid) FROM {name}").fetchone()[0]  # noqa: S608 - quoted schema name
    span = last - first + 1
    # A few short runs of adjacent IDs avoid a random disk seek per row.
    # Sample each third of the range, with a fixed seed for stable refreshes.
    ids: list[int] = []
    rng = random.Random(0)  # noqa: S311 - sampling only
    for i in range(SAMPLE_WINDOWS):
        lo = first + i * span // SAMPLE_WINDOWS
        hi = first + (i + 1) * span // SAMPLE_WINDOWS
        length = min(hi - lo, WINDOW_ROWS)
        start = rng.randint(lo, hi - length)
        ids.extend(range(start, start + length))
    marks = ",".join("?" * len(ids))
    size = " + ".join(
        f"coalesce(octet_length({_quote(column)}), 0)" for column in columns
    )
    counts: Counter[str] = Counter()
    for agent, count in conn.execute(
        f"SELECT agent_id, {size} FROM {name} WHERE rowid IN ({marks})",  # noqa: S608 - quoted schema names and placeholders
        ids,
    ):
        if agent is not None:
            counts[agent] += count
    if not counts and span > len(ids):
        # A sparse table can have no matches. Do not claim that it is empty.
        return None
    return {agent: round(n * span / len(ids)) for agent, n in counts.items()}


def _all(conn: sqlite3.Connection, table: str, columns: list[str]) -> dict[str, int]:
    size = " + ".join(
        f"coalesce(octet_length({_quote(column)}), 0)" for column in columns
    )
    return dict(
        conn.execute(
            f"SELECT agent_id, sum({size}) FROM {_quote(table)}"  # noqa: S608 - quoted schema names
            " WHERE agent_id IS NOT NULL GROUP BY agent_id"
        ).fetchall()
    )


def _agents(
    conn: sqlite3.Connection, table: str, columns: list[str]
) -> list[dict[str, Any]] | None:
    if kind := _COUNTERS.get(table):
        if conn.execute(
            "SELECT 1 FROM message_backfill WHERE kind=?", (kind,)
        ).fetchone():
            return None
        top = conn.execute(
            "SELECT agent_id, bytes FROM message_usage WHERE kind=?"
            " ORDER BY bytes DESC, agent_id LIMIT ?",
            (kind, TOP_AGENTS),
        ).fetchall()
    else:
        counts = (_all if table in _GAPS else _sample)(conn, table, columns)
        if counts is None:
            return None
        top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:TOP_AGENTS]
    result = []
    for agent, count in top:
        name = conn.execute("SELECT name FROM agents WHERE id = ?", (agent,)).fetchone()
        result.append(
            {"agent_id": agent, "name": name[0] if name else None, "bytes": count}
        )
    return result


def _pages(conn: sqlite3.Connection, names: list[str]) -> int:
    # Keep one dbstat row per page. With aggregate=TRUE SQLite can spend
    # seconds inside one step without calling the progress handler.
    return sum(
        conn.execute(
            "SELECT coalesce(sum(pgsize), 0) FROM dbstat WHERE name = ?", (name,)
        ).fetchone()[0]
        for name in names
    )


def _measure(
    conn: sqlite3.Connection,
    tables: list[dict[str, Any]],
    deadline: float,
    stop: threading.Event,
) -> None:
    objects = {"sqlite_schema": ["sqlite_schema"]}
    for table, name in conn.execute(
        "SELECT tbl_name, name FROM sqlite_schema WHERE type IN ('table', 'index')"
    ):
        objects.setdefault(table, []).append(name)
    columns = {}
    for table in objects:
        if stop.is_set():
            return
        fields = [
            r[0]
            for r in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))
        ]
        if table in _COUNTERS or "agent_id" in fields:
            columns[table] = fields
        tables.append(
            {
                "name": table,
                "used_bytes": None,
                "by_agent": table in columns,
                "agent_source": "counter"
                if table in _COUNTERS
                else "sample"
                if table in columns
                else None,
                "agents": None,
            }
        )

    # Read counters and samples before counting pages. An interrupted tree
    # still has useful agent figures, even when its page count is unknown.
    cutoff = deadline
    conn.set_progress_handler(
        lambda: int(stop.is_set() or time.monotonic() >= cutoff), 64
    )
    # The read of all rows goes last, so it costs no other table its figures.
    order = sorted(
        tables, key=lambda r: (r["name"] in _GAPS, r["name"] not in _COUNTERS)
    )
    for row in order:
        table = row["name"]
        if table not in columns:
            continue
        if stop.is_set() or time.monotonic() >= deadline:
            return
        row["agents"] = _agents(conn, table, columns[table])
    for row in tables:
        now = time.monotonic()
        if stop.is_set() or now >= deadline:
            return
        cutoff = min(deadline, now + TABLE_SECONDS)
        try:
            row["used_bytes"] = _pages(conn, objects[row["name"]])
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                raise


def scan(
    path: Path, deadline: float, stop: threading.Event | None = None
) -> dict[str, Any]:
    """Return the measurements that completed before the deadline or stop."""
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.05, autocommit=True)) as conn:
        conn.execute("BEGIN")
        now = datetime.now(UTC).isoformat()
        runs = last_runs(conn)
        tables: list[dict[str, Any]] = []
        try:
            _measure(conn, tables, deadline, stop or threading.Event())
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                raise
        tables.sort(key=lambda row: -(row["used_bytes"] or 0))
        partial = not tables or any(
            row["used_bytes"] is None or (row["by_agent"] and row["agents"] is None)
            for row in tables
        )
        return {"now": now, "retention": runs, "tables": tables, "partial": partial}
