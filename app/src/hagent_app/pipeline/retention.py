"""The retention of the pipeline rows (TASK-219).

A pipeline turn holds its model messages and its tool results: about 1 MB
for a turn with many tool calls. Before TASK-219 no rule deleted these rows.
The turns of deleted agents filled most of a 12 GB database. The background
prune of this module deletes them in small batches, as the code retention
does for code agents (``code/retention.py``, design-code-first 10.2).

Terms:

- **Live agent**: an agent row with no ``deleted_at``.
- **Pipeline rows**: the rows of the turn runtime and its records: the
  tables in "Deleted agent" below.
- **Prune state**: the table ``pipeline_prune``, one row for each deleted
  agent. ``records_next`` is the next rowid of ``invocation_records`` that
  the prune reads. ``done_at`` is set when the prune found no pipeline row
  of the agent; the prune then skips the agent.

**Deleted agent.** The prune deletes every row of a deleted agent in:

- ``turn_tool_calls``, ``turn_compactions`` and ``turns``;
- ``history_entries``, then ``history_epochs``;
- ``search_passages`` of the collections ``history`` and ``conversation``
  (the search index of its history; the delete triggers clear the
  full-text index);
- ``invocation_records`` (no index on ``agent_id``: the prune reads the
  table in rowid windows, one pass for all deleted agents of a prune);
- ``rule_backtest_cases``, then ``rule_backtests``;
- ``rule_trials``;
- ``output_writes`` (before TASK-219 the delete of the agent removed them
  in one statement).
- ``machine_inbox``, ``machine_inbox_drops``, ``machine_messages``,
  ``machine_options``, ``machine_requests`` and ``machine_wake_marks``: the
  inbox, the messages, the harness requests and the mark of the definition
  wake of a machine agent (TASK-210.16, TASK-210.17, TASK-210.34).
  The pin store keeps the text of a message (``code_chat_posts``): the code
  retention deletes it.
- the tables of ``TRACE_TABLES``: the spans of a machine agent and their
  message store (TASK-210.18). ``machine/traces.py`` deletes the old spans
  of a live agent.

These rows of a deleted agent stay:

- ``agents`` and ``agent_versions``: the design keeps the agent row and its
  versions for history (design section 7).
- ``invocations`` and ``provider_calls``: the Report tab and the cost
  report read the path and the cost of each run, and the budgets read the
  cost of each day.
- ``tool_audit``: the audit trail of HA changes. The code retention
  deletes only the permitted reads of code agents.
- ``scheduler_runs`` and ``scheduler_events``: the scheduler deletes them
  after its own retention (``scheduler.retention_days``).
- ``rules``, ``rule_versions``, ``rule_stats``, ``pipeline_versions`` and
  ``pipeline_rollbacks``: small rows, one for each change.
- ``knowledge_stores`` and their items: the person chose at the delete to
  keep or delete the private store. The prune of ``knowledge/prune.py``
  removes a deleted store (TASK-221).
- ``search_embeddings``: the vectors are keyed by the hash of a text, and
  other passages can share them.
- the ``code_*`` tables: the code retention deletes them.

**Live agent.** The setting ``pipeline_retention`` (a harness setting of
the pipeline harness) has two fields. A turn of a live agent goes, with its
tool calls and compactions, when it started more than ``turn_days`` ago, or
when it is past the newest ``turns_per_agent`` turns of its agent. The
rule never deletes:

- a running turn;
- the newest turn of the agent;
- by the cap, a turn of the last ``CAP_FLOOR_DAYS`` days.

**Machine inbox (TASK-210.16).** An inbox item that ended (``acked``,
``expired`` or ``failed``) goes ``INBOX_DAYS`` after its end. An operator
``message`` or ``answer`` item is the operator side of the chat: it follows
the rule of the agent posts in the code retention (``code/retention.py``),
not this rule. A drop count goes after 24 hours. The machine fields of a
message whose post the code retention deleted go too. A harness request
goes with the post of its card (TASK-210.17). The pin of an open request
keeps the post, and a request expires after 7 days.

The history entries and the epochs of a live agent stay: they are the
memory of the agent, and they are small. An entry can name a pruned turn.
``memory.read_turn`` then answers ``turn_pruned``. The invocation row
stays, so the Report keeps the run with its path and cost. A backtest of a
run whose turn is gone reads its context live, as for a run without a
record.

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

from hagent_app.settings.model import DEFAULT_PIPELINE_RETENTION
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.storage.database import Database

_LOG = logging.getLogger(__name__)

# The time of one batch that the pacer aims at.
TARGET_BATCH_MS = 100.0
# The least pause between two batches.
PAUSE_SECONDS = 0.05
# The turns of the first batch, and the bounds of the adaptive size. One
# turn can hold about 1 MB.
TURN_BATCH = 8
MIN_TURN_BATCH = 1
MAX_TURN_BATCH = 64
# The rows of the first batch of the small-row tables, and the bounds.
ROW_BATCH = 500
# The machine inbox (TASK-210.16): ended items stay this many days.
INBOX_DAYS = 30
# The machine tables of an agent, deleted with the agent.
MACHINE_TABLES = (
    "machine_inbox",
    "machine_inbox_drops",
    "machine_messages",
    "machine_options",
    "machine_files",
    "machine_requests",
    "machine_wake_marks",
    "machine_states",
    "machine_state_marks",
    "machine_holds",
    "machine_steps",
    "machine_egress",
    "machine_egress_days",
    "machine_port_calls",
    "machine_port_optins",
)
# The trace tables of an agent (TASK-210.18), deleted with the agent. The
# references of a span go with it.
TRACE_TABLES = (
    "machine_spans",
    "machine_model_messages",
    "machine_traces",
    "machine_span_counts",
    "machine_trace_usage",
)
MIN_ROW_BATCH = 20
MAX_ROW_BATCH = 2000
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
# The cap never deletes a turn newer than this: the Report and the run
# traces of the last day stay whole.
CAP_FLOOR_DAYS = 1
# A time after each real row time: the cutoff of a deleted agent.
_ALL = "9999"
# The collections of the search index that hold the history of an agent.
_HISTORY_COLLECTIONS = ("history", "conversation")


@dataclass(frozen=True, slots=True)
class Policy:
    """The limits of the prune: the fields of the ``pipeline_retention``
    setting."""

    turn_days: int
    turns_per_agent: int

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> Policy:
        """The policy of the setting values. A missing value takes its
        default."""
        merged = dict(DEFAULT_PIPELINE_RETENTION)
        for name, value in values.items():
            if name in merged and isinstance(value, int) and value > 0:
                merged[name] = value
        return cls(
            turn_days=merged["turn_days"], turns_per_agent=merged["turns_per_agent"]
        )


@dataclass(slots=True)
class Pace:
    """The adaptive size of the batches of one kind."""

    size: int
    low: int
    high: int

    def adapt(self, ms: float) -> None:
        """Halve the size after a slow batch, double it after a fast one."""
        if ms > TARGET_BATCH_MS:
            self.size = max(self.low, self.size // 2)
        elif ms < TARGET_BATCH_MS / 4:
            self.size = min(self.high, self.size * 2)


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


# ------------------------------------------------------------ the turns


def _ids(rows: list[str] | list[int]) -> str:
    return json.dumps(rows)


def newest_turn(conn: sqlite3.Connection, agent_id: str) -> str:
    """The ID of the newest turn of the agent, or an empty text."""
    row = conn.execute(
        "SELECT id FROM turns WHERE agent_id = ? ORDER BY started_at DESC, rowid DESC"
        " LIMIT 1",
        (agent_id,),
    ).fetchone()
    return "" if row is None else str(row[0])


def cap_time(conn: sqlite3.Connection, agent_id: str, keep: int, floor: str) -> str:
    """The time at or before which the cap deletes the turns of an agent:
    the start of the newest turn past the newest ``keep``, but never after
    ``floor``. An empty text when the cap deletes no turn."""
    row = conn.execute(
        "SELECT started_at FROM turns WHERE agent_id = ? ORDER BY started_at DESC"
        " LIMIT 1 OFFSET ?",
        (agent_id, keep),
    ).fetchone()
    if row is None:
        return ""
    return min(str(row[0]), floor)


# The bound ``started_at <= ?`` (the later of the two times) gives SQLite a
# range on the index ``turns_agent_started``. With only the ``OR`` it reads
# every turn of the agent, also in the hourly prune that finds no turn.
TURN_BATCH_SQL = (
    "SELECT id FROM turns WHERE agent_id = ? AND started_at <= ?"
    " AND (started_at < ? OR started_at <= ?)"
    " AND status != 'running' AND id != ?"
    " ORDER BY started_at LIMIT ?"
)


def prune_turn_batch(  # noqa: PLR0913 - one value for each bound
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    before: str,
    through: str,
    keep: str,
    limit: int,
) -> dict[str, int]:
    """Delete the next ``limit`` turns of an agent that started before
    ``before`` or at ``through`` or earlier, with their tool calls and
    compactions. A running turn and the turn ``keep`` stay. Return the
    deleted rows of each table.

    The tool calls and the compactions go first, in their own statements:
    the foreign keys would delete them with the turns too, but the counts
    then do not show them."""
    with transaction(conn):
        ids = [
            str(r[0])
            for r in conn.execute(
                TURN_BATCH_SQL,
                (agent_id, max(before, through), before, through, keep, limit),
            )
        ]
        if not ids:
            return {}
        doomed = _ids(ids)
        calls = conn.execute(
            "DELETE FROM turn_tool_calls WHERE turn_id IN"
            " (SELECT value FROM json_each(?))",
            (doomed,),
        ).rowcount
        compactions = conn.execute(
            "DELETE FROM turn_compactions WHERE turn_id IN"
            " (SELECT value FROM json_each(?))",
            (doomed,),
        ).rowcount
        turns = conn.execute(
            "DELETE FROM turns WHERE id IN (SELECT value FROM json_each(?))",
            (doomed,),
        ).rowcount
    return {
        "turns": turns,
        "turn_tool_calls": calls,
        "turn_compactions": compactions,
    }


# ------------------------------------------------------- deleted agents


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


def prune_history_batch(
    conn: sqlite3.Connection, agent_id: str, *, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` history entries of a deleted agent. When
    none is left, delete its epochs (the entries name them)."""
    with transaction(conn):
        entries = _delete_rowids(
            conn,
            "history_entries",
            "SELECT rowid FROM history_entries WHERE agent_id = ? LIMIT ?",
            (agent_id, limit),
        )
        if entries:
            return {"history_entries": entries}
        epochs = _delete_rowids(
            conn,
            "history_epochs",
            "SELECT rowid FROM history_epochs WHERE agent_id = ? LIMIT ?",
            (agent_id, limit),
        )
    return {"history_epochs": epochs}


def prune_passage_batch(
    conn: sqlite3.Connection, agent_id: str, *, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` history passages of a deleted agent from
    the search index."""
    with transaction(conn):
        count = _delete_rowids(
            conn,
            "search_passages",
            "SELECT id FROM search_passages WHERE collection IN"
            " (SELECT value FROM json_each(?)) AND agent_id = ? LIMIT ?",
            (_ids(list(_HISTORY_COLLECTIONS)), agent_id, limit),
        )
    return {"search_passages": count}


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


def prune_rule_batch(
    conn: sqlite3.Connection, agent_id: str, *, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` rows of the backtest cases, the trials and
    the output writes of a deleted agent. When no case is left, delete its
    backtests (the cases name them)."""
    with transaction(conn):
        cases = _delete_rowids(
            conn,
            "rule_backtest_cases",
            "SELECT rowid FROM rule_backtest_cases WHERE backtest_id IN"
            " (SELECT id FROM rule_backtests WHERE agent_id = ?) LIMIT ?",
            (agent_id, limit),
        )
        backtests = 0
        if not cases:
            backtests = _delete_rowids(
                conn,
                "rule_backtests",
                "SELECT rowid FROM rule_backtests WHERE agent_id = ? LIMIT ?",
                (agent_id, limit),
            )
        trials = _delete_rowids(
            conn,
            "rule_trials",
            "SELECT rowid FROM rule_trials WHERE rule_id IN"
            " (SELECT id FROM rules WHERE agent_id = ?) AND agent_id = ? LIMIT ?",
            (agent_id, agent_id, limit),
        )
        writes = _delete_rowids(
            conn,
            "output_writes",
            "SELECT rowid FROM output_writes WHERE agent_id = ? LIMIT ?",
            (agent_id, limit),
        )
    return {
        "rule_backtest_cases": cases,
        "rule_backtests": backtests,
        "rule_trials": trials,
        "output_writes": writes,
    }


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
        requests = _delete_rowids(
            conn,
            "machine_requests",
            "SELECT r.rowid FROM machine_requests r WHERE r.state != 'open'"
            " AND NOT EXISTS (SELECT 1 FROM code_chat_posts p"
            " WHERE p.id = r.message_id) LIMIT ?",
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
    return {
        "machine_inbox": items,
        "machine_states": states,
        "machine_egress": egress,
        "machine_egress_days": days,
        "machine_port_calls": calls,
        "machine_inbox_drops": drops,
        "machine_messages": fields,
        "machine_requests": requests,
    }


def mark_done(conn: sqlite3.Connection, agent_id: str, now: str) -> None:
    """Record that the prune found no pipeline row of a deleted agent."""
    with transaction(conn):
        conn.execute(
            "UPDATE pipeline_prune SET done_at = ? WHERE agent_id = ?", (now, agent_id)
        )


def _live_agents(conn: sqlite3.Connection) -> list[str]:
    return [
        str(r[0])
        for r in conn.execute(
            "SELECT id FROM agents WHERE deleted_at IS NULL ORDER BY id"
        )
    ]


# ------------------------------------------------------------ the run


class _Run:
    """One prune: the batches, their pace and the report."""

    def __init__(self, db: Database, pause: float) -> None:
        self.db = db
        self.pause = pause
        self.report = PruneReport()
        self.turn_pace = Pace(TURN_BATCH, MIN_TURN_BATCH, MAX_TURN_BATCH)
        self.row_pace = Pace(ROW_BATCH, MIN_ROW_BATCH, MAX_ROW_BATCH)
        # The window counts the rows that it reads, not the rows that it
        # deletes: its own pace.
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
        """Delete every pipeline row of a deleted agent but its invocation
        records (``records``, which runs first)."""
        found = await self.until_empty(
            partial(
                prune_turn_batch, agent_id=agent_id, before=_ALL, through="", keep=""
            ),
            self.turn_pace,
        )
        found += await self.until_empty(
            partial(prune_history_batch, agent_id=agent_id), self.row_pace
        )
        found += await self.until_empty(
            partial(prune_passage_batch, agent_id=agent_id), self.row_pace
        )
        found += await self.until_empty(
            partial(prune_rule_batch, agent_id=agent_id), self.row_pace
        )
        found += await self.until_empty(
            partial(prune_machine_batch, agent_id=agent_id), self.row_pace
        )
        # A running turn stays until it ends: the next prune takes it.
        left = await self.db.run(
            lambda c: c.execute(
                "SELECT 1 FROM turns WHERE agent_id = ? LIMIT 1", (agent_id,)
            ).fetchone()
        )
        if left is None:
            await self.db.run(
                partial(mark_done, agent_id=agent_id, now=now.isoformat())
            )
            self.report.done_agents.append(agent_id)
        elif found:
            _LOG.info(
                "pipeline retention: agent %s keeps a running turn or run", agent_id
            )

    async def live_agent(self, agent_id: str, policy: Policy, now: datetime) -> None:
        """Delete the turns of a live agent past the age or the cap."""
        before = (now - timedelta(days=policy.turn_days)).isoformat()
        floor = (now - timedelta(days=CAP_FLOOR_DAYS)).isoformat()
        keep = await self.db.run(partial(newest_turn, agent_id=agent_id))
        if not keep:
            return
        through = await self.db.run(
            partial(
                cap_time, agent_id=agent_id, keep=policy.turns_per_agent, floor=floor
            )
        )
        await self.until_empty(
            partial(
                prune_turn_batch,
                agent_id=agent_id,
                before=before,
                through=through,
                keep=keep,
            ),
            self.turn_pace,
        )


async def prune(
    db: Database,
    policy: Policy,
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
    await run.until_empty(
        partial(
            prune_machine_ended_batch,
            # The inbox writes fixed-width times (``inbox.iso``).
            before=(now - timedelta(days=INBOX_DAYS))
            .astimezone(UTC)
            .isoformat(timespec="microseconds"),
            drops_before=(now - timedelta(hours=24))
            .astimezone(UTC)
            .isoformat(timespec="microseconds"),
        ),
        run.row_pace,
    )
    for agent_id in await db.run(_live_agents):
        await run.live_agent(agent_id, policy, now)
    run.report.total_ms = (time.perf_counter() - started) * 1000
    return run.report


class PipelineRetentionComponent:
    """The background prune of the pipeline rows.

    ``policy`` returns the values of the ``pipeline_retention`` setting. The
    component reads it at each prune, so a change applies at the next one.
    The delete of an agent (an ``agents`` event ``deleted``) starts a prune
    after ``DELETE_DELAY_SECONDS``.
    """

    name = "pipeline_retention"

    def __init__(  # noqa: PLR0913 - the timing of the loop is for the tests
        self,
        policy: Callable[[], Mapping[str, Any]],
        *,
        events: ChangeEvents | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        first_delay: float = FIRST_DELAY_SECONDS,
        cycle: float = CYCLE_SECONDS,
        delete_delay: float = DELETE_DELAY_SECONDS,
    ) -> None:
        self._policy = policy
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
        self._task = asyncio.create_task(self._loop(), name="pipeline-retention")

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
        report = await prune(
            self._db, Policy.from_values(self._policy()), self._clock()
        )
        if report.total:
            _LOG.info(
                "pipeline retention: deleted %s in %d batches (longest %.1f ms)",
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
                _LOG.exception("pipeline retention: the prune failed")
            await self._sleep(self._cycle)
