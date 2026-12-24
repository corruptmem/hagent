"""TASK-210.34: the migration of the notice state ``no_target``.

It builds ``machine_messages`` again with a wider CHECK. The rows, the column
order and the indexes stay.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from helpers.migrations import before

VERSION = 20261210190637
NOW = "2026-12-10T00:00:00+00:00"
ROW = {
    "id": "m1",
    "agent_id": "a",
    "kind": "text",
    "state": "final",
    "title": "Leak",
    "in_reply_to": "inbox-1",
    "started_by": "inbox-1",
    "choices": '[{"id": "a", "label": "Yes"}]',
    "question_state": "answered",
    "answer": '{"choice": "a"}',
    "notify": "critical",
    "notice": "downgraded",
    "expires_at": NOW,
    "trace_id": "t",
    "span_id": "s",
    "attachments": '["f"]',
    "created_at": NOW,
    "updated_at": NOW,
    "request_id": "r",
}


def _shape(conn: sqlite3.Connection) -> tuple[list[str], dict[str, str]]:
    columns = [r["name"] for r in conn.execute("PRAGMA table_info(machine_messages)")]
    indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index'"
        " AND tbl_name = 'machine_messages' AND sql IS NOT NULL"
    )
    return columns, {r["name"]: " ".join(r["sql"].split()) for r in indexes}


def test_the_migration_keeps_the_messages(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    shape = _shape(conn)
    assert sorted(shape[0]) == sorted(ROW)
    names = ", ".join(ROW)
    marks = ", ".join("?" for _ in ROW)
    insert = f"INSERT INTO machine_messages (rowid, {names}) VALUES (?, {marks})"  # noqa: S608 - fixed names
    conn.execute(insert, (7, *ROW.values()))
    conn.commit()

    # Only this migration: a later one adds a column.
    assert VERSION in migrate(conn, before(tmp_path, VERSION + 1))
    assert _shape(conn) == shape
    (row,) = conn.execute("SELECT rowid AS at, * FROM machine_messages").fetchall()
    assert dict(row) == {"at": 7, **ROW}
    conn.execute("UPDATE machine_messages SET notice = 'no_target'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE machine_messages SET notice = 'other'")
    conn.close()
