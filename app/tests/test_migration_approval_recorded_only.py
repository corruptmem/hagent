"""The migration that marks a recorded approval request (TASK-147), and its
revert file.

The older release acts on a recorded request as on a live request. The
revert file must close each open recorded request before that release
starts, and must leave a schema that the migration can upgrade again.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from helpers.agents import definition, old_agent
from helpers.migrations import REMOVE_APPROVALS, before

MIGRATION = "20261204160511_approval_recorded_only.sql"
VERSION = int(MIGRATION.split("_", 1)[0])
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261204160511_approval_recorded_only.sql"
)

# id, status, mode, recorded, delivered_at, dedupe_key
ROWS = [
    ("pending_recorded", "pending", "async", 1, None, "k"),
    ("pending_live", "pending", "async", 0, None, "k"),
    ("pending_recorded_wait", "pending", "wait", 1, None, None),
    ("accepted_recorded", "accepted", "async", 1, None, None),
    ("accepted_recorded_delivered", "accepted", "async", 1, "t", None),
    ("accepted_recorded_wait", "accepted", "wait", 1, None, None),
    ("accepted_live", "accepted", "async", 0, None, None),
]


def _insert(
    conn: sqlite3.Connection, agent: tuple[str, int], row: tuple[object, ...]
) -> None:
    conn.execute(
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
        "agent_version, tool, summary, request, approvers, status, mode, "
        "recorded, delivered_at, dedupe_key) VALUES "
        "(?, 't', 't', ?, ?, 'ha.call_service', 's', '{}', '[]', ?, ?, ?, ?, ?)",
        (row[0], *agent, *row[1:]),
    )


def _columns(conn: sqlite3.Connection) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(approval_requests)")}


def _db(tmp_path: Path) -> tuple[sqlite3.Connection, tuple[str, int]]:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, REMOVE_APPROVALS))
    # The store reads the agents.kind column of a later schema
    # (TASK-255.3), so the test writes the agent with plain SQL.
    agent = old_agent(conn, store.parse_definition(json.dumps(definition(kind="code"))))
    key = (agent.id, 1)
    for row in ROWS:
        _insert(conn, key, row)
    conn.commit()
    return conn, key


def test_the_revert_closes_open_recorded_requests(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    conn.executescript(REVERT.read_text())

    rows = {
        r[0]: (r[1], r[2] is not None, r[3])
        for r in conn.execute(
            "SELECT id, status, finished_at, reason FROM approval_requests"
        )
    }
    reason = "the app went back to an older release"
    # Each open recorded request is terminal, so the older release never
    # runs it.
    assert rows["pending_recorded"] == ("failed", True, reason)
    assert rows["pending_recorded_wait"] == ("failed", True, reason)
    assert rows["accepted_recorded"] == ("failed", True, reason)
    # A finished recorded request and each live request stay as they are.
    assert rows["accepted_recorded_delivered"] == ("accepted", False, None)
    assert rows["accepted_recorded_wait"] == ("accepted", False, None)
    assert rows["accepted_live"] == ("accepted", False, None)
    assert rows["pending_live"] == ("pending", False, None)

    # The schema is the schema of the older release.
    assert "recorded" not in _columns(conn)
    applied = conn.execute(
        "SELECT count(*) FROM schema_migrations WHERE version = ?", (VERSION,)
    ).fetchone()[0]
    assert applied == 0
    # The old unique key holds again: one pending request for each key.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
            "agent_version, tool, summary, request, approvers, status, mode, "
            "dedupe_key) VALUES ('again', 't', 't', ?, ?, 'ha.call_service', "
            "'s', '{}', '[]', 'pending', 'async', 'k')",
            agent,
        )


def test_the_migration_runs_again_after_the_revert(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    conn.executescript(REVERT.read_text())
    migrate(conn, before(tmp_path, REMOVE_APPROVALS))

    assert "recorded" in _columns(conn)
    applied = conn.execute(
        "SELECT count(*) FROM schema_migrations WHERE version = ?", (VERSION,)
    ).fetchone()[0]
    assert applied == 1
    # The rows of the older release are live requests.
    assert (
        conn.execute(
            "SELECT count(*) FROM approval_requests WHERE recorded = 1"
        ).fetchone()[0]
        == 0
    )
    # The new key again lets a recorded and a live request of the same call
    # be pending together.
    _insert(conn, agent, ("again", "pending", "async", 1, None, "k"))
    pending = conn.execute(
        "SELECT id, recorded FROM approval_requests "
        "WHERE dedupe_key = 'k' AND status = 'pending' ORDER BY id"
    ).fetchall()
    assert [tuple(s) for s in pending] == [("again", 1), ("pending_live", 0)]
