"""Did an agent ever have a machine (TASK-293.20)?

An agent whose machine is missing is new only when nothing in the database says that
it had one. Else its files are lost or are somewhere else, and an empty machine must
not take their place with no word. The export asks this for the running app and for
its copy of the database, and the restore asks it again.

``machine_provisioned`` has a row from before the first start of each machine. An
older database can have only one of the other traces. This module imports nothing of
the app, because the export runs with no machine harness.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

# Each table has the column ``agent_id``, and gets a row only for an agent that has a
# machine.
TABLES = (
    "machine_provisioned",
    "machine_versions",
    "machine_reverts",
    "machine_state_marks",
    "machine_states",
)


def with_machine(conn: sqlite3.Connection) -> set[str]:
    """The agents that have or had a machine. ``conn`` can be a copy of a database
    with fewer tables."""
    there = {
        name
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    found: set[str] = set()
    for table in TABLES:
        if table in there:
            rows = conn.execute(f"SELECT DISTINCT agent_id FROM {table}")  # noqa: S608 - a constant
            found |= {str(agent_id) for (agent_id,) in rows}
    return found


def note_machine(conn: sqlite3.Connection, agent_id: str) -> None:
    """The agent has a machine now. The row goes with the agent."""
    query = "SELECT 1 FROM machine_provisioned WHERE agent_id = ?"
    if conn.execute(query, (agent_id,)).fetchone() is not None:
        return  # no write: a start must also work with a full disk
    conn.execute(
        "INSERT OR IGNORE INTO machine_provisioned (agent_id, created_at)"
        " SELECT id, ? FROM agents WHERE id = ? AND deleted_at IS NULL",
        (datetime.now(UTC).isoformat(), agent_id),
    )
