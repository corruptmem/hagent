"""Migration 1370: the carried reasoning columns (task-60).

The test builds a database at migration 1360 with history entries of each
kind. Then it applies migration 1370 and checks that the rows stay, that
the new column is NULL for each old row, and that a new row can set it.
It also checks that each old epoch gets ``replays_off`` 0.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.migrations import DROP_PIPELINE
from helpers.migrations import before as migrations_before

NOW = "2026-11-26T00:00:00+00:00"
A = "a" * 32
KINDS = ("summary", "turn", "update", "message")


def _db_at_1360(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1360:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT agent_id, seq, epoch, created_at, kind, turn_id, source,"
            " conversation_id, text FROM history_entries ORDER BY seq"
        )
    ]


def test_old_rows_stay_and_get_no_reasoning(tmp_path: Path) -> None:
    conn = _db_at_1360(tmp_path)
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at)"
        " VALUES (?, 'Agent', 1, ?, ?)",
        (A, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO history_epochs (agent_id, epoch, created_at, reasons,"
        " agent_version, instructions_sha256, fingerprint, parts, base, state)"
        " VALUES (?, 1, ?, '[\"first\"]', 1, 'x', 'y', '{}', 'base', '{}')",
        (A, NOW),
    )
    for seq, kind in enumerate(KINDS, start=1):
        conn.execute(
            "INSERT INTO history_entries (agent_id, seq, epoch, created_at,"
            " kind, turn_id, source, conversation_id, text)"
            " VALUES (?, ?, 1, ?, ?, 't', 'invoke', NULL, ?)",
            (A, seq, NOW, kind, f"entry {seq}"),
        )
    before = _rows(conn)
    migrate(conn, migrations_before(tmp_path, DROP_PIPELINE))
    assert _rows(conn) == before
    nulls = conn.execute(
        "SELECT COUNT(*) FROM history_entries WHERE reasoning IS NULL"
    ).fetchone()[0]
    assert nulls == len(KINDS)
    conn.execute(
        "INSERT INTO history_entries (agent_id, seq, epoch, created_at, kind,"
        " text, reasoning) VALUES (?, 9, 1, ?, 'turn', 'entry', '{}')",
        (A, NOW),
    )


def test_old_epochs_send_replays(tmp_path: Path) -> None:
    """``history_epochs.replays_off`` is 0 for each epoch before 1370."""
    conn = _db_at_1360(tmp_path)
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at)"
        " VALUES (?, 'Agent', 1, ?, ?)",
        (A, NOW, NOW),
    )
    for epoch in (1, 2):
        conn.execute(
            "INSERT INTO history_epochs (agent_id, epoch, created_at, reasons,"
            " agent_version, instructions_sha256, fingerprint, parts, base, state)"
            " VALUES (?, ?, ?, '[\"first\"]', 1, 'x', 'y', '{}', 'base', '{}')",
            (A, epoch, NOW),
        )
    migrate(conn, migrations_before(tmp_path, DROP_PIPELINE))
    flags = [
        r[0]
        for r in conn.execute(
            "SELECT replays_off FROM history_epochs ORDER BY epoch"
        ).fetchall()
    ]
    assert flags == [0, 0]
    conn.execute("UPDATE history_epochs SET replays_off = 1 WHERE epoch = 2")
