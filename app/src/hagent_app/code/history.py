"""The conversation history of code agents in the tree (design-code-first
11.3, TASK-66.18).

The harness ``FileStepStore`` keeps the history of each code agent in the
brain folder of its tree, at ``.hagent/history/`` (``repos/brain.py``).
``ConversationSearch`` reads the same store through
``SnapshotHistorySource``. Each turn is one run:

- ``<run ID>/run.json``: the run record, with the turn ID and the event
  cursor in its metadata.
- ``<run ID>/events.jsonl``: the step events.
- ``<run ID>/tool_effects.jsonl``: the tool effect ledger.
- ``<run ID>/snapshot-keys.jsonl``: the keys that stop a second save of
  the same snapshot.
- ``<run ID>/snapshots/<seq>.json``: the newest complete snapshot of the
  run (``max_snapshots_per_run=1``). The store also keeps the newest
  snapshot when it is not complete. The compaction summaries are in the
  snapshots.

The store has no media store, so a large part stays in the snapshot JSON.
The tree keeps the newest ``MAX_TREE_RUNS`` runs. git keeps the older ones.

Terms:

- **Legacy store**: the harness ``SqliteStepStore`` on the app database
  file. Earlier versions kept the history there. ``migrate`` copies the
  conversation of one agent from it into the tree once.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic_ai_harness.step_persistence import (
    FileStepStore,
    SqliteStepStore,
    StepStore,
)

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The most snapshots that the store keeps for one run (one turn): the
# newest complete one, which the next turn continues from. git keeps the
# older states of the tree.
MAX_SNAPSHOTS_PER_RUN = 1
# The repository event of a migration (``code_repo_events``). It is the
# durable marker: an agent with this event never migrates again.
MIGRATED = "history_migrated"
# The tables of the legacy store. The migration reads only a database that
# has them, so it never makes them.
LEGACY_TABLES = ("runs", "events", "snapshots")


def history_store(root: Path) -> FileStepStore:
    """The step store of one agent: the harness ``FileStepStore`` on the
    history folder ``root`` of its tree."""
    return FileStepStore(
        root, media_store=None, max_snapshots_per_run=MAX_SNAPSHOTS_PER_RUN
    )


def conversation_id(agent_id: str) -> str:
    """The conversation of one agent in the step store."""
    return f"code:{agent_id}"


def has_legacy_tables(conn: sqlite3.Connection) -> bool:
    """True if the app database holds the tables of the legacy store."""
    marks = ", ".join("?" for _ in LEGACY_TABLES)
    row = conn.execute(
        "SELECT count(*) FROM sqlite_master "  # noqa: S608 - fixed marks
        f"WHERE type = 'table' AND name IN ({marks})",
        LEGACY_TABLES,
    ).fetchone()
    return int(row[0]) == len(LEGACY_TABLES)


def migrated(conn: sqlite3.Connection, agent_id: str) -> bool:
    """True if the history of ``agent_id`` already migrated."""
    row = conn.execute(
        "SELECT 1 FROM code_repo_events WHERE agent_id = ? AND kind = ? LIMIT 1",
        (agent_id, MIGRATED),
    ).fetchone()
    return row is not None


def mark_migrated(conn: sqlite3.Connection, agent_id: str, runs: int) -> None:
    """Record the migration of ``agent_id`` with the count of copied runs."""
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            agent_id,
            MIGRATED,
            ".hagent/history",
            json.dumps({"runs": runs}),
            datetime.now(UTC).isoformat(),
        ),
    )


async def copy_runs(
    agent_id: str, legacy: StepStore, target: FileStepStore, root: Path
) -> int:
    """Copy each run of the conversation of ``agent_id`` from ``legacy``
    into ``target`` (the store on ``root``). Return the count of copied runs.

    For each run, it copies the step events and the newest complete
    snapshot, and then the run record. The store lists a run only with its
    record, so a run that a failure cut is not in the history. A run that
    ``target`` already lists stays. A run folder with no record is removed
    first, so a second try writes no event twice.

    It does not copy the tool effect ledger (``tool_effects``). A completed
    run does not need it. A legacy run that a crash stopped cannot replay
    its tool effects after the migration: its next turn continues from the
    newest complete snapshot instead.
    """
    count = 0
    runs = await legacy.list_runs(conversation_id=conversation_id(agent_id))
    for record in runs:
        if await target.get_run(run_id=record.run_id) is not None:
            continue
        folder = root / record.run_id
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)
        for event in await legacy.list_events(run_id=record.run_id):
            await target.append_event(event)
        snapshot = await legacy.latest_snapshot(run_id=record.run_id)
        if snapshot is not None:
            await target.save_snapshot(snapshot)
        await target.register_run(record)
        count += 1
    return count


async def migrate(
    db: Database,
    agent_id: str,
    *,
    legacy: StepStore | None,
    target: FileStepStore,
    root: Path,
) -> int | None:
    """Migrate the legacy conversation of ``agent_id`` into the tree once.

    Return the count of copied runs, or ``None`` when the agent already
    migrated. ``legacy`` is ``None`` when the app database has no legacy
    tables: the migration then only records the marker. A failure raises,
    and records no marker, so the next try runs again.
    """
    if await db.run(lambda c: migrated(c, agent_id)):
        return None
    count = 0 if legacy is None else await copy_runs(agent_id, legacy, target, root)
    await db.run(lambda c: mark_migrated(c, agent_id, count))
    if count:
        _LOG.info(
            "code agent %s: moved %d turns of the conversation history into the tree",
            agent_id,
            count,
        )
    return count


def legacy_store(path: Path | str) -> SqliteStepStore:
    """The legacy store on the app database file ``path``. Open it only when
    ``has_legacy_tables`` is true: the store makes its tables when it
    opens."""
    return SqliteStepStore(database=path)


__all__ = [
    "MAX_SNAPSHOTS_PER_RUN",
    "MIGRATED",
    "conversation_id",
    "copy_runs",
    "has_legacy_tables",
    "history_store",
    "legacy_store",
    "mark_migrated",
    "migrate",
    "migrated",
]
