"""Migration 1360: the status ``coalesced`` and ``coalesced_into`` (task-57).

The test builds a database at migration 1350 (the schema of the live
installation) with invocation rows of every status and every column set.
Then it applies migration 1360 and checks that the rows, the rowids (the
queue order) and the indexes stay, and that the new status is allowed.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source

NOW = "2026-11-24T00:00:00+00:00"
A = "a" * 32
STATUSES = ("queued", "running", "ok", "fallback", "error", "cancelled")
INDEXES = {
    "invocations_status",
    "invocations_agent",
    "invocations_last_result",
    "invocations_created",
    "invocations_parent",
}


def _db_at_1350(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1350:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT rowid, id, agent_id, queue_key, source, source_key,"
            " conversation_id, dry_run, request, created_at, started_at,"
            " finished_at, status, path, fallback_reason, error_code, error,"
            " result, agent_version, rule_id, rule_version, turn_id, cost_pusd,"
            " rule_detail, pipeline_version, handler_chain, parent_invocation_id"
            " FROM invocations ORDER BY rowid"
        )
    ]


@pytest.fixture
def migrated(tmp_path: Path) -> tuple[sqlite3.Connection, list[tuple[object, ...]]]:
    conn = _db_at_1350(tmp_path)
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at)"
        " VALUES (?, 'Agent', 1, ?, ?)",
        (A, NOW, NOW),
    )
    # Rowids with gaps, so that the test sees that the copy keeps them.
    for n, status in enumerate(STATUSES):
        conn.execute(
            "INSERT INTO invocations (rowid, id, agent_id, queue_key, source,"
            " source_key, conversation_id, dry_run, request, created_at,"
            " started_at, finished_at, status, path, fallback_reason,"
            " error_code, error, result, agent_version, rule_id, rule_version,"
            " turn_id, cost_pusd, rule_detail, pipeline_version, handler_chain,"
            " parent_invocation_id)"
            " VALUES (?, ?, ?, ?, 'event', 'event', 'c', ?, '{}', ?, ?, ?, ?,"
            " 'agent_turn', 'budget', 'code', 'error', '1', 3, 'rule', 2,"
            " 'turn', ?, 'detail', 4, '[]', 'parent')",
            (10 * (n + 1), f"{n:032x}", A, A, n % 2, NOW, NOW, NOW, status, n),
        )
    before = _rows(conn)
    migrate(conn, default_source())
    return conn, before


def test_rows_rowids_and_indexes_stay(
    migrated: tuple[sqlite3.Connection, list[tuple[object, ...]]],
) -> None:
    conn, before = migrated
    assert _rows(conn) == before
    names = {r[1] for r in conn.execute("PRAGMA index_list(invocations)")}
    assert names >= INDEXES | {"invocations_coalesced"}
    nulls = conn.execute(
        "SELECT COUNT(*) FROM invocations WHERE coalesced_into IS NULL"
    ).fetchone()[0]
    assert nulls == len(STATUSES)


def test_coalesced_status_is_allowed(
    migrated: tuple[sqlite3.Connection, list[tuple[object, ...]]],
) -> None:
    conn, _ = migrated
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, status, coalesced_into)"
        " VALUES (?, ?, ?, 'event', 'event', 0, '{}', ?, 'coalesced', ?)",
        ("f" * 32, A, A, NOW, "0" * 32),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO invocations (id, agent_id, queue_key, source,"
            " source_key, dry_run, request, created_at, status)"
            " VALUES (?, ?, ?, 'event', 'event', 0, '{}', ?, 'merged')",
            ("e" * 32, A, A, NOW),
        )
