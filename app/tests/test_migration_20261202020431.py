"""Migration 20261202020431: the write history of managed outputs (TASK-111).

The test builds a database at the migration before it. The database holds
shadow output writes in ``code_shadow_writes`` for an output that exists,
for an output that the agent removed, and for a deleted agent. Then it
applies the migration and checks the backfill of ``output_writes``: only
the rows of outputs that exist and of agents that are not deleted, only the
newest rows up to the bound for each output, and in the order of
``code_shadow_writes``.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.outputs import history
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

VERSION = 20261202020431
BOUND = history.MAX_ROWS_PER_OUTPUT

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


def _output(conn: sqlite3.Connection, agent_id: str, key: str) -> None:
    conn.execute(
        "INSERT INTO managed_outputs (id, agent_id, key, spec, created_at,"
        " updated_at) VALUES (?, ?, ?, '{}', 't', 't')",
        (f"{agent_id}-{key}", agent_id, key),
    )


def _shadow(
    conn: sqlite3.Connection, agent_id: str, key: str, n: int, kind: str = "output"
) -> None:
    conn.execute(
        "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
        " kind, tool, target, arguments, value) VALUES (?, ?, ?, ?, ?, ?, '{}', ?)",
        (
            agent_id,
            f"inv-{n}",
            f"2026-12-01T00:00:{n % 60:02d}+00:00",
            kind,
            "output.set" if kind == "output" else "ha.call_service",
            key,
            json.dumps(n),
        ),
    )


def test_the_backfill_copies_only_the_newest_rows_of_outputs_that_exist(
    tmp_path: Path,
) -> None:
    conn = _db_before(tmp_path / "db.sqlite")
    agent = _agent(conn, "Coder")
    gone = _agent(conn, "Gone")
    with conn:
        _output(conn, agent, "flow")
        _output(conn, agent, "room")
        _output(conn, gone, "flow")
        # Interleaved rows of the two outputs, more than the bound for
        # "flow". "removed" is no longer an output of the agent.
        for n in range(BOUND + 50):
            _shadow(conn, agent, "flow", n)
            if n % 500 == 0:
                _shadow(conn, agent, "room", n)
                _shadow(conn, agent, "removed", n)
                _shadow(conn, gone, "flow", n)
                _shadow(conn, agent, "light.kitchen", n, kind="ha_write")
        conn.execute(
            "UPDATE agents SET deleted_at = 't', enabled = 0 WHERE id = ?", (gone,)
        )
    migrate(conn, default_source())

    rows = conn.execute(
        "SELECT agent_id, key, invocation_id, value, shadow, changed"
        " FROM output_writes ORDER BY id"
    ).fetchall()
    # No row of a deleted agent, of a removed output or of another kind.
    assert {(r[0], r[1]) for r in rows} == {(agent, "flow"), (agent, "room")}
    assert all(r[4] == 1 and r[5] == 1 for r in rows)
    # The bound: only the newest rows of "flow".
    flow = [json.loads(r[3]) for r in rows if r[1] == "flow"]
    assert flow == list(range(50, BOUND + 50))
    # "room" is under the bound and keeps each row.
    room = [json.loads(r[3]) for r in rows if r[1] == "room"]
    assert room == [0, 500, 1000, 1500, 2000]
    # The order of code_shadow_writes: the invocations of "room" stay
    # between the rows of "flow".
    ordered = [r[2] for r in rows]
    assert ordered.index("inv-1500") < ordered.index("inv-1501")
    assert ordered[ordered.index("inv-2000") - 1] == "inv-1999"
    # The history API reads the rows newest first.
    page = history.page(conn, agent, "flow", shadow=True, limit=1)
    assert [w.value for w in page] == [BOUND + 49]
