"""Migration 20261230181026: the order number of an invocation (TASK-292.24).

It only adds a column: the rows, the other columns and the indexes stay. A row that
did not end gets a number in the order of its insert, whatever its time says."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from hagent_app.router import store as router_store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

VERSION = 20261230181026
DEFINITION = {
    "kind": "machine",
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _indexes(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index'"
        " AND tbl_name = 'invocations' ORDER BY name"
    )
    return [tuple(r) for r in rows]


def test_the_migration_adds_the_order_and_keeps_the_rows(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    agent = old_agent(conn, DEFINITION)
    # The clock went back between the two rows that wait.
    for ident, status, minute in (
        ("done", "ok", 1),
        ("first", "queued", 9),
        ("second", "queued", 5),
        ("runs", "running", 7),
    ):
        conn.execute(
            "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
            " dry_run, request, created_at, status) VALUES (?, ?, 'q', 'invoke',"
            " 'invoke', 0, ?, ?, ?)",
            (
                ident,
                agent.id,
                f'{{"agent_id": "{agent.id}", "source": "invoke"}}',
                f"2026-12-30T00:0{minute}:00+00:00",
                status,
            ),
        )
    rows = [tuple(r) for r in conn.execute("SELECT * FROM invocations")]
    indexes = _indexes(conn)

    assert VERSION in migrate(conn, default_source())

    found = conn.execute("SELECT * FROM invocations").fetchall()
    assert [tuple(r)[: len(rows[0])] for r in found] == rows
    # A later migration adds an index.
    assert set(indexes) <= set(_indexes(conn))
    arrivals = {r["id"]: r["arrival"] for r in found}
    assert arrivals["done"] == 0
    # The next migration: the app does not know if a caller of these calls waited.
    waits = {r["id"]: (r["caller_waits"], r["deadline"]) for r in found}
    assert waits["done"] == (0, None)
    assert {waits[i] for i in ("first", "second", "runs")} == {(1, None)}
    assert 0 < arrivals["first"] < arrivals["second"] < arrivals["runs"]
    # The running ones first, and then the queued ones in their order.
    assert [r.id for r in router_store.pending(conn)] == ["runs", "first", "second"]
    conn.close()
