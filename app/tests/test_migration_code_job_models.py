"""The migration that removes the summary model of each code agent
(TASK-143), and its revert file.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

MIGRATION = "20261204124430_code_job_models.sql"
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261204124430_code_job_models.sql"
)
SUMMARY = {"provider": "openai", "model": "gpt-5-nano", "reasoning_effort": None}


def _summary(conn: sqlite3.Connection, agent_id: str) -> object:
    row = conn.execute(
        "SELECT json_extract(definition, '$.models.summary') FROM agent_versions "
        "WHERE agent_id = ? ORDER BY version DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    return None if row[0] is None else json.loads(row[0])


def _old_rows(tmp_path: Path) -> tuple[sqlite3.Connection, str, str]:
    """A database with a code agent and a pipeline agent that each have a
    summary model, as the release before the migration stored them."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    code = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    # TASK-255.3 removed the pipeline harness, so the test writes the old
    # pipeline row with SQL: a definition with no kind.
    pipeline = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(name="Pipe")))
    )
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(json_remove(definition, "
        "'$.kind', '$.models.jobs'), '$.models.summary', json(?)) "
        "WHERE agent_id = ?",
        (json.dumps(SUMMARY), pipeline.id),
    )
    # The old release stored the summary model of a code agent, and had no
    # field models.jobs.
    conn.execute(
        "UPDATE agent_versions SET definition = json_remove(json_set(definition, "
        "'$.models.summary', json(?)), '$.models.jobs') WHERE agent_id = ?",
        (json.dumps(SUMMARY), code.id),
    )
    conn.commit()
    return conn, code.id, pipeline.id


def test_code_agents_lose_the_summary_model(tmp_path: Path) -> None:
    conn, code, pipeline = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _summary(conn, code) is None
    # A pipeline agent keeps its summary model.
    assert _summary(conn, pipeline) == SUMMARY
    # The changed definition is valid, and each job runs on the chat model.
    got = store.get_agent(conn, code).definition
    assert got.models.summary is None
    assert got.models.job("chat_compaction") == got.models.chat
    assert got.models.job("goal_verify") == got.models.chat


def test_the_revert_file_puts_the_summary_model_back(tmp_path: Path) -> None:
    conn, code, pipeline = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    conn.executescript(REVERT.read_text())
    assert _summary(conn, code) == SUMMARY
    assert _summary(conn, pipeline) == SUMMARY
    jobs = conn.execute(
        "SELECT count(*) FROM agent_versions "
        "WHERE json_type(definition, '$.models.jobs') IS NOT NULL"
    ).fetchone()[0]
    assert jobs == 0
    version = int(MIGRATION.split("_", 1)[0])
    applied = conn.execute(
        "SELECT count(*) FROM schema_migrations WHERE version = ?", (version,)
    ).fetchone()[0]
    assert applied == 0
