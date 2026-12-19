"""TASK-210.17: the migration of the harness requests.

It adds the table of the requests, the request of an app card, and the
note and the request of a definition version. Old rows have NULL there.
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

VERSION = 20261210051033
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
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    conn.commit()
    assert VERSION in migrate(conn, default_source())
    row = conn.execute("SELECT note, request_id FROM agent_versions").fetchone()
    assert tuple(row) == (None, None)
    insert = (
        "INSERT INTO machine_requests (id, agent_id, kind, state, reason, ha,"
        " message_id, created_at, expires_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'x', '{}', 'm', ?, ?, ?)"
    )
    conn.execute(insert, ("a", agent.id, "ha_scope", "open", NOW, NOW, NOW))
    for kind, state in (("budget", "open"), ("ha_scope", "lost")):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("b", agent.id, kind, state, NOW, NOW, NOW))
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
