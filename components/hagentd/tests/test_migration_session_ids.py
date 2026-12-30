"""The migration of TASK-293.14 keeps each session and gives it an ID."""

from __future__ import annotations

from pathlib import Path

from hagent_app.storage import connect, migrate
from helpers.migrations import before

VERSION = 20261230202714


def test_the_migration_keeps_the_sessions(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    rows = [(str(n) * 64, "u", "Person A", 1.0, 2.0 + n) for n in range(3)]
    with conn:
        conn.executemany("INSERT INTO login_sessions VALUES (?, ?, ?, ?, ?)", rows)
    old = [
        r["name"] for r in conn.execute("PRAGMA index_list(login_sessions)").fetchall()
    ]
    migrate(conn)
    found = conn.execute("SELECT * FROM login_sessions ORDER BY token_hash").fetchall()
    assert [tuple(r)[:5] for r in found] == rows
    assert len({r["id"] for r in found}) == len(rows)
    assert all(len(r["id"]) == 16 and r["device"] is None for r in found)
    new = [r["name"] for r in conn.execute("PRAGMA index_list(login_sessions)")]
    assert set(new) == {*old, "login_sessions_id"}
    conn.close()
