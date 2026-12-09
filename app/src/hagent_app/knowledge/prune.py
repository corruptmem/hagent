"""The delete of knowledge stores in batches (TASK-221).

A store can hold many items, item versions and search passages. Before
TASK-221 the delete of a store removed them all in one transaction on the
single database thread (``storage/database.py``). Other database work then
waited for the whole delete.

Terms:

- **Marked store**: a store row with ``deleted_at``. The store API delete
  and the agent delete (``private_store`` ``delete``) set the mark. The mark
  also sets the name to ``deleted:<id>``, so that a new store can take the
  old name at once, and removes the private owner. No query of the app
  reads a marked store: the store API, the tools and the agent definitions
  do not see it (``knowledge/service.py``, ``agents/store.py``).
- **Prune**: the background task of this module. For each marked store it
  deletes, in this order: the search passages of the store (the delete
  trigger clears the full-text index), the document sections, the items and
  the item versions. Then it deletes the store row. The migration
  ``store_delete_prune`` adds the index ``search_passages_store_id``, so
  this last delete does not read the whole ``search_passages`` table.

**No block.** Each batch is one short write transaction. The batch size
adapts, as in the pipeline retention (``pipeline/retention.py``): it gets
smaller when a batch takes more than ``TARGET_BATCH_MS``, and larger when it
takes less than a quarter of it. The task then sleeps for at least the time
of the batch.

**Restart.** The prune keeps no state of its own. The mark is the state: a
restart finds the marked stores again and continues.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING

from hagent_app.pipeline.retention import (
    MAX_ROW_BATCH,
    MIN_ROW_BATCH,
    PAUSE_SECONDS,
    ROW_BATCH,
    Pace,
)
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.storage.database import Database

_LOG = logging.getLogger(__name__)

# The time from the start of the store prune to its first run (it resumes
# the prune of a restart), and the wait after a delete event.
FIRST_DELAY_SECONDS = 30.0
DELETE_DELAY_SECONDS = 2.0
# The time between two prunes with no delete event.
CYCLE_SECONDS = 3600.0


@dataclass(slots=True)
class StorePruneReport:
    """The result of one prune: the deleted rows of each table, the batch
    count, the time of the longest batch and the removed stores."""

    deleted: dict[str, int] = field(default_factory=dict)
    batches: int = 0
    max_batch_ms: float = 0.0
    stores: list[str] = field(default_factory=list)

    def add(self, counts: dict[str, int]) -> None:
        for kind, count in counts.items():
            if count:
                self.deleted[kind] = self.deleted.get(kind, 0) + count


def marked_stores(conn: sqlite3.Connection) -> list[str]:
    """The IDs of the marked stores, the oldest mark first."""
    return [
        str(r[0])
        for r in conn.execute(
            "SELECT id FROM knowledge_stores WHERE deleted_at IS NOT NULL"
            " ORDER BY deleted_at, id"
        )
    ]


def _delete_rowids(
    conn: sqlite3.Connection, table: str, select: str, args: tuple[object, ...]
) -> int:
    rowids = [int(r[0]) for r in conn.execute(select, args)]
    if not rowids:
        return 0
    return conn.execute(
        f"DELETE FROM {table} WHERE rowid IN (SELECT value FROM json_each(?))",  # noqa: S608 - fixed names
        (json.dumps(rowids),),
    ).rowcount


def prune_store_batch(
    conn: sqlite3.Connection, store_id: str, *, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` rows of one kind of a marked store: the
    passages, then the sections, then the items, then the versions. When no
    row is left, delete the store row. Return the deleted rows of each
    table. An empty result means that the store is gone."""
    with transaction(conn):
        marked = conn.execute(
            "SELECT 1 FROM knowledge_stores WHERE id = ? AND deleted_at IS NOT NULL",
            (store_id,),
        ).fetchone()
        if marked is None:
            return {}
        # The index search_passages_store (collection, store_id, source_id)
        # finds the passages of the store.
        passages = _delete_rowids(
            conn,
            "search_passages",
            "SELECT id FROM search_passages WHERE collection = 'knowledge'"
            " AND store_id = ? LIMIT ?",
            (store_id, limit),
        )
        if passages:
            return {"search_passages": passages}
        sections = _delete_rowids(
            conn,
            "knowledge_document_sections",
            "SELECT s.rowid FROM knowledge_document_sections s"
            " JOIN knowledge_items i ON i.id = s.item_id"
            " WHERE i.store_id = ? LIMIT ?",
            (store_id, limit),
        )
        if sections:
            return {"knowledge_document_sections": sections}
        items = _delete_rowids(
            conn,
            "knowledge_items",
            "SELECT id FROM knowledge_items WHERE store_id = ? LIMIT ?",
            (store_id, limit),
        )
        if items:
            return {"knowledge_items": items}
        versions = _delete_rowids(
            conn,
            "knowledge_item_versions",
            "SELECT rowid FROM knowledge_item_versions WHERE store_id = ? LIMIT ?",
            (store_id, limit),
        )
        if versions:
            return {"knowledge_item_versions": versions}
        # A passage of another collection with this store ID (none in the
        # app) also goes, through the foreign key and the partial index.
        conn.execute("DELETE FROM knowledge_stores WHERE id = ?", (store_id,))
    return {"knowledge_stores": 1}


async def prune_stores(
    db: Database, *, pause: float = PAUSE_SECONDS, pace: Pace | None = None
) -> StorePruneReport:
    """Remove each marked store in batches. Return the counts and the batch
    times."""
    report = StorePruneReport()
    pace = pace or Pace(ROW_BATCH, MIN_ROW_BATCH, MAX_ROW_BATCH)
    for store_id in await db.run(marked_stores):
        while True:
            t0 = time.perf_counter()
            counts = await db.run(
                partial(prune_store_batch, store_id=store_id, limit=pace.size)
            )
            ms = (time.perf_counter() - t0) * 1000
            pace.adapt(ms)
            report.batches += 1
            report.max_batch_ms = max(report.max_batch_ms, ms)
            report.add(counts)
            if not counts or "knowledge_stores" in counts:
                break
            await asyncio.sleep(max(pause, ms / 1000))
        report.stores.append(store_id)
    return report


class StorePrune:
    """The background prune of the marked stores.

    It runs ``first_delay`` after the start, so that a prune that a restart
    cut short goes on, and then each ``cycle``. The delete of a store (a
    ``knowledge`` event ``deleted``) or of an agent (an ``agents`` event
    ``deleted``, which can mark its private store) starts a prune after
    ``delete_delay``.
    """

    def __init__(
        self,
        events: ChangeEvents | None = None,
        *,
        first_delay: float = FIRST_DELAY_SECONDS,
        delete_delay: float = DELETE_DELAY_SECONDS,
        cycle: float = CYCLE_SECONDS,
        pause: float = PAUSE_SECONDS,
    ) -> None:
        self._events = events
        self._first_delay = first_delay
        self._delete_delay = delete_delay
        self._cycle = cycle
        self._pause = pause
        self._db: Database | None = None
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._unsubscribe: Callable[[], None] | None = None

    def start(self, db: Database) -> None:
        self._db = db
        self._wake = asyncio.Event()
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        self._task = asyncio.create_task(self._loop(), name="knowledge-store-prune")

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def wake(self) -> None:
        """Start a prune after ``delete_delay``."""
        self._wake.set()

    def _on_change(self, event: ChangeEvent) -> None:
        if event.action == "deleted" and event.topic in {"knowledge", "agents"}:
            self._wake.set()

    async def run_once(self) -> StorePruneReport:
        """Run one prune now."""
        assert self._db is not None  # noqa: S101 - after start
        report = await prune_stores(self._db, pause=self._pause)
        if report.stores:
            _LOG.info(
                "knowledge: removed %d deleted stores (%s) in %d batches"
                " (longest %.1f ms)",
                len(report.stores),
                report.deleted,
                report.batches,
                report.max_batch_ms,
            )
        return report

    async def _loop(self) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), self._first_delay)
        while True:
            if self._wake.is_set():
                self._wake.clear()
                await asyncio.sleep(self._delete_delay)
            try:
                await self.run_once()
            except Exception:
                _LOG.exception("knowledge: the store prune failed")
            # A failed prune tries again after ``cycle``.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._cycle)
