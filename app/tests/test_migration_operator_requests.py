"""Migration 20261202105034: asynchronous operator requests (TASK-86).

The test builds a database at the migration before it, with one approval
request and two answers. It applies the migration and checks that the rows
stay, with the defaults ``mode = 'wait'`` and ``kind = 'call'``, that the
new status and decision are valid, and that the foreign keys hold.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import REMOVE_APPROVALS, before

VERSION = 20261202105034

DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _db_before(path: Path) -> sqlite3.Connection:
    early = path.parent / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
            (early / item.name).write_text(item.read_text())
    conn = connect(path)
    migrate(conn, early)
    return conn


def test_rows_stay_and_new_values_are_valid(tmp_path: Path) -> None:
    conn = _db_before(tmp_path / "db.sqlite")
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    conn.execute(
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
        "agent_version, tool, summary, request, approvers, status, diff) "
        "VALUES ('r1', 't', 't', ?, ?, 'ha.call_service', 's', '{}', '[]', "
        "'accepted', NULL)",
        (agent.id, agent.version),
    )
    for decision in ("accept", "reject"):
        conn.execute(
            "INSERT INTO approval_answers (request_id, received_at, decision, "
            "via, outcome) VALUES ('r1', 't', ?, 'api', 'applied')",
            (decision,),
        )

    migrate(conn, before(tmp_path, REMOVE_APPROVALS))

    row = conn.execute(
        "SELECT status, mode, kind, origin, delivered_at FROM approval_requests"
    ).fetchone()
    assert tuple(row) == ("accepted", "wait", "call", None, None)
    answers = conn.execute(
        "SELECT request_id, decision FROM approval_answers ORDER BY id"
    ).fetchall()
    assert [tuple(a) for a in answers] == [("r1", "accept"), ("r1", "reject")]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    conn.execute(
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
        "agent_version, tool, summary, request, approvers, status, mode, kind, "
        "origin, dedupe_key) VALUES ('q1', 't', 't', ?, ?, 'operator.ask', 's', "
        "'{}', '[]', 'answered', 'async', 'question', 'turn', 'k')",
        (agent.id, agent.version),
    )
    conn.execute(
        "INSERT INTO approval_answers (request_id, received_at, decision, via, "
        "outcome) VALUES ('q1', 't', 'answer', 'api', 'applied')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO approval_answers (request_id, received_at, decision, "
            "via, outcome) VALUES ('nope', 't', 'answer', 'api', 'applied')"
        )


def test_one_pending_row_per_key(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, REMOVE_APPROVALS))
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    sql = (
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
        "agent_version, tool, summary, request, approvers, status, mode, "
        "dedupe_key) VALUES (?, 't', 't', ?, ?, 't', 's', '{}', '[]', ?, "
        "'async', 'k')"
    )
    conn.execute(sql, ("a", agent.id, agent.version, "pending"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql, ("b", agent.id, agent.version, "pending"))
    conn.execute(sql, ("c", agent.id, agent.version, "rejected"))
