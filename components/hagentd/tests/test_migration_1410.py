"""Migration 1410: the invocations of code agents (task-66.4).

The test builds a database at migration 1400 with an agent and three
invocations (one queued, one finished by a rule, one coalesced). Then it
applies migration 1410 and checks that each row stays with its rowid (the
queue order) and its values, that the indexes stay, that the path ``code``
is now allowed, that another path still fails, and that the new table
``code_invocations`` takes a record.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import DROP_CODE_HARNESS, before

NOW = "2026-11-28T00:00:00+00:00"
DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}
INDEXES = {
    "invocations_status",
    "invocations_agent",
    "invocations_last_result",
    "invocations_created",
    "invocations_parent",
    "invocations_coalesced",
}


def _db_at_1400(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1400:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _insert(conn: sqlite3.Connection, agent_id: str, ident: str, **values: str) -> None:
    row = {
        "id": ident,
        "agent_id": agent_id,
        "queue_key": agent_id,
        "source": "event",
        "source_key": "event",
        "dry_run": 0,
        "request": "{}",
        "created_at": NOW,
        "status": "queued",
    } | values
    names = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    query = f"INSERT INTO invocations ({names}) VALUES ({marks})"  # noqa: S608
    conn.execute(query, list(row.values()))


def test_the_invocations_stay_and_take_the_code_path(tmp_path: Path) -> None:
    conn = _db_at_1400(tmp_path)
    agent = old_agent(conn, DEFINITION)
    _insert(conn, agent.id, "q1")
    _insert(conn, agent.id, "r1", status="ok", path="rule", result='"x"')
    _insert(conn, agent.id, "c1", status="coalesced", coalesced_into="r1")
    rows_before = conn.execute(
        "SELECT rowid, * FROM invocations ORDER BY rowid"
    ).fetchall()
    migrate(conn, before(tmp_path, DROP_CODE_HARNESS))
    after = conn.execute("SELECT rowid, * FROM invocations ORDER BY rowid").fetchall()
    # Later migrations add columns at the end (1520: request_id).
    width = len(rows_before[0])
    assert [tuple(r)[:width] for r in after] == [tuple(r) for r in rows_before]
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND tbl_name = 'invocations'"
        )
    }
    assert names >= INDEXES
    _insert(conn, agent.id, "k1", status="ok", path="code")
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, agent.id, "k2", status="ok", path="other")
    insert = (
        "INSERT INTO code_invocations (invocation_id, agent_id, kind, mode,"
        " started_at, ended_at, wall_ms, status) VALUES (?, ?, 'event', 'live',"
        " ?, ?, 0.5, ?)"
    )
    conn.execute(insert, ("k1", agent.id, NOW, NOW, "ok"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("k2", agent.id, NOW, NOW, "other"))
    conn.close()
