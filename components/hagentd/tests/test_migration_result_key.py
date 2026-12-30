"""Migration ``*_invocation_result_key.sql``: the question of an invocation
(TASK-293.4). It adds two columns and an index: the rows, the other columns and the
other indexes stay. A stored result still answers a question with the same schema."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hagent_app.router import InvocationRequest
from hagent_app.router import store as router_store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

(NAME,) = [
    f.name
    for f in default_source().iterdir()
    if f.name.endswith("_invocation_result_key.sql")
]
DEFINITION = {
    "kind": "machine",
    "name": "Box",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}
SCHEMA = {
    "type": "object",
    "description": 'K\u00fcche "warm" \n \u2603',
    "properties": {"t": {"type": "number", "minimum": 0.10, "maximum": 1e30}},
}


def _indexes(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index'"
        " AND tbl_name = 'invocations'"
    )
    return {(r[0], r[1]) for r in rows}


def test_the_migration_keeps_the_rows_and_the_answers(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, int(NAME.split("_")[0])))
    agent = old_agent(conn, DEFINITION).id
    requests: dict[str, dict[str, Any]] = {
        "plain": {"source": "invoke"},
        "schema": {"source": "ai_task", "result_schema": SCHEMA},
    }
    for ident, fields in requests.items():
        request = InvocationRequest(agent, **fields)
        conn.execute(
            "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
            " dry_run, request, created_at, finished_at, status, result)"
            " VALUES (?, ?, ?, ?, ?, 0, ?, 'x', 'y', 'ok', ?)",
            (
                ident,
                agent,
                agent,
                request.source,
                request.source_key,
                request.to_json(),
                json.dumps(ident),
            ),
        )
    conn.commit()
    old = [dict(r) for r in conn.execute("SELECT * FROM invocations ORDER BY id")]
    indexes = _indexes(conn)
    migrate(conn)
    new = [dict(r) for r in conn.execute("SELECT * FROM invocations ORDER BY id")]
    assert [{k: r[k] for k in old[0]} for r in new] == old
    assert indexes < _indexes(conn)

    def last(**fields: Any) -> tuple[bool, Any]:
        return router_store.last_result(conn, InvocationRequest(agent, **fields))

    assert last(source="invoke") == (True, "plain")
    assert last(source="ai_task", result_schema=SCHEMA) == (True, "schema")
    assert last(source="ai_task") == (False, None)
    assert last(source="invoke", result_key="k") == (False, None)
