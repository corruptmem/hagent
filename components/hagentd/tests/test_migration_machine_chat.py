"""Migration 20261209092108: the machine chat tables and the path flag.

The test builds a database at the migration before it, with one finished
invocation. Then it applies the migration and checks that the row stays
as it was, that the migration adds only the flag column ``machine_path``
to ``invocations`` (no rebuild: the CHECK of ``path`` and the root page
stay), and that the router writes and reads the path ``machine``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.router import store as router_store
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

VERSION = 20261209092108
DEFINITION = {
    "kind": "machine",
    "name": "Box",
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


def _table(conn: sqlite3.Connection, column: str) -> str | int:
    row = conn.execute(
        f"SELECT {column} FROM sqlite_master WHERE type = 'table'"  # noqa: S608 - fixed names
        " AND name = 'invocations'"
    ).fetchone()
    return row[0]  # type: ignore[no-any-return]


def _finish(
    conn: sqlite3.Connection, agent_id: str, ident: str, path: str | None
) -> None:
    request = InvocationRequest(agent_id, "invoke", text="go")
    result = InvocationResult(ident, agent_id, "ok", path=path)  # type: ignore[arg-type]
    router_store.insert_finished(conn, request, result)


async def test_the_migration_adds_only_a_flag_column(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    conn = _db_before(path)
    agent = old_agent(conn, DEFINITION)
    # Before the migration, finish() of this release cannot run: write the
    # row as the old release did.
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, status, path) VALUES ('old', ?, 'q',"
        " 'invoke', 'invoke', 0, '{}', '2026-12-09T00:00:00+00:00', 'ok',"
        " 'agent_turn')",
        (agent.id,),
    )
    before_rows = conn.execute("SELECT * FROM invocations").fetchall()
    columns = list(before_rows[0].keys())
    before = [tuple(r) for r in before_rows]
    before_schema = str(_table(conn, "sql"))
    before_root = _table(conn, "rootpage")

    assert VERSION in migrate(conn, default_source())

    rows = conn.execute("SELECT * FROM invocations").fetchall()
    # Later migrations add the others (``test_migration_invocation_arrival.py``).
    assert list(rows[0].keys()) == [
        *columns,
        "machine_path",
        "arrival",
        "caller_waits",
        "deadline",
        "result_key",
        "result_schema",
    ]
    assert [tuple(r)[: len(columns)] for r in rows] == before
    assert [r["machine_path"] for r in rows] == [0]
    after_schema = str(_table(conn, "sql"))
    assert "'conversation'" in before_schema
    assert "'machine'" not in after_schema
    assert after_schema.startswith(before_schema.removesuffix(") STRICT").rstrip())
    assert _table(conn, "rootpage") == before_root
    # The CHECK still refuses the value.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE invocations SET path = 'machine'")
    # TASK-210.16 drops machine_runs again.
    for table in ("machine_ports", "machine_origins"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0  # noqa: S608
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()

    db = await Database.open(path)
    try:

        def work(c: sqlite3.Connection) -> list[tuple[str, str | None, int]]:
            _finish(c, agent.id, "m1", "machine")
            _finish(c, agent.id, "t1", "agent_turn")
            return [
                (r["id"], r["path"], r["machine_path"])
                for r in c.execute("SELECT * FROM invocations ORDER BY id")
            ]

        assert await db.run(work) == [
            ("m1", "agent_turn", 1),
            ("old", "agent_turn", 0),
            ("t1", "agent_turn", 0),
        ]
        read = await db.run(
            lambda c: [router_store.get(c, i) for i in ("m1", "old", "t1")]
        )
        assert [r["path"] for r in read if r is not None] == [
            "machine",
            "agent_turn",
            "agent_turn",
        ]
        machine = await db.run(
            lambda c: c.execute(
                "SELECT id FROM invocations WHERE "  # noqa: S608 - fixed clause
                + router_store.path_filter()
                + " ORDER BY id",
                ("machine", "machine"),
            ).fetchall()
        )
        assert [r[0] for r in machine] == ["m1"]
        turns = await db.run(
            lambda c: c.execute(
                "SELECT id FROM invocations WHERE "  # noqa: S608 - fixed clause
                + router_store.path_filter()
                + " ORDER BY id",
                ("agent_turn", "agent_turn"),
            ).fetchall()
        )
        assert [r[0] for r in turns] == ["old", "t1"]
    finally:
        await db.close()
