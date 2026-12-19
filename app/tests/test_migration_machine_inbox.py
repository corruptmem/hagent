"""TASK-210.16: the migration of the machine inbox.

It adds the tables of the messages, the inbox, the message options and
the attachments. It drops the AG-UI run tables and the ports of the
removed mode ``agui``. Other ports stay.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

VERSION = 20261210025627
NOW = "2026-12-10T00:00:00+00:00"
DEFINITION = {
    "kind": "machine",
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def test_the_migration_drops_agui_and_adds_the_inbox(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    conn.executemany(
        "INSERT INTO machine_ports (agent_id, name, mode, port, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (agent.id, "chat", "agui", 8080, NOW, NOW),
            (agent.id, "tools", "mcp", 8081, NOW, NOW),
        ],
    )
    conn.execute(
        "INSERT INTO machine_runs (id, agent_id, thread_id, source, status,"
        " started_at) VALUES ('r', ?, 't', 'agent', 'finished', ?)",
        (agent.id, NOW),
    )
    conn.commit()

    assert VERSION in migrate(conn, default_source())
    tables = _tables(conn)
    assert {"machine_runs", "machine_run_events"}.isdisjoint(tables)
    assert {
        "machine_messages",
        "machine_inbox",
        "machine_inbox_drops",
        "machine_options",
        "machine_files",
    } <= tables
    ports = conn.execute("SELECT name, mode FROM machine_ports").fetchall()
    assert [tuple(p) for p in ports] == [("tools", "mcp")]

    # Inbox IDs never repeat: AUTOINCREMENT.
    for _ in range(2):
        conn.execute(
            "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
            " attempt, trace_id, span_id, data, created_at, updated_at)"
            " VALUES (?, 'wake', 'app', 'x', 'queued', 0, 't', 's', '{}', ?, ?)",
            (agent.id, NOW, NOW),
        )
    conn.execute("DELETE FROM machine_inbox WHERE id = 2")
    conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " attempt, trace_id, span_id, data, created_at, updated_at)"
        " VALUES (?, 'wake', 'app', 'x', 'queued', 0, 't', 's', '{}', ?, ?)",
        (agent.id, NOW, NOW),
    )
    ids = [r[0] for r in conn.execute("SELECT id FROM machine_inbox ORDER BY id")]
    assert ids == [1, 3]
    # The checks refuse a bad state.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE machine_inbox SET state = 'lost'")
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
