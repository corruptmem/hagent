"""Migration 1440: the would-be writes of code agents (task-66.7).

The test builds a database at migration 1430 with a code agent whose stored
definition has no ``mode`` field. Then it applies migration 1440 and checks
that the agent loads with the mode ``live`` (a save adds no version, and a
comparison shows no change), that the new table
``code_shadow_writes`` takes rows and lists them, and that its check refuses
an unknown kind.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from hagent_app.tools.base import ShadowEntry
from hagent_app.tools.shadow import ShadowQuery, insert, list_writes
from helpers.agents import old_agent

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


def test_an_old_agent_is_live_and_the_table_works(tmp_path: Path) -> None:
    conn = _db_at_1430(tmp_path / "db.sqlite")
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    # The stored text is from before the field: remove it.
    [text] = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent.id,)
    ).fetchone()
    stored = json.loads(text)
    del stored["mode"]
    conn.execute(
        "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
        (json.dumps(stored), agent.id),
    )
    conn.commit()
    assert "code_shadow_writes" not in {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master")
    }
    migrate(conn, default_source())
    loaded = store.get_agent(conn, agent.id)
    assert loaded is not None
    assert loaded.definition.mode == "live"
    # A save of the unchanged definition adds no version, and a comparison
    # with a version that has the field shows no change (AC1).
    # The library skills migration (TASK-115) gives the agent the default
    # set, so the unchanged definition carries it too.
    old_form = {**stored, "library_skills": loaded.definition.library_skills}
    same = store.parse_definition(json.dumps(old_form))
    saved, changed = store.update_agent(conn, agent.id, same)
    assert (changed, saved.version) == (False, agent.version)
    with_field = store.parse_definition(json.dumps({**old_form, "mode": "live"}))
    assert store.diff_definitions(same, with_field) == []
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {
        "code_shadow_writes",
        "code_shadow_writes_agent",
        "code_shadow_writes_invocation",
    } <= names
    insert(
        conn,
        agent_id=agent.id,
        invocation_id="inv-1",
        tool="output.set",
        entries=[
            ShadowEntry("output", "flow", {"key": "flow", "value": 41.5}, value=41.5)
        ],
        audit_id=7,
        created_at="2026-11-28T00:00:00+00:00",
    )
    [row] = list_writes(conn, ShadowQuery(agent.id))
    assert (row["kind"], row["target"], row["value"], row["audit_id"]) == (
        "output",
        "flow",
        41.5,
        7,
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
            " kind, tool, arguments) VALUES (?, 'i', 't', 'other', 'x', '{}')",
            (agent.id,),
        )
