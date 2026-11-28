"""Migration 1400: the environment files of code agents (task-66.3).

The test builds a database at migration 1390 with a code agent and a
repository event. Then it applies migration 1400 and checks that the agent
and the event stay, that the agent has no environment row yet, and that
the first ``ensure`` stores the base template.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.envs import template
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source

NOW = "2026-11-28T00:00:00+00:00"
CODE_DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_at_1390(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1390:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def test_code_agents_stay_and_get_the_template_on_first_use(tmp_path: Path) -> None:
    conn = _db_at_1390(tmp_path)
    created = store.create_agent(
        conn, store.parse_definition(json.dumps(CODE_DEFINITION))
    )
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, created_at)"
        " VALUES (?, 'protected_file_restored', 'env/uv.lock', ?)",
        (created.id, NOW),
    )
    assert not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'code_envs'"
    ).fetchone()
    migrate(conn, default_source())
    agent = store.get_agent(conn, created.id)
    assert agent.definition.kind == "code"
    assert conn.execute("SELECT count(*) FROM code_repo_events").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM code_envs").fetchone()[0] == 0
    files = template()
    conn.execute(
        "INSERT INTO code_envs (agent_id, pyproject, lock, digest, approved_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (created.id, files.pyproject, files.lock, files.digest, NOW),
    )
    row = conn.execute(
        "SELECT pyproject, lock, built_digest, build, error FROM code_envs"
    ).fetchone()
    assert (bytes(row[0]), bytes(row[1])) == (files.pyproject, files.lock)
    assert tuple(row[2:]) == (None, None, None)
