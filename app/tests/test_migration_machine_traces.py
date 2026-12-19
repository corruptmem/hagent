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
LATER = "2026-12-10T01:00:00.000000+00:00"
DEFINITION = {
    "kind": "machine",
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def _table(conn: sqlite3.Connection, name: str) -> tuple[int, list[str]]:
    """The root page and the columns of a table. A rebuild changes the root
    page, and an older release reads the columns in their order."""
    root = conn.execute(
        "SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()[0]
    columns = [r["name"] for r in conn.execute(f"PRAGMA table_info({name})")]
    return int(root), columns


def _message(conn: sqlite3.Connection, agent_id: str, trace: str, at: str) -> None:
    ident = conn.execute("SELECT COUNT(*) FROM code_chat_posts").fetchone()[0]
    conn.execute(
        "INSERT INTO code_chat_posts (id, agent_id, origin, text, created_at)"
        " VALUES (?, ?, 'code', 'x', ?)",
        (f"m{ident}", agent_id, at),
    )
    conn.execute(
        "INSERT INTO machine_messages (id, agent_id, kind, state, started_by,"
        " trace_id, span_id, created_at, updated_at)"
        " VALUES (?, ?, 'text', 'final', 'agent', ?, 's', ?, ?)",
        (f"m{ident}", agent_id, trace, at, at),
    )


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
    for trace, at in (("t", LATER), ("own", NOW), ("own", LATER)):
        _message(conn, agent.id, trace, at)
    old_tables = {n: _table(conn, n) for n in ("tool_audit", "provider_calls")}

    assert VERSION in migrate(conn, default_source())
    for name, (root, columns) in old_tables.items():
        # The migration writes no row of a large old table.
        # (A later migration can add more columns.)
        new = [*columns, "trace_id", "span_id"]
        found_root, found = _table(conn, name)
        assert (found_root, found[: len(new)]) == (root, new)
    # The messages with a trace get a row too. The item keeps its trace.
    traces = conn.execute(
        "SELECT trace_id, item_id, first_at, last_at, app_records"
        " FROM machine_traces ORDER BY trace_id"
    ).fetchall()
    assert [tuple(t) for t in traces] == [
        ("own", None, NOW, LATER, 1),
        ("t", 1, NOW, LATER, 1),
    ]
    conn.execute("DELETE FROM machine_traces WHERE trace_id = 'own'")
    row = conn.execute("SELECT * FROM machine_traces").fetchone()
    assert (row["agent_id"], row["trace_id"], row["item_id"]) == (agent.id, "t", 1)
    assert (row["first_at"], row["app_records"], row["spans"]) == (NOW, 1, 0)
    old = conn.execute("SELECT status, trace_id, span_id FROM tool_audit").fetchone()
    assert tuple(old) == ("ok", None, None)

    # The triggers count the spans and the bytes; the references of a span
    # go with it.
    conn.execute(
        "INSERT INTO machine_spans (trace, agent_id, span_id, name, type, kind,"
        " status, status_message, start_ns, data, refs, bytes)"
        " VALUES (?, ?, 'a', 'x', 'span', 'internal', 'ok', '', 1, '{}', 1, 10)",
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
