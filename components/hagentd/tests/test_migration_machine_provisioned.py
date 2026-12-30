"""TASK-293.20: the agents that have or had a machine.

An older database has other traces of a machine. An agent with none of them is new.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from hagent_app.machine.evidence import TABLES, note_machine, with_machine
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before
from test_migration_machine_versions import DEFINITION, NOW

VERSION = 20261230191945
ROWS = {
    "machine_versions": (
        "(agent_id, snapshot, reason, created_at) VALUES (?1, 's', 'agent', ?2)"
    ),
    "machine_reverts": (
        "(agent_id, version, broken, mount_broken, started_at, installation_id)"
        " VALUES (?1, 'a', 'b', 0, ?2, 'x')"
    ),
    "machine_state_marks": (
        "(agent_id, running, oom_kills, seen_at, crashed) VALUES (?1, 1, 0, ?2, 0)"
    ),
    "machine_states": (
        "(agent_id, kind, cause, reason, at) VALUES (?1, 'start', 'app', 'x', ?2)"
    ),
}


@pytest.mark.parametrize("table", ROWS)
def test_each_old_trace_of_a_machine_counts(tmp_path: Path, table: str) -> None:
    assert {*ROWS, "machine_provisioned"} == set(TABLES)
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    had = old_agent(conn, DEFINITION)
    new = old_agent(conn, DEFINITION | {"name": "New"})
    conn.execute(f"INSERT INTO {table} {ROWS[table]}", (had.id, NOW))
    # Also in a copy of a database with no such table.
    assert with_machine(conn) == {had.id}

    assert VERSION in migrate(conn, default_source())

    rows = conn.execute("SELECT agent_id FROM machine_provisioned").fetchall()
    assert [r["agent_id"] for r in rows] == [had.id]
    note_machine(conn, had.id)
    note_machine(conn, "nobody")
    assert with_machine(conn) == {had.id}
    note_machine(conn, new.id)
    assert with_machine(conn) == {had.id, new.id}
    conn.close()
