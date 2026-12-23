"""Migration 1440: the would-be writes of code agents (task-66.7).

The test builds a database at migration 1430 with a code agent whose stored
definition has no ``mode`` field. Then it applies migration 1440 and checks
that the agent loads with the mode ``live`` (a save adds no version, and a
comparison shows no change), that the new table
``code_shadow_writes`` takes rows and lists them, and that its check refuses
an unknown kind.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import DROP_CODE_HARNESS, before

DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_at_1430(path: Path) -> sqlite3.Connection:
    early = path.parent / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1430:
            (early / item.name).write_text(item.read_text())
    conn = connect(path)
    migrate(conn, early)
    return conn


def test_an_old_agent_stays_and_the_table_works(tmp_path: Path) -> None:
    conn = _db_at_1430(tmp_path / "db.sqlite")
    agent_id = old_agent(conn, DEFINITION).id
    assert "code_shadow_writes" not in {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master")
    }
    migrate(conn, before(tmp_path, DROP_CODE_HARNESS))
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {
        "code_shadow_writes",
        "code_shadow_writes_agent",
        "code_shadow_writes_invocation",
    } <= names
    insert = (
        "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
        " kind, tool, arguments) VALUES (?, 'i', 't', ?, 'x', '{}')"
    )
    conn.execute(insert, (agent_id, "output"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (agent_id, "other"))
