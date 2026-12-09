"""The migration that removes the code agent job ``compaction`` (TASK-174)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

MIGRATION = "20261209031621_remove_compaction_job.sql"
NANO = {"provider": "openai", "model": "gpt-5-nano"}
LUNA = {"provider": "openai", "model": "gpt-6-luna", "reasoning_effort": "low"}


def _jobs(conn: sqlite3.Connection, sql: str, agent_id: str) -> object:
    row = conn.execute(sql, (agent_id,)).fetchone()
    return None if row[0] is None else json.loads(row[0])


def _version_jobs(conn: sqlite3.Connection, agent_id: str) -> object:
    return _jobs(
        conn,
        "SELECT json_extract(definition, '$.models.jobs') FROM agent_versions"
        " WHERE agent_id = ? ORDER BY version DESC LIMIT 1",
        agent_id,
    )


def _builtin_jobs(conn: sqlite3.Connection, agent_id: str) -> object:
    return _jobs(
        conn,
        "SELECT json_extract(builtin_definition, '$.models.jobs') FROM agents"
        " WHERE id = ?",
        agent_id,
    )


def _old_rows(tmp_path: Path) -> tuple[sqlite3.Connection, str]:
    """A database as the release before the migration stored it: a code
    agent with the job compaction in its version and its built-in copy, and
    a job_models setting that names it."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    agent = store.create_agent(
        conn,
        store.parse_definition(
            json.dumps(
                definition(name="Old", kind="code", models__jobs={"advisor": NANO})
            )
        ),
    )
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition,"
        " '$.models.jobs.compaction', json(?)) WHERE agent_id = ?",
        (json.dumps(NANO), agent.id),
    )
    conn.execute(
        "UPDATE agents SET builtin_definition = (SELECT definition FROM"
        " agent_versions WHERE agent_id = agents.id) WHERE id = ?",
        (agent.id,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
        " VALUES ('job_models', ?, '2026-12-01T00:00:00+00:00')",
        (json.dumps({"compaction": LUNA, "advisor": "chat"}),),
    )
    conn.commit()
    return conn, agent.id


def test_migration_removes_the_job_and_old_rows_load(tmp_path: Path) -> None:
    conn, agent_id = _old_rows(tmp_path)
    assert "compaction" in _version_jobs(conn, agent_id)  # type: ignore[operator]
    conn.executescript((default_source() / MIGRATION).read_text())
    for jobs in (_version_jobs(conn, agent_id), _builtin_jobs(conn, agent_id)):
        assert isinstance(jobs, dict)
        assert "compaction" not in jobs
        assert jobs["advisor"]["model"] == "gpt-5-nano"
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'job_models'"
    ).fetchone()
    assert json.loads(row[0]) == {"advisor": "chat"}
    agent = store.find_agent(conn, agent_id)
    assert agent is not None
    assert [job for job, _ in agent.definition.models.jobs.items()] == ["advisor"]
    # A second run changes nothing.
    before = _version_jobs(conn, agent_id)
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _version_jobs(conn, agent_id) == before


def test_an_old_row_loads_before_the_migration(tmp_path: Path) -> None:
    """The definition model drops the key, so a row that the migration has
    not changed yet still loads."""
    conn, agent_id = _old_rows(tmp_path)
    agent = store.find_agent(conn, agent_id)
    assert agent is not None
    assert "compaction" not in agent.definition.to_data()["models"]["jobs"]
