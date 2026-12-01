"""Migration 1400: the environment files of code agents (task-66.3).

The test builds a database at migration 1390 with a code agent and a
repository event. Then it applies migration 1400 and checks that the agent
and the event stay, and that the agent has no environment row yet. Then
it opens the upgraded database with the app wrapper. The first ``ensure``
stores the base template. A second ``ensure`` with a newer template keeps
the first copy.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.envs import EnvFiles, EnvStore, template
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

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


async def test_code_agents_stay_and_get_the_template_on_first_use(
    tmp_path: Path,
) -> None:
    conn = _db_at_1390(tmp_path)
    created = old_agent(conn, store.parse_definition(json.dumps(CODE_DEFINITION)))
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
    conn.commit()
    conn.close()

    db = await Database.open(tmp_path / "db.sqlite")
    try:
        files = template()
        assert await EnvStore(db).ensure(created.id) == files
        newer = EnvFiles(files.pyproject + b"# newer\n", files.lock)
        assert await EnvStore(db, source=lambda: newer).ensure(created.id) == files
        record = await EnvStore(db).get(created.id)
        assert record is not None
        assert record.files == files
        assert record.digest == files.digest
        assert (record.built_digest, record.build, record.error) == (None, None, None)
    finally:
        await db.close()
