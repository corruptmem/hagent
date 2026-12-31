"""The retention of the rows of deleted agents and of the machine inbox
(TASK-219; moved from ``pipeline/retention.py`` in TASK-255.3).

The background prune of this module deletes rows in small batches, as
``record_retention.py`` does. TASK-255.3 removed the parts of the pipeline
harness: the turns, the history and the rule records, and the setting
``pipeline_retention``. A migration dropped those tables.

Terms:

- **Live agent**: an agent row with no ``deleted_at``.
- **Prune state**: the table ``pipeline_prune``, one row for each deleted
  agent. The table keeps its old name. ``records_next`` is the next rowid
  of ``invocation_records`` that the prune reads. ``done_at`` is set when
  the prune of the agent ended; the prune then skips the agent.

**Deleted agent.** The prune deletes every row of a deleted agent in:

- ``invocation_records`` (no index on ``agent_id``: the prune reads the
  table in rowid windows, one pass for all deleted agents of a prune);
- ``output_writes``;
- the machine tables (``MACHINE_TABLES``): the inbox, the messages, the
  harness requests and the other records of a machine agent (TASK-210.16,
  TASK-210.17, TASK-210.34). The pin store keeps the text of a message
  (``code_chat_posts``): ``record_retention.py`` deletes it.
- the tables of ``TRACE_TABLES``: the spans of a machine agent and their
  message store (TASK-210.18). ``machine/traces.py`` deletes the old spans
  of a live agent.

These rows of a deleted agent stay:

- ``agents`` and ``agent_versions``: the design keeps the agent row and its
  versions for history (design section 7).
- ``invocations`` and ``provider_calls``: the Report tab and the cost
  report read the path and the cost of each run, and the budgets read the
  cost of each day.
- ``tool_audit``: the audit trail of HA changes. ``record_retention.py``
  deletes permitted reads and denials.
- ``scheduler_runs`` and ``scheduler_events``: the scheduler deletes them
  after its own retention (``scheduler.retention_days``).
- the posts and the pins (``code_chat_posts``, ``code_pins``,
  ``code_pin_replies``): ``record_retention.py`` deletes them.

**Machine inbox (TASK-210.16).** An inbox item that ended (``acked``,
``expired`` or ``failed``) goes ``INBOX_DAYS`` after its end. An operator
``message`` or ``answer`` item is the operator side of the chat: it follows
the rule of the agent posts in ``record_retention.py``, not this rule. A
drop count goes after 24 hours. The calls between two agents and their content
(TASK-268.1) go after ``INBOX_DAYS`` too. The machine fields of a message whose post
``record_retention.py`` deleted go too. A harness request
goes with the post of its card (TASK-210.17). The pin of an open request
keeps the post, and a request expires after 7 days.

**No block.** The database has one worker thread (``storage/database.py``).
Each batch is one short write transaction. The batch size adapts: it gets
smaller when a batch takes more than ``TARGET_BATCH_MS``, and larger when it
takes less than a quarter of it. The task then sleeps for at least the time
of the batch, so the disk is idle for at least half of the time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

# The pacer and the row batch bounds are shared with the store prune
# (``common/pace.py``).
from hagent_app.common.pace import (
    MAX_ROW_BATCH,
    MIN_ROW_BATCH,
    PAUSE_SECONDS,
    ROW_BATCH,
    Pace,
)
from hagent_app.storage import message_limits
from hagent_app.storage.database import transaction
from hagent_app.storage.retention import record_run

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.storage.database import Database

_LOG = logging.getLogger(__name__)

# The machine inbox (TASK-210.16): ended items stay this many days.
INBOX_DAYS = 30
# The machine tables of an agent, deleted with the agent.
MACHINE_TABLES = (
    "machine_inbox",
    "machine_inbox_drops",
    "machine_messages",
    "machine_chat_order",
    "machine_chat_reads",
    "machine_options",
    "machine_header_links",
    "machine_files",
    "machine_requests",
    "machine_wake_marks",
    "machine_states",
    "machine_state_marks",
    "machine_holds",
    "machine_steps",
    "machine_resources",
    "machine_resource_warnings",
    "machine_limit_writes",
    "machine_egress",
    "machine_egress_days",
    "machine_port_calls",
    "machine_api_calls",
    "machine_port_optins",
    "machine_call_reads",
    "machine_chat_sends",
)
# The content of the calls between two agents (TASK-268.1). A row can hold
# 128 KB, so it has its own small batches.
BODY_TABLE = "machine_call_bodies"
BODY_BATCH = 50
MIN_BODY_BATCH = 5
MAX_BODY_BATCH = 500
# The trace tables of an agent (TASK-210.18), deleted with the agent. The
# references of a span go with it.
TRACE_TABLES = (
    "machine_spans",
    "machine_model_messages",
    "machine_traces",
    "machine_span_counts",
    "machine_trace_usage",
)
# The rows of invocation_records that one window reads: the first window,
# and the bounds of the adaptive size. A record can hold some KB.
WINDOW_ROWS = 1000
MIN_WINDOW_ROWS = 100
MAX_WINDOW_ROWS = 4000
# The time from the start of the app to the first prune, and between two.
# A deleted agent wakes the task after ``DELETE_DELAY_SECONDS``.
FIRST_DELAY_SECONDS = 300.0
CYCLE_SECONDS = 3600.0
DELETE_DELAY_SECONDS = 5.0


@dataclass(slots=True)
class PruneReport:
    """The result of one prune: the deleted rows of each table, the batch
    count and the time of the longest batch."""

    deleted: dict[str, int] = field(default_factory=dict)
    batches: int = 0
    max_batch_ms: float = 0.0
    total_ms: float = 0.0
    done_agents: list[str] = field(default_factory=list)

    def add(self, counts: Mapping[str, int]) -> None:
        for kind, count in counts.items():
            if count:
                self.deleted[kind] = self.deleted.get(kind, 0) + count

    @property
    def total(self) -> int:
        return sum(self.deleted.values())


# ------------------------------------------------------- deleted agents


def _ids(rows: list[str] | list[int]) -> str:
    return json.dumps(rows)


def deleted_agents(conn: sqlite3.Connection) -> list[str]:
    """The deleted agents that the prune has not finished. Add a prune
    state for each agent that was deleted since the last prune."""
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO pipeline_prune (agent_id)"
            " SELECT id FROM agents WHERE deleted_at IS NOT NULL"
        )
        # An agent that is live again (a restore) is not pruned.
        conn.execute(
            "DELETE FROM pipeline_prune WHERE agent_id IN"
            " (SELECT id FROM agents WHERE deleted_at IS NULL)"
        )
    return [
        str(r[0])
        for r in conn.execute(
            "SELECT agent_id FROM pipeline_prune WHERE done_at IS NULL"
            " ORDER BY agent_id"
        )
    ]


def _delete_rowids(
    conn: sqlite3.Connection, table: str, select: str, args: tuple[Any, ...]
) -> int:
    rowids = [int(r[0]) for r in conn.execute(select, args)]
    if not rowids:
        return 0
    return conn.execute(
        f"DELETE FROM {table} WHERE rowid IN (SELECT value FROM json_each(?))",  # noqa: S608 - fixed names
        (_ids(rowids),),
    ).rowcount


def prune_record_window(
    conn: sqlite3.Connection, agent_ids: list[str], *, limit: int
) -> dict[str, int]:
    """Read the next ``limit`` rows of ``invocation_records`` and delete the
    records of the deleted agents ``agent_ids`` in them. The window starts at
    the lowest ``records_next`` of these agents, and moves the mark of each.
    Return the count, and ``more``: 1 while rows follow the window."""
    with transaction(conn):
        doomed_agents = _ids(agent_ids)
        row = conn.execute(
            "SELECT MIN(records_next) FROM pipeline_prune WHERE agent_id IN"
            " (SELECT value FROM json_each(?))",
            (doomed_agents,),
        ).fetchone()
        start = 0 if row is None or row[0] is None else int(row[0])
        rows = conn.execute(
            "SELECT rowid, agent_id FROM invocation_records WHERE rowid >= ?"
            " ORDER BY rowid LIMIT ?",
            (start, limit),
        ).fetchall()
        if not rows:
            return {"invocation_records": 0, "more": 0}
        wanted = set(agent_ids)
        doomed = [int(r[0]) for r in rows if r[1] in wanted]
        count = 0
        if doomed:
            count = conn.execute(
                "DELETE FROM invocation_records WHERE rowid IN"
                " (SELECT value FROM json_each(?))",
                (_ids(doomed),),
            ).rowcount
        conn.execute(
            "UPDATE pipeline_prune SET records_next = MAX(records_next, ?)"
            " WHERE agent_id IN (SELECT value FROM json_each(?))",
            (int(rows[-1][0]) + 1, doomed_agents),
        )
    return {"invocation_records": count, "more": int(len(rows) == limit)}


def prune_output_batch(
    conn: sqlite3.Connection, agent_id: str, *, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` output writes of a deleted agent."""
    with transaction(conn):
        writes = _delete_rowids(
            conn,
            "output_writes",
            "SELECT rowid FROM output_writes WHERE agent_id = ? LIMIT ?",
            (agent_id, limit),
        )
    return {"output_writes": writes}


def prune_machine_batch(
    conn: sqlite3.Connection, agent_id: str, *, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` rows of each machine table of a deleted
    agent."""
    found: dict[str, int] = {}
    with transaction(conn):
        for table in (*MACHINE_TABLES, *TRACE_TABLES):
            found[table] = _delete_rowids(
                conn,
                table,
                f"SELECT rowid FROM {table} WHERE agent_id = ? LIMIT ?",  # noqa: S608 - fixed names
                (agent_id, limit),
            )
    return found


def prune_bodies_batch(
    conn: sqlite3.Connection, *, limit: int, agent_id: str = "", before: str = ""
) -> dict[str, int]:
    """Delete the next ``limit`` records of content of the receiver
    ``agent_id``, or from before ``before``."""
    column, value = ("agent_id =", agent_id) if agent_id else ("at <", before)
    with transaction(conn):
        count = _delete_rowids(
            conn,
            BODY_TABLE,
            f"SELECT rowid FROM {BODY_TABLE} WHERE {column} ? LIMIT ?",  # noqa: S608 - fixed names
            (value, limit),
        )
    return {BODY_TABLE: count}


def prune_machine_ended_batch(
    conn: sqlite3.Connection, *, before: str, drops_before: str, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` ended inbox items before ``before``, the
    drop counts before ``drops_before``, the machine fields of messages
    whose post is gone, and the state and egress records before ``before``."""
    with transaction(conn):
        items = _delete_rowids(
            conn,
            "machine_inbox",
            # The operator messages and answers follow the rule of the agent
            # posts (code/retention.py), so the two sides of the chat go
            # together.
            "SELECT rowid FROM machine_inbox WHERE ended_at IS NOT NULL"
            " AND ended_at < ? AND kind NOT IN ('message', 'answer') LIMIT ?",
            (before, limit),
        )
        drops = _delete_rowids(
            conn,
            "machine_inbox_drops",
            "SELECT rowid FROM machine_inbox_drops WHERE dropped_at < ? LIMIT ?",
            (drops_before, limit),
        )
        fields = _delete_rowids(
            conn,
            "machine_messages",
            "SELECT m.rowid FROM machine_messages m WHERE NOT EXISTS"
            " (SELECT 1 FROM code_chat_posts p WHERE p.id = m.id) LIMIT ?",
            (limit,),
        )
        order = _delete_rowids(
            conn,
            "machine_chat_order",
            "SELECT o.seq FROM machine_chat_order o WHERE NOT EXISTS"
            " (SELECT 1 FROM code_chat_posts p WHERE p.id = o.message_id) LIMIT ?",
            (limit,),
        )
        requests = _delete_rowids(
            conn,
            "machine_requests",
            "SELECT r.rowid FROM machine_requests r WHERE r.state != 'open'"
            " AND NOT EXISTS (SELECT 1 FROM code_chat_posts p"
            " WHERE p.id = r.message_id) LIMIT ?",
            (limit,),
        )
        # A client ID goes with its message: the item and the invocation.
        sends = _delete_rowids(
            conn,
            "machine_chat_sends",
            "SELECT s.rowid FROM machine_chat_sends s WHERE NOT EXISTS"
            " (SELECT 1 FROM machine_inbox i WHERE i.id = s.item_id)"
            " AND NOT EXISTS (SELECT 1 FROM invocations v"
            " WHERE v.id = s.invocation_id) LIMIT ?",
            (limit,),
        )
        states = _delete_rowids(
            conn,
            "machine_states",
            "SELECT rowid FROM machine_states WHERE at < ? LIMIT ?",
            (before, limit),
        )
        egress = _delete_rowids(
            conn,
            "machine_egress",
            "SELECT rowid FROM machine_egress WHERE at < ? LIMIT ?",
            (before, limit),
        )
        days = _delete_rowids(
            conn,
            "machine_egress_days",
            "SELECT rowid FROM machine_egress_days WHERE day < ? LIMIT ?",
            (before[:10], limit),
        )
        calls = _delete_rowids(
            conn,
            "machine_port_calls",
            "SELECT rowid FROM machine_port_calls WHERE at < ? LIMIT ?",
            (before, limit),
        )
        api_calls = _delete_rowids(
            conn,
            "machine_api_calls",
            "SELECT rowid FROM machine_api_calls WHERE at < ? LIMIT ?",
            (before, limit),
        )
        reads = _delete_rowids(
            conn,
            "machine_call_reads",
            "SELECT rowid FROM machine_call_reads WHERE at < ? LIMIT ?",
            (before, limit),
        )
    return {
        "machine_chat_sends": sends,
        "machine_inbox": items,
        "machine_states": states,
        "machine_egress": egress,
        "machine_egress_days": days,
        "machine_port_calls": calls,
        "machine_api_calls": api_calls,
        "machine_call_reads": reads,
        "machine_inbox_drops": drops,
        "machine_messages": fields,
        "machine_chat_order": order,
        "machine_requests": requests,
    }


def mark_done(conn: sqlite3.Connection, agent_id: str, now: str) -> None:
    """Record that the prune of a deleted agent ended."""
    with transaction(conn):
        conn.execute(
            "UPDATE pipeline_prune SET done_at = ? WHERE agent_id = ?", (now, agent_id)
        )


# ------------------------------------------------------------ the run


class _Run:
    """One prune: the batches, their pace and the report."""

    def __init__(self, db: Database, pause: float) -> None:
        self.db = db
        self.pause = pause
        self.report = PruneReport()
        self.row_pace = Pace(ROW_BATCH, MIN_ROW_BATCH, MAX_ROW_BATCH)
        # The window counts the rows that it reads, not the rows that it
        # deletes: its own pace.
        self.body_pace = Pace(BODY_BATCH, MIN_BODY_BATCH, MAX_BODY_BATCH)
        self.window_pace = Pace(WINDOW_ROWS, MIN_WINDOW_ROWS, MAX_WINDOW_ROWS)

    async def batch(
        self, fn: Callable[..., dict[str, int]], pace: Pace
    ) -> dict[str, int]:
        """Run one batch of ``fn`` with the size of ``pace``, then pause for
        at least the time of the batch."""
        t0 = time.perf_counter()
        counts = await self.db.run(partial(fn, limit=pace.size))
        ms = (time.perf_counter() - t0) * 1000
        pace.adapt(ms)
        self.report.batches += 1
        self.report.max_batch_ms = max(self.report.max_batch_ms, ms)
        self.report.add({k: v for k, v in counts.items() if k != "more"})
        await asyncio.sleep(max(self.pause, ms / 1000))
        return counts

    async def until_empty(self, fn: Callable[..., dict[str, int]], pace: Pace) -> int:
        """Run batches of ``fn`` until one deletes nothing. Return the
        deleted rows."""
        total = 0
        while True:
            counts = await self.batch(fn, pace)
            found = sum(v for k, v in counts.items() if k != "more")
            if not found:
                return total
            total += found

    async def records(self, agent_ids: list[str]) -> None:
        """Delete the invocation records of the deleted agents: one pass
        over the table for all of them."""
        if not agent_ids:
            return
        window = partial(prune_record_window, agent_ids=agent_ids)
        while (await self.batch(window, self.window_pace)).get("more"):
            pass

    async def deleted_agent(self, agent_id: str, now: datetime) -> None:
        """Delete every row of a deleted agent but its invocation records
        (``records``, which runs first), then mark the agent done."""
        await self.until_empty(
            partial(prune_output_batch, agent_id=agent_id), self.row_pace
        )
        await self.until_empty(
            partial(prune_machine_batch, agent_id=agent_id), self.row_pace
        )
        await self.until_empty(
            partial(prune_bodies_batch, agent_id=agent_id), self.body_pace
        )
        await self.db.run(partial(mark_done, agent_id=agent_id, now=now.isoformat()))
        self.report.done_agents.append(agent_id)


def prune_rooms(
    conn: sqlite3.Connection, *, now: datetime, limit: int
) -> dict[str, int]:
    from hagent_app.rooms.store import prune_batch  # noqa: PLC0415 - import cycle

    return prune_batch(conn, now=now, limit=limit)


async def prune(
    db: Database,
    now: datetime,
    *,
    pause: float = PAUSE_SECONDS,
) -> PruneReport:
    """Run each rule in batches until no rows are left to delete. Return
    the counts and the batch times."""
    run = _Run(db, pause)
    started = time.perf_counter()
    doomed = await db.run(deleted_agents)
    await run.records(doomed)
    for agent_id in doomed:
        await run.deleted_agent(agent_id, now)
    # The inbox writes fixed-width times (``inbox.iso``).
    before = (
        (now - timedelta(days=INBOX_DAYS))
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
    )
    await run.until_empty(partial(prune_bodies_batch, before=before), run.body_pace)
    await run.until_empty(
        partial(
            prune_machine_ended_batch,
            before=before,
            drops_before=(now - timedelta(hours=24))
            .astimezone(UTC)
            .isoformat(timespec="microseconds"),
        ),
        run.row_pace,
    )
    while await db.run(partial(message_limits.backfill, kind="room")):  # noqa: ASYNC110
        await asyncio.sleep(pause)
    # The rooms (TASK-268.2): 90 days of messages.
    await run.until_empty(partial(prune_rooms, now=now), run.row_pace)
    run.report.total_ms = (time.perf_counter() - started) * 1000
    return run.report


class AgentRetentionComponent:
    """The background prune of the rows of deleted agents and of the
    machine inbox. The delete of an agent (an ``agents`` event
    ``deleted``) starts a prune after ``DELETE_DELAY_SECONDS``.
    """

    name = "agent_retention"

    def __init__(
        self,
        *,
        events: ChangeEvents | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        first_delay: float = FIRST_DELAY_SECONDS,
        cycle: float = CYCLE_SECONDS,
        delete_delay: float = DELETE_DELAY_SECONDS,
    ) -> None:
        self._events = events
        self._clock = clock
        self._first_delay = first_delay
        self._cycle = cycle
        self._delete_delay = delete_delay
        self._db: Database | None = None
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._unsubscribe: Callable[[], None] | None = None

    async def start(self, ctx: AppContext) -> None:
        self._db = ctx.db
        self._wake = asyncio.Event()
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        self._task = asyncio.create_task(self._loop(), name="agent-retention")

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _on_change(self, event: ChangeEvent) -> None:
        if event.topic == "agents" and event.action == "deleted":
            self._wake.set()

    async def run_once(self) -> PruneReport:
        """Run one prune now."""
        assert self._db is not None  # noqa: S101 - after start
        report = await prune(self._db, self._clock())
        await record_run(self._db, "agent_retention", report.deleted)
        if report.total:
            _LOG.info(
                "agent retention: deleted %s in %d batches (longest %.1f ms)",
                report.deleted,
                report.batches,
                report.max_batch_ms,
            )
        return report

    async def _sleep(self, seconds: float) -> None:
        """Sleep ``seconds``, or until an agent is deleted (then wait
        ``delete_delay``, so that a burst of deletes gives one prune)."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), seconds)
        if self._wake.is_set():
            self._wake.clear()
            await asyncio.sleep(self._delete_delay)

    async def _loop(self) -> None:
        await self._sleep(self._first_delay)
        while True:
            try:
                await self.run_once()
            except Exception:
                _LOG.exception("agent retention: the prune failed")
            await self._sleep(self._cycle)
