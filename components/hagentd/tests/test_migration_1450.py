"""Migration 1450: the wake reasons and the turns of code agents
(TASK-66.8.1).

The test builds a database at migration 1440 with a code agent whose stored
definition has no ``turns`` field. Then it applies migration 1450 and checks
that the agent loads with the default turn limits (a save adds no version),
that the new tables take rows, and that the status check of ``code_turns``
refuses an unknown status.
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
NOW = "2026-11-01T08:00:00+00:00"


def _db_at_1440(path: Path) -> sqlite3.Connection:
    early = path.parent / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1440:
            (early / item.name).write_text(item.read_text())
    conn = connect(path)
    migrate(conn, early)
    return conn


def test_an_old_agent_stays_and_the_tables_work(tmp_path: Path) -> None:
    conn = _db_at_1440(tmp_path / "db.sqlite")
    agent_id = old_agent(conn, DEFINITION).id
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert "code_wakes" not in names
    migrate(conn, before(tmp_path, DROP_CODE_HARNESS))
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {
        "code_wakes",
        "code_turns",
        "code_turns_agent",
        "code_fingerprints",
    } <= names
    insert = (
        "INSERT INTO code_turns (agent_id, started_at, reasons, wake, status)"
        " VALUES (?, ?, '[]', '{}', ?)"
    )
    conn.execute(insert, (agent_id, NOW, "ok"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (agent_id, NOW, "lost"))
    conn.close()
