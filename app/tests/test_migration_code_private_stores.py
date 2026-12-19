"""Migration 20261209104247 (TASK-98): it removes each private store that a
code agent still owns.

The test builds a database at the migration before it. It holds a code
agent with a private store from before TASK-66.17 (with an item, and
attached in two versions), a '<agent>_notes' store that the old start-up
step kept, a pipeline agent with its private store, and a second pipeline
agent that attached the private store of the code agent. Then it applies
the migration and checks that only the private store of the code agent
goes, and that no version of any agent still attaches it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import OldAgent, definition, old_agent

VERSION = 20261209104247
MIGRATION = "20261209104247_code_private_stores.sql"
NOW = "2026-12-01T00:00:00+00:00"


def _db_before(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _add_store(
    conn: sqlite3.Connection,
    store_id: str,
    name: str,
    *,
    owner: str | None,
    private: int,
) -> None:
    conn.execute(
        "INSERT INTO knowledge_stores (id, name, description, owner_agent_id, "
        "private, created_at) VALUES (?, ?, '', ?, ?, ?)",
        (store_id, name, owner, private, NOW),
    )
    conn.execute(
        "INSERT INTO knowledge_items (store_id, path, kind, version, content, "
        "size, created_at, updated_at) VALUES (?, 'm.md', 'file', 1, 'x', 1, ?, ?)",
        (store_id, NOW, NOW),
    )


def _agent(conn: sqlite3.Connection, name: str, kind: str = "pipeline") -> OldAgent:
    """An agent of ``kind``. TASK-255.3 removed the pipeline harness, so a
    pipeline agent is a code definition with the kind removed with SQL, as
    the old release stored it, and the kind column set to match."""
    data = definition(name=name, kind="code")
    agent = old_agent(conn, store.parse_definition(json.dumps(data)))
    if kind == "pipeline":
        conn.execute(
            "UPDATE agent_versions SET definition = json_remove(definition, "
            "'$.kind') WHERE agent_id = ?",
            (agent.id,),
        )
        conn.execute("UPDATE agents SET kind = 'pipeline' WHERE id = ?", (agent.id,))
    return agent


def _own_store(
    conn: sqlite3.Connection, agent_id: str, store_id: str, name: str
) -> None:
    """The private store of a pipeline agent, attached in version 1."""
    _add_store(conn, store_id, name, owner=agent_id, private=1)
    conn.execute(
        "UPDATE agent_versions SET definition = "
        "json_set(definition, '$.knowledge', json(?)) WHERE agent_id = ?",
        (
            json.dumps(
                [{"store_id": store_id, "access": "read_write", "inject_main": True}]
            ),
            agent_id,
        ),
    )


def _mark_applied(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
        (VERSION, "code_private_stores", NOW),
    )


def _attach(conn: sqlite3.Connection, agent_id: str, *store_ids: str) -> None:
    """Attach the stores in a new version 2 of the agent, after the
    attachments of version 1."""
    old = json.loads(
        conn.execute(
            "SELECT definition FROM agent_versions WHERE agent_id = ? AND version = 1",
            (agent_id,),
        ).fetchone()[0]
    )
    old["knowledge"] = [
        *old.get("knowledge", []),
        *({"store_id": s, "access": "read_write"} for s in store_ids),
    ]
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change, "
        "created_at) VALUES (?, 2, ?, 'edit', ?)",
        (agent_id, json.dumps(old), NOW),
    )
    conn.execute("UPDATE agents SET current_version = 2 WHERE id = ?", (agent_id,))


def _knowledge(conn: sqlite3.Connection, agent_id: str) -> list[list[str]]:
    """The attached store IDs of each version, oldest first."""
    rows = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ? ORDER BY version",
        (agent_id,),
    ).fetchall()
    return [
        [k["store_id"] for k in json.loads(r[0]).get("knowledge", [])] for r in rows
    ]


def _store_ids(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT id FROM knowledge_stores")}


def test_the_migration_removes_only_private_stores_of_code_agents(
    tmp_path: Path,
) -> None:
    conn = _db_before(tmp_path)
    code = _agent(conn, "Code", kind="code")
    pipeline, pipeline_store = _agent(conn, "Pipe"), "c" * 32
    other, other_store = _agent(conn, "Other"), "d" * 32
    with conn:
        _own_store(conn, pipeline.id, pipeline_store, "pipe_private")
        _own_store(conn, other.id, other_store, "other_private")
        _add_store(conn, "a" * 32, "code_private", owner=code.id, private=1)
        _add_store(conn, "b" * 32, "code_notes", owner=None, private=0)
        _attach(conn, code.id, "a" * 32, "b" * 32, pipeline_store)
        # Nit 98-1: another agent attached the private store of the code
        # agent.
        _attach(conn, other.id, "a" * 32, "b" * 32)
    before = _store_ids(conn)
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _store_ids(conn) == before - {"a" * 32}
    # The foreign keys removed the items of the store.
    [count] = conn.execute(
        "SELECT COUNT(*) FROM knowledge_items WHERE store_id = ?", ("a" * 32,)
    ).fetchone()
    assert count == 0
    # The attachment goes from each version; the other attachments stay.
    assert _knowledge(conn, code.id) == [
        [],
        ["b" * 32, pipeline_store],
    ]
    # The pipeline agent keeps its store and its definition.
    assert _knowledge(conn, pipeline.id) == [[pipeline_store]]
    # The other agent loses the attachment too.
    assert _knowledge(conn, other.id) == [[other_store], [other_store, "b" * 32]]
    # A second run changes nothing.
    snapshot = (_store_ids(conn), _knowledge(conn, code.id))
    conn.executescript((default_source() / MIGRATION).read_text())
    assert (_store_ids(conn), _knowledge(conn, code.id)) == snapshot
    # With the later migrations, the code agent loads, and a save with its
    # current definition passes the store checks. The pipeline agents stay
    # as agents of a removed kind (TASK-255.3).
    _mark_applied(conn)
    migrate(conn)
    assert store.get_agent(conn, code.id).private_store is None
    store.update_agent(conn, code.id, store.get_agent(conn, code.id).definition)


def test_the_migration_changes_nothing_with_no_such_store(tmp_path: Path) -> None:
    """The expected case on a live database: the old start-up step removed
    every private store of a code agent."""
    conn = _db_before(tmp_path)
    code = _agent(conn, "Code", kind="code")
    _own_store(conn, _agent(conn, "P").id, "c" * 32, "p_private")
    dump = list(conn.iterdump())
    conn.executescript((default_source() / MIGRATION).read_text())
    assert list(conn.iterdump()) == dump
    assert _knowledge(conn, code.id) == [[]]
