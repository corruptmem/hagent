"""Migration 1390: the events of the agent repositories (task-66.2).

The test builds a database at migration 1380 with an agent. Then it
applies migration 1390 and checks that the agent stays, that its old
definition (with no ``kind`` field) reads as a pipeline agent, and that a
new event row can name it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

NOW = "2026-11-28T00:00:00+00:00"
OLD_DEFINITION = {
    "name": "Agent",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_at_1380(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1380:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def test_old_agents_stay_pipeline_agents_and_events_work(tmp_path: Path) -> None:
    conn = _db_at_1380(tmp_path)
    created = old_agent(conn, store.parse_definition(json.dumps(OLD_DEFINITION)))
    # An old version row holds no kind and no operator instructions.
    conn.execute(
        "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
        (json.dumps(OLD_DEFINITION), created.id),
    )
    assert not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'code_repo_events'"
    ).fetchone()
    migrate(conn, default_source())
    agent = store.get_agent(conn, created.id)
    assert agent.definition.kind == "pipeline"
    assert agent.definition.operator_instructions is None
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, created_at)"
        " VALUES (?, 'protected_file_restored', 'core.toml', ?)",
        (created.id, NOW),
    )
    row = conn.execute("SELECT agent_id, detail FROM code_repo_events").fetchone()
    assert tuple(row) == (created.id, "{}")
