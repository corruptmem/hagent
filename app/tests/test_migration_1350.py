"""Migration 1350: no default limit of model calls per invocation (task-52).

The test builds a database at migration 1330 (the schema of the live
installation). It fills it with definitions in the shapes that the live
database holds:

- a copy of migration 1300, with no ``max_model_calls`` key;
- a version that the app wrote with ``to_json`` and the old default 10;
- a version where a person set a different value (100);
- a built-in copy with 10, and a built-in copy with a different value.

Then it applies migration 1350 and checks that only the value 10 becomes
null, that every other field stays, and that each definition loads.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.store import find_agent, find_version
from hagent_app.skills_library import DEFAULT_LIBRARY_SKILLS
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

NOW = "2026-11-24T00:00:00+00:00"
A = "a" * 32
B = "b" * 32
C = "c" * 32


def _written(limit: int | None) -> dict[str, Any]:
    """A definition as ``to_json`` of app 0.4.0 wrote it: every field."""
    data: dict[str, Any] = json.loads(
        AgentDefinition.from_json(json.dumps(definition())).to_json()
    )
    data["guardrails"]["max_model_calls"] = limit
    return data


def _from_1300() -> dict[str, Any]:
    """A definition that migration 1300 wrote: no ``max_model_calls`` key."""
    data = _written(10)
    data["guardrails"] = {"models": []}
    return data


def _db_at_1330(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1330:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _agent(
    conn: sqlite3.Connection,
    agent_id: str,
    name: str,
    versions: list[dict[str, Any]],
    builtin: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
        " builtin_definition, builtin_key) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            name,
            len(versions),
            NOW,
            NOW,
            None if builtin is None else json.dumps(builtin),
            None if builtin is None else f"key-{agent_id[0]}",
        ),
    )
    for n, data in enumerate(versions, start=1):
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (agent_id, n, json.dumps(data), "create" if n == 1 else "edit", NOW),
        )


def _stored(conn: sqlite3.Connection, agent_id: str, version: int) -> dict[str, Any]:
    text = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ? AND version = ?",
        (agent_id, version),
    ).fetchone()[0]
    result: dict[str, Any] = json.loads(text)
    return result


def _builtin(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any]:
    text = conn.execute(
        "SELECT builtin_definition FROM agents WHERE id = ?", (agent_id,)
    ).fetchone()[0]
    result: dict[str, Any] = json.loads(text)
    return result


@pytest.fixture
def migrated(tmp_path: Path) -> sqlite3.Connection:
    conn = _db_at_1330(tmp_path)
    # A: migrated by 1300, then edited by the app with the old default, then
    # a person set 100 by hand (the current version).
    _agent(conn, A, "Agent A", [_from_1300(), _written(10), _written(100)])
    # B: still at the old default; built-in copy at the old default.
    _agent(conn, B, "Agent B", [_from_1300(), _written(10)], builtin=_written(10))
    # C: a person set 0; the built-in copy has 30.
    _agent(conn, C, "Agent C", [_written(0)], builtin=_written(30))
    migrate(conn, default_source())
    return conn


def test_only_the_old_default_becomes_null(migrated: sqlite3.Connection) -> None:
    guard = "guardrails"
    assert "max_model_calls" not in _stored(migrated, A, 1)[guard]
    assert _stored(migrated, A, 2)[guard]["max_model_calls"] is None
    assert _stored(migrated, A, 3)[guard]["max_model_calls"] == 100
    assert _stored(migrated, B, 2)[guard]["max_model_calls"] is None
    assert _builtin(migrated, B)[guard]["max_model_calls"] is None
    assert _stored(migrated, C, 1)[guard]["max_model_calls"] == 0
    assert _builtin(migrated, C)[guard]["max_model_calls"] == 30


def test_the_other_fields_stay(migrated: sqlite3.Connection) -> None:
    expected = _written(None)
    assert _stored(migrated, A, 2) == expected
    assert _builtin(migrated, B) == expected
    # The test agents are code agents since TASK-255.3 removed the pipeline
    # harness. A later migration gives the current version of each code
    # agent the default skills (version 2 of B).
    expected["library_skills"] = list(DEFAULT_LIBRARY_SKILLS)
    assert _stored(migrated, B, 2) == expected


def test_every_definition_loads_with_the_new_default(
    migrated: sqlite3.Connection,
) -> None:
    limits = {
        (A, 1): None,
        (A, 2): None,
        (A, 3): 100,
        (B, 1): None,
        (B, 2): None,
        (C, 1): 0,
    }
    for (agent_id, version), limit in limits.items():
        found = find_version(migrated, agent_id, version)
        assert found is not None
        assert found.definition.guardrails.max_model_calls == limit
    agent = find_agent(migrated, A)
    assert agent is not None
    assert agent.definition.guardrails.max_model_calls == 100
    for agent_id, limit in ((B, None), (C, 30)):
        core = AgentDefinition.from_json(json.dumps(_builtin(migrated, agent_id)))
        assert core.guardrails.max_model_calls == limit


def test_the_migration_runs_once(migrated: sqlite3.Connection) -> None:
    applied = migrated.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version = 1350"
    ).fetchone()[0]
    assert applied == 1
    assert migrate(migrated, default_source()) == []
