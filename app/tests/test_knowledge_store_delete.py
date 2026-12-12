"""The delete of knowledge stores in batches (TASK-221, knowledge/prune.py).

The delete marks the store: no reader sees it from then on. The background
prune removes its passages, sections, items and versions in short batches,
then the store row. Each test names what it proves.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.common.pace import Pace
from hagent_app.knowledge import prune as prune_module
from hagent_app.knowledge.errors import KnowledgeError
from hagent_app.knowledge.prune import StorePrune, prune_store_batch, prune_stores
from hagent_app.manage.reader import ManageComponent
from hagent_app.storage import Database
from hagent_app.storage.migrate import migrate
from helpers.knowledge import KnowledgeEnv, knowledge_env
from helpers.migrations import before
from helpers.wait import polls

MIGRATION = 20261209131631
NOW = "2026-12-09T12:00:00+00:00"


@pytest.fixture
async def k(tmp_path: Path) -> AsyncIterator[KnowledgeEnv]:
    async with knowledge_env(tmp_path) as env:
        yield env


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    value = await Database.open(tmp_path / "hagent.db")
    try:
        yield value
    finally:
        await value.close()


async def _create_store(k: KnowledgeEnv, name: str) -> dict[str, Any]:
    status, data = await k.request(
        "POST", "/api/knowledge/stores", {"agent_kind": "pipeline", "name": name}
    )
    assert status == 201, data
    return data  # type: ignore[no-any-return]


# ------------------------------------------------------------- the mark


async def test_the_mark_hides_the_store_at_once(k: KnowledgeEnv) -> None:
    store = await _create_store(k, "notes")
    store_id = store["id"]
    await k.service.put_file(store_id, "boiler.md", "# Boiler\nin the loft", None)
    await k.service.put_file(store_id, "MAIN.md", "# Main", None)
    status, _ = await k.request("DELETE", f"/api/knowledge/stores/{store_id}")
    assert status == 200

    # The rows are still there: the prune has not run.
    assert await k.rows("SELECT id FROM knowledge_items WHERE store_id = ?", store_id)
    assert await k.rows("SELECT id FROM search_passages WHERE store_id = ?", store_id)
    # No reader sees the store.
    status, data = await k.request("GET", f"/api/knowledge/stores/{store_id}")
    assert (status, data["error"]["code"]) == (404, "not_found")
    status, data = await k.request("GET", "/api/knowledge/stores")
    assert store_id not in {s["id"] for s in data["stores"]}
    assert await k.service.describe([store_id]) == []
    status, data = await k.request(
        "GET", "/api/knowledge/search", params={"q": "loft", "store_id": store_id}
    )
    assert (status, data["error"]["code"]) == (404, "not_found")
    # No item read and no version read sees the store: the service, the
    # item and history routes (the UI) and the manage read tool.
    service = k.service
    reads: list[Callable[[], Awaitable[Any]]] = [
        lambda: service.read(store_id, "boiler.md", None, full=True),
        lambda: service.read(store_id, "boiler.md", None),
        lambda: service.version(store_id, "boiler.md", 1),
        lambda: service.history(store_id, "boiler.md"),
        lambda: service.file_state(store_id, "boiler.md"),
        lambda: service.list_items(store_id),
        lambda: service.restore(store_id, "boiler.md", 1, None),
    ]
    for read in reads:
        with pytest.raises(KnowledgeError, match="the store does not exist"):
            await read()
    for path in (
        f"/api/knowledge/stores/{store_id}/items/boiler.md",
        f"/api/knowledge/stores/{store_id}/history/boiler.md",
        f"/api/knowledge/stores/{store_id}/history/boiler.md?version=1",
    ):
        status, data = await k.request("GET", path)
        assert (status, data["error"]["code"]) == (404, "not_found"), path
    manage = ManageComponent(
        settings=cast(Any, None),
        catalog=cast(Any, None),
        knowledge=k.component,
        history=cast(Any, None),
        rules=cast(Any, None),
        backtests=cast(Any, None),
        views=(),
    )
    with pytest.raises(KnowledgeError, match="the store does not exist"):
        await manage.read_item("pipeline", store_id, "boiler.md", None)
    # The turn index of an agent (items, versions, MAIN.md) skips the store.
    assert await k.service.items_for_index([store_id]) == {store_id: []}
    assert await k.service.item_versions([store_id]) == {store_id: {}}
    assert await k.service.main_files([store_id], 100) == {}
    # A write to the marked store fails.
    with pytest.raises(Exception, match="store"):
        await k.service.put_file(store_id, "new.md", "text", None)
    # A new store can take the name at once.
    again = await _create_store(k, "notes")
    assert again["id"] != store_id


async def test_an_agent_cannot_attach_a_marked_store(k: KnowledgeEnv) -> None:
    store = await _create_store(k, "old")
    status, _ = await k.request("DELETE", f"/api/knowledge/stores/{store['id']}")
    assert status == 200
    with pytest.raises(DefinitionInvalidError) as err:
        await k.agent("Late", [{"store_id": store["id"], "access": "read"}])
    assert err.value.details[-1]["type"] == "store_not_found"


async def test_the_agent_delete_marks_its_private_store(k: KnowledgeEnv) -> None:
    agent = await k.agent("Gone")
    assert agent.private_store is not None
    store_id, name = agent.private_store.id, agent.private_store.name
    wrote = await k.call(
        agent,
        "knowledge.write",
        {"store_id": store_id, "path": "MAIN.md", "mode": "create", "content": "x"},
    )
    assert wrote.ok
    await k.h.agents.delete(agent.id, "delete")
    row = (
        await k.rows(
            "SELECT name, private, owner_agent_id, deleted_at FROM knowledge_stores"
            " WHERE id = ?",
            store_id,
        )
    )[0]
    assert tuple(row)[:3] == (f"deleted:{store_id}", 0, None)
    assert row[3] is not None
    _, data = await k.request("GET", "/api/knowledge/stores")
    assert name not in {s["name"] for s in data["stores"]}
    # The delete event wakes the prune; run it here so the test need not wait.
    await k.component.store_prune.run_once()
    assert not await k.rows("SELECT 1 FROM knowledge_stores WHERE id = ?", store_id)


async def test_the_delete_event_starts_the_prune(k: KnowledgeEnv) -> None:
    prune = StorePrune(k.component._events, first_delay=60, delete_delay=0.01)
    await k.component.store_prune.stop()
    k.component.store_prune = prune
    prune.start(k.h.db)
    store = await _create_store(k, "soon")
    await k.service.put_file(store["id"], "a.md", "alpha", None)
    status, _ = await k.request("DELETE", f"/api/knowledge/stores/{store['id']}")
    assert status == 200
    for _ in polls():
        if not await k.rows("SELECT 1 FROM knowledge_stores WHERE id = ?", store["id"]):
            break
        await asyncio.sleep(0.02)
    assert not await k.rows("SELECT 1 FROM knowledge_stores WHERE id = ?", store["id"])


# ------------------------------------------------------------ the prune


def _add_store(conn: sqlite3.Connection, *, marked: bool = True) -> str:
    store_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO knowledge_stores (id, name, created_at, deleted_at)"
        " VALUES (?, ?, ?, ?)",
        (store_id, f"s-{store_id}", NOW, NOW if marked else None),
    )
    return store_id


def _fill(  # noqa: PLR0913 - the shape of the store
    conn: sqlite3.Connection,
    store_id: str,
    *,
    items: int,
    versions: int = 3,
    passages: int = 4,
    sections: int = 2,
    size: int = 200,
) -> None:
    """Add items with versions, sections and passages to a store."""
    text = "radiator " * (size // 9)
    conn.execute("BEGIN")
    for i in range(items):
        path = f"f{i}.md"
        item_id = conn.execute(
            "INSERT INTO knowledge_items (store_id, path, kind, version, content,"
            " size, created_at, updated_at) VALUES (?, ?, 'document', ?, ?, ?, ?, ?)",
            (store_id, path, versions, text, len(text), NOW, NOW),
        ).lastrowid
        for v in range(1, versions + 1):
            conn.execute(
                "INSERT INTO knowledge_item_versions (store_id, path, version, kind,"
                " change, content, created_at) VALUES (?, ?, ?, 'document', 'x', ?, ?)",
                (store_id, path, v, text, NOW),
            )
        for s in range(sections):
            conn.execute(
                "INSERT INTO knowledge_document_sections (item_id, ordinal, text)"
                " VALUES (?, ?, ?)",
                (item_id, s, text),
            )
        for p in range(passages):
            conn.execute(
                "INSERT INTO search_passages (collection, store_id, source_id,"
                " ordinal, text, content_hash) VALUES ('knowledge', ?, ?, ?, ?, ?)",
                (store_id, path, p, text, f"{store_id}-{i}-{p}"),
            )
    conn.execute("COMMIT")


async def _count(db: Database, sql: str, *params: Any) -> int:
    return int(await db.run(lambda c: c.execute(sql, params).fetchone()[0]))


async def _left(db: Database, store_id: str) -> dict[str, int]:
    tables = {
        "knowledge_stores": "SELECT COUNT(*) FROM knowledge_stores WHERE id = ?",
        "knowledge_items": "SELECT COUNT(*) FROM knowledge_items WHERE store_id = ?",
        "knowledge_item_versions": (
            "SELECT COUNT(*) FROM knowledge_item_versions WHERE store_id = ?"
        ),
        "search_passages": "SELECT COUNT(*) FROM search_passages WHERE store_id = ?",
    }
    return {t: await _count(db, sql, store_id) for t, sql in tables.items()}


async def test_the_prune_removes_every_row_of_a_marked_store(db: Database) -> None:
    gone = await db.run(_add_store)
    kept = await db.run(lambda c: _add_store(c, marked=False))
    await db.run(lambda c: _fill(c, gone, items=30))
    await db.run(lambda c: _fill(c, kept, items=5))
    report = await prune_stores(db, pause=0.0, pace=Pace(16, 1, 16))
    assert report.stores == [gone]
    assert report.deleted == {
        "search_passages": 120,
        "knowledge_document_sections": 60,
        "knowledge_items": 30,
        "knowledge_item_versions": 90,
        "knowledge_stores": 1,
    }
    # Each batch held at most 16 rows of one table.
    assert report.batches >= (120 + 60 + 30 + 90) // 16
    assert await _left(db, gone) == dict.fromkeys(await _left(db, gone), 0)
    assert await _count(db, "SELECT COUNT(*) FROM knowledge_document_sections") == 10
    # The full-text index lost the passages of the store, and kept the rest.
    await db.run(
        lambda c: c.execute(
            "INSERT INTO search_fts (search_fts) VALUES ('integrity-check')"
        )
    )
    hits = "SELECT COUNT(*) FROM search_fts WHERE search_fts MATCH 'radiator'"
    assert await _count(db, hits) == 20
    assert (await _left(db, kept))["search_passages"] == 20
    # A second prune finds nothing.
    assert (await prune_stores(db, pause=0.0)).stores == []


async def test_the_final_delete_does_not_scan_the_passages(db: Database) -> None:
    def plan(conn: sqlite3.Connection) -> list[str]:
        return [
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN DELETE FROM knowledge_stores WHERE id = ?", ("x",)
            )
        ]

    steps = await db.run(plan)
    assert not [s for s in steps if s.startswith("SCAN")], steps
    assert any("search_passages_store_id" in s for s in steps), steps


async def test_other_database_work_waits_at_most_one_batch(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lag check, by order and not by wall time.

    The database runs one call at a time, in the order of the calls. A probe
    notes the count of finished batches when it asks for the database, and
    again when its query runs. The difference is the count of batches that
    it waited for. It must be at most one: the batch that ran when the probe
    asked. Each batch also holds at most 16 rows. One delete of the whole
    store (5,501 rows) fails both checks.
    """
    gone = await db.run(_add_store)
    await db.run(lambda c: _fill(c, gone, items=500, versions=4, size=2000))
    here = threading.get_ident()
    batches: list[int] = []
    on_loop: list[bool] = []
    real_batch = prune_module.prune_store_batch

    def counted(
        conn: sqlite3.Connection, store_id: str, *, limit: int
    ) -> dict[str, int]:
        on_loop.append(threading.get_ident() == here)
        counts = real_batch(conn, store_id, limit=limit)
        batches.append(sum(counts.values()))
        return counts

    monkeypatch.setattr(prune_module, "prune_store_batch", counted)
    waits: list[int] = []

    done = asyncio.Event()

    async def probe() -> None:
        while not done.is_set():
            asked = len(batches)
            ran = await db.run(lambda _c: len(batches))
            waits.append(ran - asked)
            await asyncio.sleep(0)

    task = asyncio.create_task(probe())
    report = await prune_stores(db, pause=0.0, pace=Pace(16, 1, 16))
    done.set()
    await task
    assert report.stores == [gone]
    assert report.deleted["knowledge_item_versions"] == 2000
    assert sum(batches) == sum(report.deleted.values()) == 5501
    # Each batch held at most 16 rows.
    assert max(batches) <= 16
    # A query waited for at most one batch.
    assert max(waits) <= 1
    # The probe ran between the batches, not only before or after the prune.
    # How often it gets in depends on the load of the test host: one of two
    # full runs got less than a quarter of the batches (TASK-217, TASK-236).
    # So the check asks for a few batches, not for a share of them.
    assert sum(1 for w in waits if w == 1) >= 10
    # The prune runs on the database thread: the event loop stays free.
    assert not any(on_loop)


async def test_the_pause_is_at_least_the_batch_time(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = await db.run(_add_store)
    await db.run(lambda c: _fill(c, gone, items=20))
    sleeps: list[float] = []
    real_sleep = asyncio.sleep
    real_batch = prune_module.prune_store_batch

    async def record(seconds: float) -> None:
        sleeps.append(seconds)
        await real_sleep(0)

    def slow_first(
        conn: sqlite3.Connection, store_id: str, *, limit: int
    ) -> dict[str, int]:
        if not sleeps:
            time.sleep(0.05)
        return real_batch(conn, store_id, limit=limit)

    monkeypatch.setattr("hagent_app.knowledge.prune.asyncio.sleep", record)
    monkeypatch.setattr(prune_module, "prune_store_batch", slow_first)
    report = await prune_stores(db, pause=0.01, pace=Pace(8, 1, 8))
    # A pause follows each batch but the last one (the store row).
    assert len(sleeps) == report.batches - 1
    assert min(sleeps) >= 0.01
    # The first batch took at least 50 ms, so its pause did too.
    assert sleeps[0] >= 0.05


async def test_a_restart_resumes_the_prune(tmp_path: Path) -> None:
    path = tmp_path / "hagent.db"
    db = await Database.open(path)
    gone = await db.run(_add_store)
    await db.run(lambda c: _fill(c, gone, items=40))
    # A prune that stops after three batches, as at a restart.
    for _ in range(3):
        await db.run(lambda c: prune_store_batch(c, gone, limit=10))
    left = await _left(db, gone)
    assert left["knowledge_stores"] == 1
    assert 0 < left["search_passages"] < 160
    await db.close()

    db = await Database.open(path)
    try:
        prune = StorePrune(first_delay=0.01, pause=0.0)
        prune.start(db)
        for _ in polls():
            if not await _count(
                db, "SELECT COUNT(*) FROM knowledge_stores WHERE id = ?", gone
            ):
                break
            await asyncio.sleep(0.01)
        await prune.stop()
        assert await _left(db, gone) == dict.fromkeys(await _left(db, gone), 0)
    finally:
        await db.close()


async def test_a_live_store_is_never_pruned(db: Database) -> None:
    kept = await db.run(lambda c: _add_store(c, marked=False))
    await db.run(lambda c: _fill(c, kept, items=3))
    assert await db.run(lambda c: prune_store_batch(c, kept, limit=100)) == {}
    assert (await _left(db, kept))["knowledge_items"] == 3


# ------------------------------------------------------------- migration


async def test_the_migration_adds_the_mark_and_the_index(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "hagent.db", autocommit=True)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, before(tmp_path, MIGRATION))
    conn.execute(
        "INSERT INTO knowledge_stores (id, name, created_at) VALUES ('s', 'n', ?)",
        (NOW,),
    )
    migrate(conn)
    row = conn.execute("SELECT deleted_at FROM knowledge_stores WHERE id = 's'")
    assert row.fetchone() == (None,)
    index = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'search_passages_store_id'"
    ).fetchone()
    assert index is not None
    assert "WHERE store_id IS NOT NULL" in index[0]
    conn.close()
