"""The migration that drops the tables of the knowledge stores (TASK-255.5),
and its revert file.

The test builds a database at the version before the migration, with a store
that holds a file, a passage and a vector, and with a machine agent.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from helpers.migrations import DROP_KNOWLEDGE, before

REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert"
    / f"{DROP_KNOWLEDGE}_drop_knowledge.sql"
)
DROPPED = {
    "knowledge_document_sections",
    "knowledge_item_versions",
    "knowledge_items",
    "knowledge_settings",
    "knowledge_stores",
    "search_embeddings",
    "search_fts",
    "search_passages",
}
BOX = "b" * 32
STORE = "a" * 32


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def _schema(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
    ).fetchall()
    return {(str(row[0]), str(row[1])) for row in rows}


def _old(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, DROP_KNOWLEDGE))
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
        " kind) VALUES (?, 'Box', 1, 't', 't', 'machine')",
        (BOX,),
    )
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change,"
        " created_at) VALUES (?, 1, ?, 'create', 't')",
        (BOX, json.dumps({"name": "Box", "kind": "machine"})),
    )
    conn.execute(
        "INSERT INTO knowledge_stores (id, name, private, owner_agent_id,"
        " created_at, agent_kind) VALUES (?, 'notes', 1, ?, 't', 'code')",
        (STORE, BOX),
    )
    conn.execute(
        "INSERT INTO knowledge_items (id, store_id, path, kind, version, content,"
        " size, created_at, updated_at)"
        " VALUES (1, ?, 'main.md', 'file', 1, 'text', 4, 't', 't')",
        (STORE,),
    )
    conn.execute(
        "INSERT INTO knowledge_item_versions (store_id, path, version, kind,"
        " change, content, created_at)"
        " VALUES (?, 'main.md', 1, 'file', 'create', 'text', 't')",
        (STORE,),
    )
    conn.execute("INSERT INTO knowledge_document_sections VALUES (1, 0, NULL, 1, 'x')")
    conn.execute(
        "INSERT INTO search_passages (collection, store_id, source_id, text,"
        " content_hash) VALUES ('knowledge', ?, '1', 'text', 'hash')",
        (STORE,),
    )
    conn.execute("INSERT INTO search_embeddings VALUES ('hash', 'm', 1, x'00', 't')")
    conn.execute("INSERT INTO knowledge_settings VALUES ('embedding:code', '{}')")
    return conn


def test_the_migration_drops_the_tables_of_the_stores(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    old = _tables(conn)
    assert old >= DROPPED
    # A later migration can drop other tables.
    assert migrate(conn, before(tmp_path / "only", DROP_KNOWLEDGE + 1)) == [
        DROP_KNOWLEDGE
    ]
    # The full-text index has shadow tables. They go with it.
    gone = old - _tables(conn)
    assert {t for t in gone if not t.startswith("search_fts_")} == DROPPED
    # No view, trigger or index that stays names a dropped table.
    for name, sql in _schema(conn):
        assert not [t for t in DROPPED if t in sql.split()], name
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert [r[0] for r in conn.execute("SELECT id FROM agents")] == [BOX]


def test_the_revert_gives_the_old_schema_back(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    old_schema = _schema(conn)
    # The next migrations have their own revert files and tests.
    only = before(tmp_path / "only", DROP_KNOWLEDGE + 1)
    assert migrate(conn, only) == [DROP_KNOWLEDGE]
    conn.executescript(REVERT.read_text())
    assert _schema(conn) == old_schema
    # The rows of the dropped tables do not come back.
    for table in sorted(DROPPED):
        count = conn.execute(f"SELECT COUNT(*) FROM {table}")  # noqa: S608
        assert count.fetchone()[0] == 0
    # The triggers keep the full-text index in step again.
    conn.execute(
        "INSERT INTO search_passages (collection, source_id, text, content_hash)"
        " VALUES ('history', '1', 'boiler', 'hash')"
    )
    found = conn.execute("SELECT rowid FROM search_fts WHERE search_fts MATCH 'boiler'")
    assert len(found.fetchall()) == 1
    assert migrate(conn, only) == [DROP_KNOWLEDGE]


@pytest.mark.parametrize("version", [500, DROP_KNOWLEDGE])
def test_the_upgrade_needs_no_extension(
    tmp_path: Path, version: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database of any earlier version upgrades without sqlite-vec."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, version))
    monkeypatch.setitem(__import__("sys").modules, "sqlite_vec", None)
    assert DROP_KNOWLEDGE in migrate(conn)
    assert _tables(conn) & DROPPED == set()
