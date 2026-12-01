"""Migration 1490: the change requests of code agents (TASK-66.9.1).

The test builds a database at migration 1480, applies migration 1490, and
checks that the new table takes a row and that its checks refuse an
unknown kind and an unknown status.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source

NOW = "2026-11-30T08:00:00+00:00"


def _db_at(path: Path, last: int) -> sqlite3.Connection:
    early = path.parent / f"upto-{last}"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= last:
            (early / item.name).write_text(item.read_text())
    conn = connect(path)
    migrate(conn, early)
    return conn


def _insert(conn: sqlite3.Connection, kind: str, status: str) -> None:
    conn.execute(
        "INSERT INTO code_requests (id, agent_id, kind, status, commit_sha, "
        "blob, text, reason, created_at, updated_at) "
        "VALUES (?, 'a', ?, ?, 'c', 'b', 't', 'r', ?, ?)",
        (f"{kind}-{status}", kind, status, NOW, NOW),
    )


def test_the_table_of_change_requests(tmp_path: Path) -> None:
    conn = _db_at(tmp_path / "db.sqlite", 1480)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()}
    assert "code_requests" not in names
    migrate(conn, default_source())
    _insert(conn, "core", "pending")
    row = conn.execute(
        "SELECT detail, edited, decision_commit FROM code_requests"
    ).fetchone()
    assert tuple(row) == ("{}", None, None)
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, "settings", "pending")
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, "core", "applied")
    conn.close()
