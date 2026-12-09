"""Migration 1420: the origin of a call in the audit log (task-66.5).

The test builds a database at migration 1410 with an agent and two audit
rows (a change and a denial). Then it applies migration 1420 and checks that
each row stays with its values and has no origin, that the indexes stay,
that the audit log writes and reads the origin ``code``, and that another
origin fails.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.agents import old_agent

NOW = "2026-11-28T00:00:00+00:00"
DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_at_1410(path: Path) -> sqlite3.Connection:
    early = path.parent / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1410:
            (early / item.name).write_text(item.read_text())
    conn = connect(path)
    migrate(conn, early)
    return conn


def _row(conn: sqlite3.Connection, agent_id: str, decision: str) -> None:
    conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, invocation_id,"
        " tool, level, request, decision, status)"
        " VALUES (?, ?, 1, 'inv-1', 'ha.call_service', 'control', '{}', ?, ?)",
        (NOW, agent_id, decision, "ok" if decision == "allowed" else "denied"),
    )


async def test_the_audit_rows_stay_and_take_an_origin(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    conn = _db_at_1410(path)
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    _row(conn, agent.id, "allowed")
    _row(conn, agent.id, "denied")
    conn.commit()
    before_rows = conn.execute("SELECT * FROM tool_audit ORDER BY id").fetchall()
    columns = before_rows[0].keys()
    before = [tuple(r) for r in before_rows]
    migrate(conn, default_source())
    rows = conn.execute("SELECT * FROM tool_audit ORDER BY id").fetchall()
    # Later migrations add columns (origin here, code_read in TASK-66.16):
    # compare the columns that existed before.
    assert [tuple(r[c] for c in columns) for r in rows] == before
    assert [r["origin"] for r in rows] == [None, None]
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
            " AND tbl_name = 'tool_audit'"
        )
    }
    assert names >= {"tool_audit_agent", "tool_audit_decision"}
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tool_audit SET origin = 'turn' WHERE id = 1")
    conn.close()

    db = await Database.open(path)
    try:
        audit = AuditLog(db)
        call = AuditCall(agent.id, 1, "inv-2", "ha.get_state", "read", {}, "code")
        row_id = await audit.begin(call)
        await audit.finish(row_id, "ok")
        await audit.denied(call, "out_of_scope", "no")
        entries = await audit.entries(agent.id)
        assert [(e.origin, e.invocation_id, e.status) for e in entries] == [
            ("code", "inv-2", "denied"),
            ("code", "inv-2", "ok"),
            (None, "inv-1", "denied"),
            (None, "inv-1", "ok"),
        ]
    finally:
        await db.close()
