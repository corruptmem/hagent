"""TASK-210.18: the migration of the machine traces.

It adds the trace tables and the trace context of the model calls and the
audit rows. Old rows keep their values, with no trace. Each inbox item that
exists gets its trace row.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

VERSION = 20261210110031
NOW = "2026-12-10T00:00:00.000000+00:00"
DEFINITION = {
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _usage(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT bytes FROM machine_trace_usage").fetchone()[0])


def test_the_migration_adds_the_traces(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " attempt, trace_id, span_id, data, created_at, updated_at)"
        " VALUES (?, 'wake', 'app', 'x', 'queued', 0, 't', 's', '{}', ?, ?)",
        (agent.id, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, tool, level,"
        " request, decision, status) VALUES (?, ?, 1, 'x', 'read', '{}', 'allowed',"
        " 'ok')",
        (NOW, agent.id),
    )

    assert VERSION in migrate(conn, default_source())
    row = conn.execute("SELECT * FROM machine_traces").fetchone()
    assert (row["agent_id"], row["trace_id"], row["item_id"]) == (agent.id, "t", 1)
    assert (row["first_at"], row["app_records"], row["spans"]) == (NOW, 1, 0)
    old = conn.execute("SELECT status, trace_id, span_id FROM tool_audit").fetchone()
    assert tuple(old) == ("ok", None, None)

    # The triggers count the spans and the bytes; the references of a span
    # go with it.
    conn.execute(
        "INSERT INTO machine_spans (trace, agent_id, span_id, name, kind, status,"
        " start_ns, data, refs, bytes) VALUES (?, ?, 'a', 'x', 'internal', 'ok', 1,"
        " '{}', 1, 10)",
        (row["id"], agent.id),
    )
    conn.execute(
        "INSERT INTO machine_model_messages (agent_id, address, content, bytes)"
        " VALUES (?, 'sha256:0', '{}', 5)",
        (agent.id,),
    )
    conn.execute("INSERT INTO machine_span_refs (span, message) VALUES (1, 1)")
    assert _usage(conn) == 15
    assert conn.execute("SELECT spans FROM machine_traces").fetchone()[0] == 1
    conn.execute("DELETE FROM machine_spans")
    assert conn.execute("SELECT COUNT(*) FROM machine_span_refs").fetchone()[0] == 0
    assert conn.execute("SELECT spans FROM machine_traces").fetchone()[0] == 0
    conn.execute("DELETE FROM machine_model_messages")
    assert _usage(conn) == 0
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
