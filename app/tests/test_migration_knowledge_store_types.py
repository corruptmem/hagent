"""Migration 20261210211643 (TASK-231.6): each agent type has its own
knowledge stores. The tests also run the revert file.

Each test builds a database at the migration before it, with plain SQL.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import MigrationError, default_source
from helpers.agents import definition, old_agent
from helpers.knowledge import knowledge_env

VERSION = 20261210211643
NAME = f"{VERSION}_knowledge_store_types.sql"
REVERT = Path(__file__).resolve().parents[1] / "src/hagent_app/storage/revert" / NAME
NOW = "2026-12-01T00:00:00+00:00"
REFERENCE = "00000000000000000000000000000a01"
REFERENCE_PIPELINE = "00000000000000000000000000000a02"
MODEL = {"provider": "openai", "model": "text-embedding-3-small", "dimensions": 32}
KEY = "openai:text-embedding-3-small:32"


def sid(char: str) -> str:
    return char * 32


class Old:
    """A database of the release before the migration."""

    def __init__(self, tmp_path: Path, name: str = "db.sqlite") -> None:
        early = tmp_path / "early"
        early.mkdir()
        for item in default_source().iterdir():
            if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
                (early / item.name).write_text(item.read_text())
        self.early = early
        self.path = tmp_path / name
        self.conn = connect(self.path)
        migrate(self.conn, early)

    def agent(self, name: str, *stores: str, kind: str = "pipeline") -> str:
        data = definition(name=name, kind=kind)
        found = old_agent(self.conn, store.parse_definition(json.dumps(data)))
        if stores:
            self.attach(found.id, *stores)
        return found.id

    def attach(self, agent_id: str, *stores: str, at: str = NOW) -> None:
        """A new current version that attaches ``stores``."""
        version, raw = self.conn.execute(
            "SELECT version, definition FROM agent_versions WHERE agent_id = ? "
            "ORDER BY version DESC LIMIT 1",
            (agent_id,),
        ).fetchone()
        data = json.loads(raw)
        data["knowledge"] = [
            {"store_id": s, "access": "read_write", "inject_main": False}
            for s in stores
        ]
        self.conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change, "
            "created_at) VALUES (?, ?, ?, 'edit', ?)",
            (agent_id, version + 1, json.dumps(data), at),
        )
        self.conn.execute(
            "UPDATE agents SET current_version = ? WHERE id = ?",
            (version + 1, agent_id),
        )

    def store(
        self, store_id: str, name: str, *, owner: str | None = None, builtin: int = 0
    ) -> None:
        self.conn.execute(
            "INSERT INTO knowledge_stores (id, name, description, owner_agent_id, "
            "private, builtin, created_at) VALUES (?, ?, 'd', ?, ?, ?, ?)",
            (store_id, name, owner, int(owner is not None), builtin, NOW),
        )

    def document(self, store_id: str, path: str, texts: list[str]) -> None:
        """A document with one section and one passage for each text, two
        versions, and a vector for each passage."""
        item = self.conn.execute(
            "INSERT INTO knowledge_items (store_id, path, kind, version, content, "
            "size, media_type, pages, created_at, updated_at) "
            "VALUES (?, ?, 'document', 2, ?, 1, 'text/plain', 1, ?, ?)",
            (store_id, path, "\n".join(texts), NOW, NOW),
        ).lastrowid
        for version in (1, 2):
            self.conn.execute(
                "INSERT INTO knowledge_item_versions (store_id, path, version, "
                "kind, change, created_at) VALUES (?, ?, ?, 'document', 'upload', ?)",
                (store_id, path, version, NOW),
            )
        self.conn.executemany(
            "INSERT INTO knowledge_document_sections (item_id, ordinal, text) "
            "VALUES (?, ?, ?)",
            [(item, n, t) for n, t in enumerate(texts)],
        )
        hashes = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
        self.conn.executemany(
            "INSERT INTO search_passages (collection, store_id, source_id, title, "
            "ordinal, text, content_hash) VALUES ('knowledge', ?, ?, ?, ?, ?, ?)",
            [
                (store_id, path, path, n, t, h)
                for n, (t, h) in enumerate(zip(texts, hashes, strict=True))
            ],
        )
        self.conn.executemany(
            "INSERT OR IGNORE INTO search_embeddings (content_hash, model, dims, "
            "vector, created_at) VALUES (?, ?, 32, x'00', ?)",
            [(h, KEY, NOW) for h in hashes],
        )

    def model(self, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO knowledge_settings (key, value) "
            "VALUES ('embedding_model', ?)",
            (json.dumps(value),),
        )

    def upgrade(self) -> None:
        """Run this migration only, not the ones after it."""
        only = self.early.with_name("only")
        only.mkdir(exist_ok=True)
        (only / NAME).write_text((default_source() / NAME).read_text())
        assert migrate(self.conn, only) == [VERSION]

    def revert(self) -> None:
        self.conn.executescript(REVERT.read_text())

    # ------------------------------------------------------------- reads

    def one(self, sql: str, *args: Any) -> Any:
        return self.conn.execute(sql, args).fetchone()[0]

    def kinds(self) -> dict[str, str | None]:
        return dict(
            tuple(r)
            for r in self.conn.execute("SELECT id, agent_kind FROM knowledge_stores")
        )

    def attached(self, agent_id: str) -> list[list[str]]:
        rows = self.conn.execute(
            "SELECT definition FROM agent_versions WHERE agent_id = ? ORDER BY version",
            (agent_id,),
        ).fetchall()
        return [
            [k["store_id"] for k in json.loads(r[0]).get("knowledge", [])] for r in rows
        ]

    def copy_of(self, store_id: str) -> str:
        return str(
            self.one("SELECT id FROM knowledge_stores WHERE copy_of = ?", store_id)
        )

    def dump(self) -> list[str]:
        return sorted(self.conn.iterdump())


@pytest.fixture
def old(tmp_path: Path) -> Old:
    return Old(tmp_path)


def test_the_type_of_a_store_with_one_type_or_none(old: Old) -> None:
    for char, name in zip(
        "12345", ("pipe", "code", "gone", "never", "off"), strict=True
    ):
        old.store(sid(char), name)
    old.agent("P", sid("1"))
    old.agent("C", sid("2"), kind="code")
    # No live agent attaches store 3. A code agent named it first, and a
    # pipeline agent that the operator deleted named it last.
    code = old.agent("C2", kind="code")
    old.attach(code, sid("3"), at="2026-11-01T00:00:00+00:00")
    old.attach(code)
    gone = old.agent("Gone")
    old.attach(gone, sid("3"), at="2026-12-02T00:00:00+00:00")
    old.conn.execute("UPDATE agents SET deleted_at = ? WHERE id = ?", (NOW, gone))
    # An agent that is turned off is a live agent.
    off = old.agent("Off", sid("5"))
    old.conn.execute("UPDATE agents SET enabled = 0 WHERE id = ?", (off,))
    before = old.attached(off), old.attached(code)
    old.upgrade()
    assert old.kinds() == {
        sid("1"): "pipeline",
        sid("2"): "code",
        sid("3"): "pipeline",
        sid("4"): "code",
        sid("5"): "pipeline",
    }
    assert (old.attached(off), old.attached(code)) == before
    assert not old.one("SELECT COUNT(*) FROM knowledge_store_types_backup")


def test_a_store_of_two_types_gets_a_copy_for_the_pipeline_agents(old: Old) -> None:
    old.store(sid("1"), "heating")
    old.store(sid("2"), "house")
    old.document(sid("1"), "boiler.txt", ["boiler pressure", "boiler valve"])
    old.document(sid("2"), "plan.txt", ["a floor plan"])
    old.model(MODEL)
    code = old.agent("C", sid("1"), sid("2"), kind="code")
    pipe = old.agent("P", sid("2"), sid("1"))
    old.conn.execute(
        "INSERT INTO rules (id, agent_id, position, state, current_version, "
        "latest_version, created_at, updated_at) VALUES ('r', ?, 1, 'active', 1, 1, "
        "?, ?)",
        (pipe, NOW, NOW),
    )
    spec = {"context": [{"type": "store_file", "store_id": sid("1"), "path": "b"}]}
    old.conn.execute(
        "INSERT INTO rule_versions (rule_id, version, spec, created_at) "
        "VALUES ('r', 1, ?, ?)",
        (json.dumps(spec), NOW),
    )
    old.upgrade()
    one, two = old.copy_of(sid("1")), old.copy_of(sid("2"))
    assert old.kinds() == {
        sid("1"): "code",
        sid("2"): "code",
        one: "pipeline",
        two: "pipeline",
    }
    # The code agent keeps each ID. Both stores of the pipeline agent move.
    assert old.attached(code)[-1] == [sid("1"), sid("2")]
    assert old.attached(pipe)[-1] == [two, one]
    new = json.loads(old.one("SELECT spec FROM rule_versions"))
    assert new["context"][0]["store_id"] == one
    for table in ("knowledge_items", "knowledge_item_versions", "search_passages"):
        sql = f"SELECT COUNT(*) FROM {table} WHERE store_id = ?"  # noqa: S608
        assert old.one(sql, sid("1")) == old.one(sql, one) > 0
    sections = old.conn.execute(
        "SELECT i.path, d.text FROM knowledge_items i JOIN "
        "knowledge_document_sections d ON d.item_id = i.id WHERE i.store_id = ? "
        "ORDER BY d.ordinal",
        (one,),
    ).fetchall()
    assert [tuple(r) for r in sections] == [
        ("boiler.txt", "boiler pressure"),
        ("boiler.txt", "boiler valve"),
    ]
    # No passage waits for a vector, and the full-text index has the copy.
    assert not old.one(
        "SELECT COUNT(*) FROM search_passages p WHERE NOT EXISTS (SELECT 1 FROM "
        "search_embeddings e WHERE e.content_hash = p.content_hash AND e.model = ?)",
        KEY,
    )
    assert (
        old.one(
            "SELECT COUNT(*) FROM search_fts JOIN search_passages p ON "
            "p.id = search_fts.rowid WHERE search_fts MATCH 'valve' AND p.store_id = ?",
            one,
        )
        == 1
    )
    old.conn.execute("INSERT INTO search_fts (search_fts) VALUES ('integrity-check')")
    # Both names stay: a name is unique in its type.
    names = old.conn.execute(
        "SELECT name FROM knowledge_stores WHERE id IN (?, ?)", (sid("1"), one)
    ).fetchall()
    assert [r[0] for r in names] == ["heating", "heating"]


def test_a_private_store_that_a_code_agent_attaches(old: Old) -> None:
    pipe = old.agent("P")
    old.store(sid("1"), "p_private", owner=pipe)
    old.attach(pipe, sid("1"))
    code = old.agent("C", sid("1"), kind="code")
    old.upgrade()
    copy = old.copy_of(sid("1"))
    rows = old.conn.execute(
        "SELECT id, private, owner_agent_id FROM knowledge_stores ORDER BY private"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(sid("1"), 0, None), (copy, 1, pipe)]
    assert old.attached(code)[-1] == [sid("1")]
    assert old.attached(pipe)[-1] == [copy]
    agent = store.get_agent(old.conn, pipe)
    assert agent.private_store is not None
    assert agent.private_store.id == copy
    old.revert()
    rows = old.conn.execute(
        "SELECT id, private, owner_agent_id FROM knowledge_stores ORDER BY private"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(copy, 0, None), (sid("1"), 1, pipe)]


def test_the_reference_store_has_one_for_each_type(old: Old) -> None:
    old.store(REFERENCE, "hagent-reference", builtin=1)
    pipe = old.agent("P", REFERENCE)
    code = old.agent("C", REFERENCE, kind="code")
    old.upgrade()
    assert old.kinds() == {REFERENCE: "code", REFERENCE_PIPELINE: "pipeline"}
    assert old.attached(pipe)[-1] == [REFERENCE_PIPELINE]
    assert old.attached(code)[-1] == [REFERENCE]


def test_a_machine_agent_loses_its_attachments(old: Old) -> None:
    old.store(sid("1"), "s")
    old.agent("P", sid("1"))
    machine = old.agent("M", sid("1"), kind="machine")
    old.upgrade()
    # The machine agent does not count as a second type.
    assert old.kinds() == {sid("1"): "pipeline"}
    assert old.attached(machine) == [[], []]
    old.revert()
    assert old.attached(machine) == [[], [sid("1")]]


@pytest.mark.parametrize("chosen", [MODEL, None, "no row"])
def test_each_type_gets_the_current_model(old: Old, chosen: Any) -> None:
    old.store(sid("1"), "s")
    old.document(sid("1"), "a.txt", ["text"])
    if chosen != "no row":
        old.model(chosen)
    old.upgrade()
    rows = dict(
        tuple(r) for r in old.conn.execute("SELECT key, value FROM knowledge_settings")
    )
    for kind in ("pipeline", "code"):
        # The key of the vectors is known also when the search is off.
        assert rows[f"{kind}.embedded_model"] == KEY
        if chosen == "no row":
            assert f"{kind}.embedding_model" not in rows
        else:
            assert json.loads(rows[f"{kind}.embedding_model"]) == chosen


async def test_the_first_start_makes_no_embedding_call(tmp_path: Path) -> None:
    """Both types use the vectors that the older release made, also for the
    copy of a store. Only the entity catalogue of the test home is new."""
    old = Old(tmp_path, "hagent.db")
    old.store(sid("1"), "heating")
    texts = ["boiler pressure", "boiler valve"]
    old.document(sid("1"), "boiler.txt", texts)
    old.model(MODEL)
    old.agent("C", sid("1"), kind="code")
    old.agent("P", sid("1"))
    old.conn.close()
    async with knowledge_env(tmp_path) as k:
        await k.idle()
        assert len(await k.service.stores()) == 2
        for kind in ("pipeline", "code"):
            model = k.embedder(kind).search_model
            assert model is not None and model.key == KEY
        assert not set(texts) & set(k.embeddings.embedded_texts())


def test_the_budget_of_no_agent_goes_to_the_backup(old: Old) -> None:
    old.conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('no_agent_daily_budget_usd', '7.5', ?)",
        (NOW,),
    )
    before = old.dump()
    old.upgrade()
    assert not old.one("SELECT COUNT(*) FROM app_settings")
    old.revert()
    assert old.dump() == before


def test_the_revert_gives_the_old_rows_back(old: Old) -> None:
    """With no change after the upgrade, only the copy is new."""
    old.store(sid("1"), "heating")
    old.document(sid("1"), "boiler.txt", ["boiler pressure"])
    old.store(REFERENCE, "hagent-reference", builtin=1)
    old.document(REFERENCE, "ref.txt", ["reference"])
    old.model(MODEL)
    old.agent("C", sid("1"), kind="code")
    old.agent("P", sid("1"), REFERENCE)
    before = old.dump()
    old.upgrade()
    copy = old.copy_of(sid("1"))
    old.revert()
    name = old.one("SELECT name FROM knowledge_stores WHERE id = ?", copy)
    assert name == f"heating_pipeline_{copy[:6]}"
    for table in ("search_passages", "knowledge_item_versions", "knowledge_stores"):
        key = "id" if table == "knowledge_stores" else "store_id"
        old.conn.execute(f"DELETE FROM {table} WHERE {key} = ?", (copy,))  # noqa: S608

    def content(lines: list[str]) -> list[str]:
        # The rows of the internal full-text tables depend on its history.
        return [x for x in lines if "search_fts" not in x and "sqlite_" not in x]

    # A dropped column leaves the CREATE TABLE text with the old columns.
    assert content(old.dump()) == content(before)
    # The app of the older release and a later upgrade both work.
    assert migrate(old.conn, old.early) == []
    old.upgrade()


def test_the_revert_after_changes(old: Old) -> None:
    for char in "12":
        old.store(sid(char), f"s{char}")
    old.model(MODEL)
    old.agent("C", sid("1"), sid("2"), kind="code")
    pipe = old.agent("P", sid("1"), sid("2"))
    old.upgrade()
    one, two = old.copy_of(sid("1")), old.copy_of(sid("2"))
    # A version of the new release, a deleted original, and another model.
    old.attach(pipe, one, two, REFERENCE_PIPELINE)
    old.conn.execute(
        "UPDATE knowledge_stores SET deleted_at = ?, name = 'deleted:' || id "
        "WHERE id = ?",
        (NOW, sid("2")),
    )
    old.conn.execute(
        "UPDATE knowledge_settings SET value = ? WHERE key = 'code.embedding_model'",
        (json.dumps({**MODEL, "model": "text-embedding-3-large"}),),
    )
    old.revert()
    # The copy of a deleted original stays attached.
    assert old.attached(pipe)[-1] == [sid("1"), two, REFERENCE]
    rows = [
        tuple(r) for r in old.conn.execute("SELECT key, value FROM knowledge_settings")
    ]
    assert rows == [("embedding_model", "null")]


def test_a_failed_migration_leaves_the_old_database(old: Old, tmp_path: Path) -> None:
    old.store(sid("1"), "s")
    old.agent("C", sid("1"), kind="code")
    old.agent("P", sid("1"))
    before = old.dump()
    broken = tmp_path / "broken"
    broken.mkdir()
    sql = (default_source() / NAME).read_text()
    (broken / NAME).write_text(sql + "\nSELECT * FROM no_such_table;\n")
    with pytest.raises(MigrationError):
        migrate(old.conn, broken)
    assert old.dump() == before


def test_the_joins_of_the_copies_use_an_index(old: Old) -> None:
    """No copy reads a whole table for each store."""
    old.conn.execute("CREATE TEMP TABLE kst_split (old_id TEXT PRIMARY KEY, new_id)")
    for table, where in (
        ("search_passages", "p.collection = 'knowledge' AND p.store_id = x.old_id"),
        ("knowledge_items", "p.store_id = x.old_id"),
        ("knowledge_item_versions", "p.store_id = x.old_id"),
    ):
        plan = old.conn.execute(
            f"EXPLAIN QUERY PLAN SELECT * FROM kst_split AS x CROSS JOIN {table} "  # noqa: S608
            f"AS p ON {where}"
        ).fetchall()
        assert any("SEARCH p USING" in r["detail"] for r in plan), table


@pytest.mark.skipif(
    not os.environ.get("HAGENT_MIGRATION_SCALE"), reason="a measurement, not a check"
)
def test_the_time_with_many_passages(old: Old) -> None:
    """Set HAGENT_MIGRATION_SCALE to the number of passages."""
    count = int(os.environ["HAGENT_MIGRATION_SCALE"])
    stores = 50
    words = [hashlib.sha256(str(n).encode()).hexdigest()[:7] for n in range(5000)]
    old.conn.execute("BEGIN")
    ids = [f"{n:032x}" for n in range(1, stores + 1)]
    for n, store_id in enumerate(ids):
        old.store(store_id, f"s{n}")
        size = count // stores
        old.document(
            store_id,
            "d.txt",
            [
                " ".join(words[(n * size + m * k) % 5000] for k in range(1, 150))
                for m in range(size)
            ],
        )
    old.agent("C", *ids, kind="code")
    for n in range(20):
        agent = old.agent(f"P{n}", *ids)
        for _ in range(50):
            old.attach(agent, *ids)
    old.model(MODEL)
    old.conn.execute("COMMIT")
    old.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    size = old.path.stat().st_size
    start = time.perf_counter()
    old.upgrade()
    took = time.perf_counter() - start
    wal = old.path.with_name(old.path.name + "-wal").stat().st_size
    start = time.perf_counter()
    old.revert()
    back = time.perf_counter() - start
    print(
        f"{count} passages in {stores} split stores, database {size / 2**20:.0f} MiB: "
        f"migration {took:.1f} s, WAL {wal / 2**20:.0f} MiB, revert {back:.1f} s"
    )
