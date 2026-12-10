"""Migration 20261209072337: the origin ``machine`` in the audit log.

The test builds a database at the migration before it, with two audit
rows (origin ``code`` and no origin). Then it applies the migration and
checks that the rows stay as they were, that the migration adds only the
flag column ``machine``, that the CHECK of ``origin`` stays, and that the
audit log writes and reads the origin ``machine``. A reader of
``origin = 'code'`` never sees a machine row.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.inspection.queries import _audit
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.agents import old_agent
from helpers.migrations import before as source_before

VERSION = 20261209072337
NOW = "2026-12-09T00:00:00+00:00"
DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_before(path: Path) -> sqlite3.Connection:
    early = path.parent / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
            (early / item.name).write_text(item.read_text())
    conn = connect(path)
    migrate(conn, early)
    return conn


def _row(conn: sqlite3.Connection, agent_id: str, origin: str | None) -> None:
    conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, invocation_id,"
        " tool, level, request, decision, status, origin)"
        " VALUES (?, ?, 1, 'inv-1', 'ha.get_state', 'read', '{}', 'allowed', 'ok', ?)",
        (NOW, agent_id, origin),
    )


def _schema(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tool_audit'"
    ).fetchone()
    return str(row[0])


def _rootpage(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT rootpage FROM sqlite_master WHERE type = 'table'"
        " AND name = 'tool_audit'"
    ).fetchone()
    return int(row[0])


async def test_the_migration_adds_only_a_flag_column(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    conn = _db_before(path)
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    _row(conn, agent.id, "code")
    _row(conn, agent.id, None)
    before_rows = conn.execute("SELECT * FROM tool_audit ORDER BY id").fetchall()
    columns = list(before_rows[0].keys())
    before = [tuple(r) for r in before_rows]
    before_schema = _schema(conn)
    before_root = _rootpage(conn)

    # Only this migration: later ones add columns too.
    assert VERSION in migrate(conn, source_before(tmp_path, VERSION + 1))

    rows = conn.execute("SELECT * FROM tool_audit ORDER BY id").fetchall()
    # The old columns keep their order and values; one column comes last.
    assert list(rows[0].keys()) == [*columns, "machine"]
    assert [tuple(r)[: len(columns)] for r in rows] == before
    assert [r["machine"] for r in rows] == [0, 0]
    # The migration did not rebuild the table: the CHECK of origin stays,
    # and the root page of the table is the same.
    assert "origin IN ('code')" in before_schema
    assert "origin IN ('code')" in _schema(conn)
    assert "machine INTEGER NOT NULL DEFAULT 0" in _schema(conn)
    assert _rootpage(conn) == before_root
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tool_audit SET origin = 'machine' WHERE id = 1")
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()

    db = await Database.open(path)
    try:
        audit = AuditLog(db)
        call = AuditCall(
            agent.id, 1, None, "ha.get_state", "read", {}, "machine", code_read=True
        )
        row_id = await audit.begin(call)
        await audit.finish(row_id, "ok")
        await audit.denied(call, "out_of_scope", "no")
        entries = await audit.entries(agent.id)
        assert [e.origin for e in entries] == ["machine", "machine", None, "code"]

        def raw(c: sqlite3.Connection) -> list[sqlite3.Row]:
            return c.execute("SELECT * FROM tool_audit ORDER BY id").fetchall()

        stored = await db.run(raw)
        assert [(r["origin"], r["machine"]) for r in stored] == [
            ("code", 0),
            (None, 0),
            (None, 1),
            (None, 1),
        ]
        assert [_audit(r)["origin"] for r in stored] == [
            "code",
            None,
            "machine",
            "machine",
        ]

        def code_rows(c: sqlite3.Connection) -> int:
            q = "SELECT COUNT(*) FROM tool_audit WHERE origin = 'code'"
            return int(c.execute(q).fetchone()[0])

        assert await db.run(code_rows) == 1
    finally:
        await db.close()
