"""Migration 1500: the run status ``skipped_agent_off`` (TASK-78).

The test builds a database at migration 1490 with two scheduler runs.
Then it applies migration 1500 and checks that the runs stay with their
IDs, that the new status inserts, that an unknown status still fails, and
that the index stays.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.scheduler import store as sched_store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

NOW = "2026-11-30T00:00:00+00:00"
DEFINITION = {
    "kind": "code",
    "name": "Heater",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_at_1490(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1490:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _run(conn: sqlite3.Connection, agent_id: str, status: str) -> int:
    # The store writes the columns of the newest schema, so this is plain SQL.
    cursor = conn.execute(
        "INSERT INTO scheduler_runs (agent_id, source, due_at, at, status,"
        " missed_count) VALUES (?, 'review', ?, ?, ?, 1)",
        (agent_id, NOW, NOW, status),
    )
    return int(cursor.lastrowid or 0)


def test_the_runs_stay_and_the_new_status_inserts(tmp_path: Path) -> None:
    conn = _db_at_1490(tmp_path)
    agent = old_agent(conn, DEFINITION)
    with pytest.raises(sqlite3.IntegrityError):
        _run(conn, agent.id, "skipped_agent_off")
    first = _run(conn, agent.id, "submitted")
    second = _run(conn, agent.id, "deferred")

    migrate(conn, default_source())

    runs = sched_store.list_runs(conn, agent.id)
    assert [(r["id"], r["status"]) for r in runs] == [
        (first, "submitted"),
        (second, "deferred"),
    ]
    _run(conn, agent.id, "skipped_agent_off")
    with pytest.raises(sqlite3.IntegrityError):
        _run(conn, agent.id, "unknown")
    indexes = {
        row[1] for row in conn.execute("PRAGMA index_list(scheduler_runs)").fetchall()
    }
    assert "scheduler_runs_agent" in indexes
