"""TASK-210.34: the migration of the marks of the definition wake.

Each machine agent that exists starts at its current version, so the first
start after the update wakes no agent for an old change.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition, old_agent
from helpers.migrations import before

VERSION = 20261210172701


def _agent(conn: sqlite3.Connection, name: str, kind: str) -> str:
    data = json.dumps(definition(name=name, kind=kind))
    return old_agent(conn, store.parse_definition(data)).id


def test_each_machine_agent_starts_at_its_current_version(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    box = _agent(conn, "Box", "machine")
    _agent(conn, "Code", "code")
    gone = _agent(conn, "Gone", "machine")
    conn.execute("UPDATE agents SET deleted_at = 'x' WHERE id = ?", (gone,))
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change,"
        " created_at) SELECT agent_id, 2, definition, 'edit', created_at"
        " FROM agent_versions WHERE agent_id = ?",
        (box,),
    )
    conn.execute("UPDATE agents SET current_version = 2 WHERE id = ?", (box,))
    conn.commit()
    assert VERSION in migrate(conn, default_source())
    rows = conn.execute("SELECT agent_id, version FROM machine_wake_marks").fetchall()
    assert [tuple(r) for r in rows] == [(box, 2)]
    conn.close()
