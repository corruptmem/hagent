"""Migration 20261202132101: the per-agent number of each turn (TASK-119).

The test builds a database at the migration before it, with the turns of
two code agents. Their turn IDs interleave. Then it applies the migration
and checks that each agent counts its own turns 1, 2, 3 in the order of the
turn IDs, and that the next turn of the wake service gets the next number.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.agents import store
from hagent_app.code import wake_store
from hagent_app.code.wakes import Wake
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

VERSION = 20261202132101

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


def _agent(conn: sqlite3.Connection, name: str) -> str:
    definition = store.parse_definition(json.dumps({**DEFINITION, "name": name}))
    return old_agent(conn, definition).id


def _turn(conn: sqlite3.Connection, agent_id: str) -> int:
    cur = conn.execute(
        "INSERT INTO code_turns (agent_id, started_at, reasons, wake, status) "
        "VALUES (?, 't', '[]', '{}', 'ok')",
        (agent_id,),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def _numbers(conn: sqlite3.Connection, agent_id: str) -> list[tuple[int, int]]:
    rows = conn.execute(
        "SELECT id, number FROM code_turns WHERE agent_id = ? ORDER BY id",
        (agent_id,),
    ).fetchall()
    return [(int(r[0]), int(r[1])) for r in rows]


def test_each_agent_counts_its_own_turns(tmp_path: Path) -> None:
    conn = _db_before(tmp_path / "db.sqlite")
    one = _agent(conn, "One")
    two = _agent(conn, "Two")
    order = [one, two, two, one, two, one]
    ids = [_turn(conn, agent) for agent in order]
    conn.commit()
    migrate(conn, default_source())
    assert _numbers(conn, one) == [(ids[0], 1), (ids[3], 2), (ids[5], 3)]
    assert _numbers(conn, two) == [(ids[1], 1), (ids[2], 2), (ids[4], 3)]
    # The wake service gives the next turn the next number of its agent.
    new = wake_store.start_turn(conn, two, "t", Wake())
    assert _numbers(conn, two)[-1] == (new, 4)
    first = wake_store.start_turn(conn, _agent(conn, "Three"), "t", Wake())
    assert (
        conn.execute("SELECT number FROM code_turns WHERE id = ?", (first,)).fetchone()[
            0
        ]
        == 1
    )
    # A number is unique within its agent.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE code_turns SET number = 1 WHERE id = ?", (ids[3],))
