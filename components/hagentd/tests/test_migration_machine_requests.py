"""TASK-210.17: the migration of the harness requests.

It adds the table of the requests, the request of an app card, and the
note and the request of a definition version. Old rows have NULL there.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

VERSION = 20261210051033
KINDS_VERSION = 20261229040241
NOTES_VERSION = 20261230025253
NOW = "2026-12-10T00:00:00+00:00"
DEFINITION = {
    "kind": "machine",
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def test_the_migration_adds_the_requests(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    agent = old_agent(conn, DEFINITION)
    conn.commit()
    assert VERSION in migrate(conn, default_source())
    row = conn.execute("SELECT note, request_id FROM agent_versions").fetchone()
    assert tuple(row) == (None, None)
    insert = (
        "INSERT INTO machine_requests (id, agent_id, kind, state, reason, access,"
        " message_id, created_at, expires_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'x', '{}', 'm', ?, ?, ?)"
    )
    conn.execute(insert, ("a", agent.id, "ha_scope", "open", NOW, NOW, NOW))
    for kind, state in (("budget", "open"), ("ha_scope", "lost")):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("b", agent.id, kind, state, NOW, NOW, NOW))
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()


def test_the_new_kinds_keep_each_old_request(tmp_path: Path) -> None:
    """TASK-260: the table is built again. Each row stays the same, and the
    column ``ha`` is now ``access``. ``seen_version`` is new."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, KINDS_VERSION))
    agent = old_agent(conn, DEFINITION)
    row: dict[str, Any] = {
        "id": "a",
        "agent_id": agent.id,
        "kind": "ha_scope",
        "state": "revoked",
        "reason": "x",
        "ha": '{"read": {}}',
        "message_id": "m",
        "decision": '{"by": "operator"}',
        "created_at": NOW,
        "expires_at": NOW,
        "updated_at": NOW,
        "undos": '[{"by": "operator"}]',
        "inbox": "sensors",
    }
    conn.execute(
        f"INSERT INTO machine_requests (rowid, {', '.join(row)})"  # noqa: S608
        f" VALUES (7, {', '.join('?' * len(row))})",
        tuple(row.values()),
    )
    conn.commit()
    assert KINDS_VERSION in migrate(conn, default_source())
    found = dict(conn.execute("SELECT rowid AS n, * FROM machine_requests").fetchone())
    assert found.pop("n") == 7
    # Nobody knows which version an old approval saw.
    row["access"], row["seen_version"] = row.pop("ha"), None
    assert found == row
    for kind in ("egress", "radio"):
        conn.execute(
            "INSERT INTO machine_requests SELECT ?, agent_id, ?, 'open', reason,"
            " '[]', message_id, NULL, created_at, expires_at, updated_at, '[]',"
            " inbox, 4 FROM machine_requests WHERE id = 'a'",
            (kind, kind),
        )
    names = {
        r["name"]
        for r in conn.execute("SELECT name FROM pragma_index_list('machine_requests')")
    }
    assert {"machine_requests_agent", "machine_requests_open"} <= names
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()


def test_the_notes_kind_keeps_each_old_request(tmp_path: Path) -> None:
    """TASK-291: the table is built again, with one column list for both."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, NOTES_VERSION))
    agent = old_agent(conn, DEFINITION)
    insert = (
        "INSERT INTO machine_requests (rowid, id, agent_id, kind, state, reason,"
        " access, message_id, decision, created_at, expires_at, updated_at, undos,"
        " inbox, seen_version) VALUES (?, ?, ?, ?, 'open', 'x', 'true', 'm', '{}',"
        " ?, ?, ?, '[1]', 'sensors', 4)"
    )
    conn.execute(insert, (7, "a", agent.id, "radio", NOW, NOW, NOW))
    conn.commit()
    select = "SELECT rowid AS n, * FROM machine_requests"
    old = dict(conn.execute(select).fetchone())
    assert NOTES_VERSION in migrate(conn, default_source())
    assert dict(conn.execute(select).fetchone()) == old
    for n, kind in enumerate(("notes", "automations", "automation_change"), start=8):
        conn.execute(insert, (n, kind, agent.id, kind, NOW, NOW, NOW))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (20, "b", agent.id, "budget", NOW, NOW, NOW))
    sql = "SELECT name FROM pragma_index_list('machine_requests')"
    names = {r["name"] for r in conn.execute(sql)}
    assert {"machine_requests_agent", "machine_requests_open"} <= names
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM tool_audit WHERE agent_id = 'a' AND tool"
        " IN ('notes.set', 'notes.restore') ORDER BY id DESC"
    ).fetchall()
    assert "tool_audit_notes" in str([tuple(r) for r in plan])
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
