"""Migration 1450: the wake reasons and the turns of code agents
(TASK-66.8.1).

The test builds a database at migration 1440 with a code agent whose stored
definition has no ``turns`` field. Then it applies migration 1450 and checks
that the agent loads with the default turn limits (a save adds no version),
that the new tables take rows, and that the status check of ``code_turns``
refuses an unknown status.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.agents.definition import TurnLimits
from hagent_app.code import wake_store
from hagent_app.code.wake_store import FingerprintRow, WakeRow
from hagent_app.code.wakes import Failure, Wake
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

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


def test_an_old_agent_gets_the_default_limits_and_the_tables_work(
    tmp_path: Path,
) -> None:
    conn = _db_at_1440(tmp_path / "db.sqlite")
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    [text] = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent.id,)
    ).fetchone()
    stored = json.loads(text)
    del stored["turns"]
    conn.execute(
        "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
        (json.dumps(stored), agent.id),
    )
    conn.commit()
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert "code_wakes" not in names
    migrate(conn, default_source())
    loaded = store.get_agent(conn, agent.id)
    assert loaded is not None
    assert loaded.definition.turns == TurnLimits()
    # The library skills migration (TASK-115) gives the agent the default
    # set, so the unchanged definition carries it too.
    same = store.parse_definition(
        json.dumps({**stored, "library_skills": loaded.definition.library_skills})
    )
    saved, changed = store.update_agent(conn, agent.id, same)
    assert (changed, saved.version) == (False, agent.version)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {
        "code_wakes",
        "code_turns",
        "code_turns_agent",
        "code_fingerprints",
    } <= names
    wake = Wake()
    wake.add_failure(Failure("limit:wall:event", "error", NOW))
    wake_store.save(conn, agent.id, WakeRow(wake, NOW, None), NOW)
    assert wake_store.pending_agents(conn) == [agent.id]
    turn_id = wake_store.start_turn(conn, agent.id, NOW, wake)
    wake_store.end_turn(conn, turn_id, NOW, "ok", reloaded=True)
    [turn] = wake_store.list_turns(conn, agent.id)
    assert (turn["status"], turn["reloaded"], turn["reasons"]) == (
        "ok",
        True,
        ["error"],
    )
    wake_store.put_fingerprint(
        conn, FingerprintRow(agent.id, "limit:wall:event", blocked_at=NOW, last_at=NOW)
    )
    assert wake_store.blocked_agents(conn) == {agent.id: ["limit:wall:event"]}
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO code_turns (agent_id, started_at, reasons, wake, status)"
            " VALUES (?, ?, '[]', '{}', 'lost')",
            (agent.id, NOW),
        )
    conn.close()
