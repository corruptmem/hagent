"""TASK-293.9: the versions that the operator saves.

The table of the versions is built again for the new reason. Each row, its
order, the old columns and the index stay the same. Two columns are new.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

VERSION = 20261230172208
NOW = "2026-12-30T00:00:00+00:00"
DEFINITION = {
    "kind": "machine",
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}
READ = "SELECT rowid AS n, * FROM machine_versions ORDER BY rowid"
COLUMNS = "SELECT * FROM pragma_table_info('machine_versions')"
INDEXES = (
    "SELECT name, sql FROM sqlite_master"
    " WHERE type = 'index' AND tbl_name = 'machine_versions' ORDER BY name"
)
KEYS = "SELECT * FROM pragma_foreign_key_list('machine_versions')"


NEW = {"seq", "confirmed"}


def _old(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """The rows and the columns without the new ones."""
    return [
        # The primary key is now ``seq``, and ``cid`` is the place of the column.
        {k: v for k, v in row.items() if k not in {*NEW, "pk", "cid"}}
        for row in rows
        if row.get("name") not in NEW
    ]


def _all(conn: sqlite3.Connection, sql: str) -> list[dict[str, object]]:
    return [dict(row) for row in conn.execute(sql)]


def test_the_new_reason_keeps_each_old_version(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    agent = old_agent(conn, DEFINITION)
    insert = (
        "INSERT INTO machine_versions (rowid, agent_id, snapshot, reason, label,"
        " definition_version, created_at, deleted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    rows = (
        (3, "agent", "before X", None, None),
        (9, "schedule", "", None, NOW),
        (5, "definition_change", "before definition version 4", 4, None),
        (7, "before_revert", "before the revert", None, None),
    )
    for number, reason, label, definition, deleted in rows:
        conn.execute(
            insert,
            (number, agent.id, f"s{number}", reason, label, definition, NOW, deleted),
        )
    conn.commit()
    old = [_all(conn, sql) for sql in (READ, COLUMNS, INDEXES, KEYS)]
    assert len(old[0]) == len(rows)

    assert VERSION in migrate(conn, default_source())

    new = [_all(conn, sql) for sql in (READ, COLUMNS, INDEXES, KEYS)]
    assert [_old(rows) for rows in new] == [_old(rows) for rows in old]
    # The order is the old one. Each old row came after its snapshot.
    assert [(r["seq"], r["confirmed"]) for r in new[0]] == [(r["n"], 1) for r in old[0]]
    conn.execute(insert, (10, agent.id, "s10", "operator", "x", None, NOW, None))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (11, agent.id, "s11", "other", "x", None, NOW, None))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (12, agent.id, "s10", "agent", "x", None, NOW, None))
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()
