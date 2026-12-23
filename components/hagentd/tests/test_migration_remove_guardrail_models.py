"""The migration that removes guardrails.models (TASK-157), and its revert
file."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

MIGRATION = "20261205011930_remove_guardrail_models.sql"
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261205011930_remove_guardrail_models.sql"
)
OLD_LIST = [
    {
        "provider": "openai",
        "model": "gpt-6-luna",
        "max_input_usd_per_mtok": 2,
        "max_output_usd_per_mtok": None,
    }
]


def _models(conn: sqlite3.Connection, agent_id: str) -> object:
    row = conn.execute(
        "SELECT json_extract(definition, '$.guardrails.models') FROM agent_versions"
        " WHERE agent_id = ? ORDER BY version DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    return None if row[0] is None else json.loads(row[0])


def _builtin_models(conn: sqlite3.Connection, agent_id: str) -> object:
    row = conn.execute(
        "SELECT json_extract(builtin_definition, '$.guardrails.models')"
        " FROM agents WHERE id = ?",
        (agent_id,),
    ).fetchone()
    return None if row[0] is None else json.loads(row[0])


def _old_rows(tmp_path: Path) -> tuple[sqlite3.Connection, str, str]:
    """A database as the release before the migration stored it: one agent
    with a model list, one with an empty list."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    listed = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(name="Listed")))
    )
    empty = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(name="Empty")))
    )
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition,"
        " '$.guardrails.models', json(?)) WHERE agent_id = ?",
        (json.dumps(OLD_LIST), listed.id),
    )
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition,"
        " '$.guardrails.models', json('[]')) WHERE agent_id = ?",
        (empty.id,),
    )
    conn.execute(
        "UPDATE agents SET builtin_definition = (SELECT definition FROM"
        " agent_versions WHERE agent_id = agents.id) WHERE id = ?",
        (listed.id,),
    )
    conn.commit()
    return conn, listed.id, empty.id


def test_migration_removes_the_list_and_old_rows_load(tmp_path: Path) -> None:
    conn, listed, empty = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _models(conn, listed) is None
    assert _models(conn, empty) is None
    assert _builtin_models(conn, listed) is None
    # Each version still loads.
    for agent_id in (listed, empty):
        agent = store.find_agent(conn, agent_id)
        assert agent is not None
        assert "models" not in agent.definition.to_data()["guardrails"]
    # A second run changes nothing and keeps the backup.
    conn.executescript((default_source() / MIGRATION).read_text())
    rows = conn.execute(
        "SELECT tbl, models FROM guardrail_models_backup ORDER BY tbl"
    ).fetchall()
    assert [(r[0], json.loads(r[1])) for r in rows] == [
        ("agent_versions", OLD_LIST),
        ("agents", OLD_LIST),
    ]


def test_revert_puts_the_lists_back(tmp_path: Path) -> None:
    conn, listed, empty = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    conn.executescript(REVERT.read_text())
    assert _models(conn, listed) == OLD_LIST
    assert _builtin_models(conn, listed) == OLD_LIST
    assert _models(conn, empty) is None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name = 'guardrail_models_backup'"
        ).fetchone()[0]
        == 0
    )
