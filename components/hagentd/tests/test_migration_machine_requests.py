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
AUTOMATIONS_VERSION = 20261230024137
NOTES_VERSION = 20261230025253
FILES_VERSION = 20261231141601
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


def test_the_automations_keep_each_old_request(tmp_path: Path) -> None:
    """TASK-290: the table is built again for two new kinds. Each row and its
    order stay the same."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, AUTOMATIONS_VERSION))
    agent = old_agent(conn, DEFINITION)
    insert = (
        "INSERT INTO machine_requests (rowid, id, agent_id, kind, state, reason,"
        " access, message_id, decision, created_at, expires_at, updated_at, undos,"
        " inbox, seen_version) VALUES"
        " (?, ?, ?, ?, 'revoked', 'x', '[]', 'm', '{}', ?, ?, ?, '[1]', 'sensors', 4)"
    )
    for number, kind in ((3, "ha_scope"), (9, "egress"), (5, "radio")):
        conn.execute(insert, (number, kind, agent.id, kind, NOW, NOW, NOW))
    conn.commit()
    read = "SELECT rowid AS n, * FROM machine_requests ORDER BY rowid"
    old = [dict(r) for r in conn.execute(read)]
    indexes = "SELECT name, sql FROM sqlite_master WHERE tbl_name = 'machine_requests'"
    names = {r["name"] for r in conn.execute(indexes)}
    assert AUTOMATIONS_VERSION in migrate(conn, default_source())
    assert [dict(r) for r in conn.execute(read)] == old
    found = {r["name"] for r in conn.execute(indexes)}
    assert found == names | {
        "machine_requests_operation",
        "machine_requests_file_operation",
        "machine_requests_files",
    }
    kinds = ("automations", "automation_change", "config_files", "file_change")
    for number, kind in enumerate(kinds, start=20):
        conn.execute(insert, (number, kind, agent.id, kind, NOW, NOW, NOW))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (30, "b", agent.id, "budget", NOW, NOW, NOW))
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()


def test_the_notes_change_no_request(tmp_path: Path) -> None:
    """TASK-291: this migration can run after all of TASK-290, on a database that had
    its release first. The requests and each index of their table stay."""
    folder = before(tmp_path, 10**14)
    (own,) = folder.glob(f"{NOTES_VERSION}_*.sql")
    own.unlink()
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, folder)
    agent = old_agent(conn, DEFINITION)
    insert = (
        "INSERT INTO machine_requests (rowid, id, agent_id, kind, state, reason,"
        " access, message_id, decision, created_at, expires_at, updated_at, undos,"
        " inbox, seen_version) VALUES"
        " (?, ?, ?, ?, 'open', 'x', ?, 'm', '{}', ?, ?, ?, '[1]', 'sensors', 4)"
    )
    pending = '{"automation_id": "7", "started": {"id": "o"}}'
    for number, kind, access in (
        (9, "automations", '{"view": true}'),
        (4, "automation_change", pending),
        (6, "notes", "true"),
    ):
        conn.execute(insert, (number, kind, agent.id, kind, access, NOW, NOW, NOW))
    conn.commit()
    read = "SELECT rowid AS n, * FROM machine_requests ORDER BY rowid"
    table = "SELECT name, sql FROM sqlite_master WHERE tbl_name = 'machine_requests'"
    old = [[tuple(r) for r in conn.execute(sql)] for sql in (read, table)]
    assert migrate(conn, default_source()) == [NOTES_VERSION]
    assert [[tuple(r) for r in conn.execute(sql)] for sql in (read, table)] == old
    with pytest.raises(sqlite3.IntegrityError):  # one pending operation
        row = (10, "b", agent.id, "automation_change", pending, NOW, NOW, NOW)
        conn.execute(insert, row)
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM tool_audit WHERE agent_id = 'a' AND tool"
        " IN ('notes.set', 'notes.restore') ORDER BY id DESC"
    ).fetchall()
    assert "tool_audit_notes" in str([tuple(r) for r in plan])
    conn.close()


def test_the_config_files_keep_each_request(tmp_path: Path) -> None:
    """TASK-300: the table is built again. The rows and the pending operation of an
    automation stay. The contents of a change go with its request."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, FILES_VERSION))
    agent = old_agent(conn, DEFINITION)
    insert = (
        "INSERT INTO machine_requests (rowid, id, agent_id, kind, state, reason,"
        " access, message_id, decision, created_at, expires_at, updated_at, undos,"
        " inbox, seen_version) VALUES"
        " (?, ?, ?, ?, 'open', 'x', ?, 'm', '{}', ?, ?, ?, '[1]', 'sensors', 4)"
    )
    pending = '{"automation_id": "7", "started": {"id": "o"}}'
    for number, kind, access in (
        (9, "notes", "true"),
        (4, "automation_change", pending),
    ):
        conn.execute(insert, (number, kind, agent.id, kind, access, NOW, NOW, NOW))
    conn.commit()
    read = "SELECT rowid AS n, * FROM machine_requests ORDER BY rowid"
    old = [tuple(r) for r in conn.execute(read)]
    assert FILES_VERSION in migrate(conn, default_source())
    assert [tuple(r) for r in conn.execute(read)] == old
    started = '{"started": {"id": "o"}}'
    row = (20, "f", agent.id, "file_change", started, NOW, NOW, NOW)
    conn.execute(insert, row)
    for again in (
        (21, "b", agent.id, "automation_change", pending, NOW, NOW, NOW),
        (22, "c", agent.id, "file_change", started, NOW, NOW, NOW),
    ):
        with pytest.raises(sqlite3.IntegrityError):  # one pending operation
            conn.execute(insert, again)
    conn.execute("INSERT INTO machine_request_files VALUES ('f', 'a.yaml', 'x', NULL)")
    conn.execute("DELETE FROM machine_requests WHERE id = 'automation_change'")
    count = "SELECT count(*) FROM machine_request_files"
    assert conn.execute(count).fetchone()[0] == 1
    conn.execute("DELETE FROM machine_requests WHERE id = 'f'")
    assert conn.execute(count).fetchone()[0] == 0
    conn.close()
