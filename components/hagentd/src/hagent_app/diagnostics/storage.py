"""On-demand storage report. Use a read snapshot off the app's SQLite worker."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hagent_app.storage.retention import last_runs

# Allow a scan of a large database but limit how long its snapshot pins the WAL.
SCAN_SECONDS = 10.0
# Keep the response small even with many agents and dozens of shared tables.
TOP_AGENTS = 5


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _agents(
    conn: sqlite3.Connection, table: str, columns: list[str]
) -> list[dict[str, Any]]:
    # Agents share pages. Count their values, without reading large text or
    # blobs into Python. SQLite measures numeric values as text.
    size = " + ".join(
        f"coalesce(octet_length({_quote(column)}), 0)" for column in columns
    )
    # Keep the sorted subquery separate (LIMIT -1 prevents flattening).
    # Without an agent index SQLite then sorts just IDs and sizes, even
    # when the table contains large blobs.
    rows = conn.execute(
        "SELECT agent_id, sum(n) AS value_bytes FROM ("  # noqa: S608 - quoted schema identifiers
        f"SELECT agent_id, {size} AS n FROM {_quote(table)}"
        " WHERE agent_id IS NOT NULL ORDER BY agent_id LIMIT -1)"
        " GROUP BY agent_id ORDER BY value_bytes DESC, agent_id LIMIT ?",
        (TOP_AGENTS,),
    )
    result = []
    for agent, count in rows:
        name = conn.execute("SELECT name FROM agents WHERE id = ?", (agent,)).fetchone()
        result.append(
            {"agent_id": agent, "name": name[0] if name else None, "bytes": count}
        )
    return result


def _measure(
    conn: sqlite3.Connection, tables: list[dict[str, Any]], deadline: float
) -> None:
    # dbstat emits one row per page. The progress handler can interrupt the
    # sum even when one table accounts for most of the database.
    objects = {"sqlite_schema": ["sqlite_schema"]}
    for table, name in conn.execute(
        "SELECT tbl_name, name FROM sqlite_schema WHERE type IN ('table', 'index')"
    ):
        objects.setdefault(table, []).append(name)
    columns = {}
    for table in objects:
        fields = [
            r[0]
            for r in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))
        ]
        if "agent_id" in fields:
            columns[table] = fields
        tables.append(
            {
                "name": table,
                "used_bytes": None,
                "by_agent": table in columns,
                "agents": None,
            }
        )

    conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    for row in tables:
        if time.monotonic() >= deadline:
            raise TimeoutError
        row["used_bytes"] = sum(
            conn.execute(
                "SELECT coalesce(sum(pgsize), 0) FROM dbstat WHERE name = ?", (name,)
            ).fetchone()[0]
            for name in objects[row["name"]]
        )
    # Give the operator the largest consumers first if the deadline intervenes.
    tables.sort(key=lambda row: -row["used_bytes"])
    for row in tables:
        table = row["name"]
        if table in columns:
            if time.monotonic() >= deadline:
                raise TimeoutError
            row["agents"] = _agents(conn, table, columns[table])


def scan(path: Path, deadline: float) -> dict[str, Any]:
    """Return completed measurements on timeout. Never open a missing file for write."""
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25, autocommit=True)) as conn:
        conn.execute("BEGIN")
        now = datetime.now(UTC).isoformat()
        runs = last_runs(conn)
        tables: list[dict[str, Any]] = []
        partial = False
        try:
            _measure(conn, tables, deadline)
        except TimeoutError:
            partial = True
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                raise
            partial = True
        return {"now": now, "retention": runs, "tables": tables, "partial": partial}
