"""The retention of the audit and chat rows of agents (TASK-66.16, TASK-214;
moved from ``code/retention.py`` in TASK-255.4).

A machine agent writes rows with no natural end: one audit row for each call
through the channel, also a read, its messages, the messages of the operator
and its invocation rows. The background prune of this module deletes the old
rows in small batches. ``agents/retention.py`` deletes the other rows of
deleted agents and the other inbox items.

Terms:

- **Permitted read**: an audit row with ``code_read = 1``. The executor and
  the channel routes set the flag on a permitted call that changes no HA
  state, writes nothing and is not of an audited tool.
- **Live agent**: an agent row with no ``deleted_at``. An agent of a removed
  kind that nobody deleted is live here.

The rules, with the fields of the ``record_retention`` setting:

- ``tool_audit``, permitted reads: older than ``audit_read_days``, or past
  the newest ``audit_reads_per_agent`` rows of the agent.
- ``invocations`` that ended, and ``code_chat_posts`` (the messages of an
  agent): older than ``chat_days``, or past the newest ``chats_per_agent``
  rows of the agent, for each kind of row. The cap never deletes a row newer
  than ``CAP_FLOOR_DAYS``. The cap never deletes an invocation row that a
  provider call names, so the cost report keeps its paths. A pinned post
  stays.
- ``machine_inbox``, the operator ``message`` and ``answer`` items: the rule
  of the posts, so that the operator side and the agent side of the chat go
  together. A waiting item stays. The files of a deleted item go with the
  next file prune (``machine/files.py``).
- each table above: every row of an agent that is not live. An invocation
  that a provider call names stays until ``chat_days``.

The rule never deletes:

- an audit row of an HA change, of an audited tool that ran:
  these rows have ``code_read = 0``;
- a post that a pin names, and a queued or running invocation;
- the row with the highest ID of a chat table or permitted read. SQLite gives
  the next row
  ``MAX(id) + 1``, so the ID of a deleted top row would come back. The chat
  pages read the rowid of ``invocations``.
- the invocations of a deleted agent of the removed pipeline harness: the
  retention of that harness kept them (``agents/retention.py``).

**No block.** The database has one worker thread (``storage/database.py``).
Each batch is one short write transaction of at most ``BATCH_ROWS`` rows,
and the task sleeps ``PAUSE_SECONDS`` between two batches. So a tool call
or an audit write waits for at most one batch.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from hagent_app.harness.kinds import LEGACY_KIND
from hagent_app.settings.model import DEFAULT_RECORD_RETENTION
from hagent_app.storage import message_limits
from hagent_app.storage.database import transaction
from hagent_app.storage.retention import record_run

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.storage.database import Database

_LOG = logging.getLogger(__name__)

# The most rows that one batch deletes.
BATCH_ROWS = 1000
# Four of the largest legacy requests per transaction, or one larger row.
DENIAL_BATCH_BYTES = 16 * 1024**2
# The pause between two batches, so that other database work runs.
PAUSE_SECONDS = 0.05
# The time from the start of the app to the first prune, and between two.
FIRST_DELAY_SECONDS = 300.0
CYCLE_SECONDS = 3600.0
# A time after each real row time: the cutoff of an agent that is not live.
_ALL = "9999"
# The cap of the invocation rows, the posts and the inbox items never
# deletes a row newer than this.
CAP_FLOOR_DAYS = 8
# Keep a month for investigations, independently of the permitted read setting.
DENIAL_DAYS = 30


@dataclass(frozen=True, slots=True)
class _Kind:
    """One table of the chat rows: its name, its key, its
    time column and the filter of the rows that the rule can delete. The
    ``cap`` filter adds the rows that only the cap must keep."""

    table: str
    key: str
    time: str
    where: str
    cap: str = ""


_KINDS = (
    _Kind(
        "invocations",
        "id",
        "created_at",
        "status NOT IN ('queued', 'running')",
        # The cost report reads the path of the invocation of each provider
        # call: the cap keeps each invocation that a provider call names.
        " AND NOT EXISTS (SELECT 1 FROM provider_calls p"
        " WHERE p.invocation_id = invocations.id)",
    ),
    _Kind(
        "code_chat_posts",
        "id",
        "created_at",
        message_limits.CHAT_REMOVABLE,
    ),
    # The operator side of the chat of a machine agent (TASK-210.16): its
    # messages and answers are inbox items. A waiting item stays.
    _Kind(
        "machine_inbox",
        "id",
        "created_at",
        "kind IN ('message', 'answer') AND state NOT IN ('queued', 'leased')",
    ),
)


@dataclass(frozen=True, slots=True)
class Policy:
    """The limits of the prune: the fields of the ``record_retention``
    setting."""

    audit_read_days: int
    audit_reads_per_agent: int
    chat_days: int
    chats_per_agent: int

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> Policy:
        """The policy of the setting values. A missing value takes its
        default."""
        merged = dict(DEFAULT_RECORD_RETENTION)
        for name, value in values.items():
            if name in merged and isinstance(value, int) and value > 0:
                merged[name] = value
        return cls(**{f.name: merged[f.name] for f in fields(cls)})


@dataclass(slots=True)
class PruneReport:
    """The result of one prune: the deleted rows of each kind, the batch
    count and the time of the longest batch."""

    deleted: dict[str, int] = field(default_factory=dict)
    batches: int = 0
    max_batch_ms: float = 0.0
    total_ms: float = 0.0

    def add(self, kind: str, count: int) -> None:
        if count:
            self.deleted[kind] = self.deleted.get(kind, 0) + count

    @property
    def total(self) -> int:
        return sum(self.deleted.values())


# ------------------------------------------------------------ helpers


def _live_agents(conn: sqlite3.Connection) -> set[str]:
    return {
        r[0] for r in conn.execute("SELECT id FROM agents WHERE deleted_at IS NULL")
    }


def _max_id(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f"SELECT MAX(id) FROM {table}").fetchone()  # noqa: S608 - fixed names
    return int(row[0] or 0)


def _delete_ids(conn: sqlite3.Connection, table: str, ids: list[int]) -> int:
    """Delete the rows ``ids``, but never the row with the highest ID."""
    top = _max_id(conn, table)
    doomed = [i for i in ids if i != top]
    if not doomed:
        return 0
    cur = conn.execute(
        f"DELETE FROM {table} WHERE id IN (SELECT value FROM json_each(?))",  # noqa: S608 - fixed names
        (json.dumps(doomed),),
    )
    return cur.rowcount


def audit_agents(conn: sqlite3.Connection) -> list[str]:
    """The agents with permitted reads in tool_audit. Each step is one seek
    in the partial index, so the count of rows does not matter."""
    found: list[str] = []
    last = ""
    while True:
        row = conn.execute(
            "SELECT MIN(agent_id) FROM tool_audit WHERE code_read = 1 AND agent_id > ?",
            (last,),
        ).fetchone()
        if row is None or row[0] is None:
            return found
        last = str(row[0])
        found.append(last)


# ------------------------------------------------------------ the audit


def audit_cutoff(
    conn: sqlite3.Connection, agent_id: str, before: str, keep: int
) -> tuple[str, bool]:
    """The cutoff of the permitted reads of an agent: the time, and True
    when a row at that time goes too. A row goes when it is older than
    ``before`` or past the newest ``keep`` rows of the agent."""
    row = conn.execute(
        "SELECT created_at FROM tool_audit WHERE code_read = 1 AND agent_id = ?"
        " ORDER BY created_at DESC LIMIT 1 OFFSET ?",
        (agent_id, keep),
    ).fetchone()
    if row is not None and str(row[0]) >= before:
        return str(row[0]), True
    return before, False


def prune_audit_batch(
    conn: sqlite3.Connection, agent_id: str, cutoff: tuple[str, bool]
) -> int:
    """Delete one batch of the permitted reads of an agent by ``cutoff``
    (``audit_cutoff``). Return the count."""
    at, inclusive = cutoff
    compare = "<=" if inclusive else "<"
    with transaction(conn):
        ids = [
            int(r[0])
            for r in conn.execute(
                "SELECT id FROM tool_audit WHERE code_read = 1 AND agent_id = ?"  # noqa: S608 - fixed SQL
                f" AND created_at {compare} ? ORDER BY created_at LIMIT ?",
                (agent_id, at, BATCH_ROWS),
            )
        ]
        return _delete_ids(conn, "tool_audit", ids)


def _denials(
    conn: sqlite3.Connection, before: str, cursor: tuple[str, int]
) -> tuple[int, tuple[str, int] | None]:
    """Page through the decision index. Limit rows examined as well as deletes."""
    with transaction(conn):
        rows = conn.execute(
            "SELECT created_at,id,octet_length(request), created_at < ? OR NOT EXISTS"
            " (SELECT 1 FROM agents WHERE agents.id=tool_audit.agent_id AND"
            " deleted_at IS NULL)"
            " FROM tool_audit WHERE decision='denied' AND (created_at,id) > (?,?)"
            " ORDER BY created_at,id LIMIT ?",
            (before, *cursor, BATCH_ROWS),
        )
        doomed: list[tuple[int]] = []
        size = 0
        resume = None
        for index, (created, ident, length, expired) in enumerate(rows, 1):
            if expired:
                if doomed and size + length > DENIAL_BATCH_BYTES:
                    resume = cursor
                    break
                doomed.append((ident,))
                size += length
            cursor = (created, ident)
            if size >= DENIAL_BATCH_BYTES or index == BATCH_ROWS:
                resume = cursor
                break
        rows.close()
        conn.executemany("DELETE FROM tool_audit WHERE id=?", doomed)
        return len(doomed), resume


# ------------------------------------------------------------ the chat


def _agents_of(conn: sqlite3.Connection, table: str) -> list[str]:
    """The agents with rows in ``table``. Each step is one seek in an index
    that starts with ``agent_id``."""
    found: list[str] = []
    last = ""
    while True:
        row = conn.execute(
            f"SELECT MIN(agent_id) FROM {table} WHERE agent_id > ?",  # noqa: S608 - fixed names
            (last,),
        ).fetchone()
        if row is None or row[0] is None:
            return found
        last = str(row[0])
        found.append(last)


def chat_agents(conn: sqlite3.Connection) -> list[str]:
    """The agents with chat rows: each agent with posts or inbox items, and
    each deleted agent that still has invocation rows. The first prune after
    a delete takes the posts of the agent, but the invocations that a
    provider call names stay until ``chat_days``. So the later prunes must
    still find the agent."""
    found = set(_agents_of(conn, "code_chat_posts"))
    found.update(_agents_of(conn, "machine_inbox"))
    found.update(_agents_of(conn, "code_pins"))
    found.update(
        r[0]
        for r in conn.execute(
            "SELECT a.id FROM agents a WHERE a.deleted_at IS NOT NULL"
            " AND a.kind != ? AND EXISTS (SELECT 1 FROM invocations i"
            " WHERE i.agent_id = a.id)",
            (LEGACY_KIND,),
        )
    )
    return sorted(found)


def chat_cutoff(  # noqa: PLR0913 - one value for each cutoff
    conn: sqlite3.Connection,
    kind: _Kind,
    agent_id: str,
    *,
    before: str,
    keep: int,
    floor: str,
) -> str:
    """The cap cutoff of the rows of ``kind`` of an agent: a row at that time
    or older goes, unless the ``cap`` filter of the kind keeps it. It is the
    time of the newest row past the newest ``keep`` rows, but never after
    ``floor``. An empty text when the cap deletes no row."""
    row = conn.execute(
        f"SELECT {kind.time} FROM {kind.table} WHERE agent_id = :agent"  # noqa: S608 - fixed names
        f" AND {kind.where} ORDER BY {kind.time} DESC LIMIT 1 OFFSET :keep",
        {"agent": agent_id, "keep": keep},
    ).fetchone()
    if row is None:
        return ""
    cut = min(str(row[0]), floor)
    return cut if cut > before else ""


def _pins(
    conn: sqlite3.Connection, agent: str, before: str, report: PruneReport
) -> int:
    """Delete replies first. A pin with many replies takes several batches."""
    with transaction(conn):
        if before == _ALL:
            rows = conn.execute(
                "SELECT id FROM code_pins WHERE agent_id=? LIMIT ?", (agent, BATCH_ROWS)
            )
        else:
            rows = conn.execute(
                "SELECT id FROM code_pins WHERE agent_id=? AND unpinned_at<? LIMIT ?",
                (agent, before, BATCH_ROWS),
            )
        ids = json.dumps([r[0] for r in rows])
        replies = conn.execute(
            "DELETE FROM code_pin_replies WHERE id IN (SELECT id FROM code_pin_replies"
            " WHERE pin_id IN (SELECT value FROM json_each(?)) LIMIT ?)",
            (ids, BATCH_ROWS),
        ).rowcount
        pins = conn.execute(
            "DELETE FROM code_pins WHERE id IN (SELECT value FROM json_each(?) LIMIT ?)"
            " AND NOT EXISTS (SELECT 1 FROM code_pin_replies WHERE"
            " pin_id=code_pins.id)",
            (ids, BATCH_ROWS - replies),
        ).rowcount
    report.add("code_pin_replies", replies)
    report.add("code_pins", pins)
    return replies + pins


def prune_chat_batch(
    conn: sqlite3.Connection, kind: _Kind, agent_id: str, age: str, cap: str
) -> int:
    """Delete one batch of the rows of ``kind`` of an agent: each row older
    than ``age``, and each row at ``cap`` or older that the ``cap`` filter
    lets go. Return the count."""
    with transaction(conn):
        keys = [
            r[0]
            for r in conn.execute(
                f"SELECT {kind.key} FROM {kind.table} WHERE agent_id = :agent"  # noqa: S608 - fixed names
                f" AND {kind.where} AND ({kind.time} < :age"
                f" OR ({kind.time} <= :cap{kind.cap}))"
                # The top rowid stays: SQLite gives the next row MAX(rowid)
                # + 1, and the chat pages read the rowid (review N7).
                f" AND (:uuid OR rowid < (SELECT MAX(rowid) FROM {kind.table}))"
                f" ORDER BY {kind.time} LIMIT :rows",
                {
                    "agent": agent_id,
                    "age": age,
                    "cap": cap,
                    "rows": BATCH_ROWS,
                    "uuid": kind.table == "code_chat_posts",
                },
            )
        ]
        if not keys:
            return 0
        return conn.execute(
            f"DELETE FROM {kind.table} WHERE {kind.key} IN"  # noqa: S608 - fixed names
            " (SELECT value FROM json_each(?))",
            (json.dumps(keys),),
        ).rowcount


# ------------------------------------------------------------ the run


def _cutoff(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).isoformat()


async def _prune_chat(  # noqa: PLR0913 - the parts of the run
    db: Database,
    policy: Policy,
    now: datetime,
    *,
    live: set[str],
    batch: Callable[[Callable[[sqlite3.Connection], int]], Awaitable[int]],
    report: PruneReport,
) -> None:
    """The invocation rows, the posts and the operator items: one rule for
    each kind (``_KINDS``)."""
    chat_before = _cutoff(now, policy.chat_days)
    floor = _cutoff(now, CAP_FLOOR_DAYS)
    while await batch(message_limits.backfill):
        pass
    for agent_id in await db.run(chat_agents):
        pins = partial(
            _pins,
            agent=agent_id,
            before=chat_before if agent_id in live else _ALL,
            report=report,
        )
        while await batch(pins):
            pass
        while count := await batch(partial(message_limits.prune_chat, agent=agent_id)):
            report.add("code_chat_posts", count)
        for kind in _KINDS:
            rule = kind
            if agent_id in live:
                age = chat_before
                cap = await db.run(
                    partial(
                        chat_cutoff,
                        kind=rule,
                        agent_id=agent_id,
                        before=chat_before,
                        keep=policy.chats_per_agent,
                        floor=floor,
                    )
                )
            else:
                # Each row of an agent that is not live goes, but the cost
                # report keeps the invocations of its provider calls up to
                # chat_days.
                age, cap = chat_before, _ALL
            if agent_id not in live and rule.table == "code_chat_posts":
                rule = _Kind(rule.table, rule.key, rule.time, "1")
            step = partial(
                prune_chat_batch, kind=rule, agent_id=agent_id, age=age, cap=cap
            )
            while count := await batch(step):
                report.add(rule.table, count)


async def prune(
    db: Database,
    policy: Policy,
    now: datetime,
    *,
    pause: float = PAUSE_SECONDS,
) -> PruneReport:
    """Run each rule in batches until no rows are left to delete. Return
    the counts and the batch times."""
    report = PruneReport()
    started = time.perf_counter()

    async def batch[R](fn: Callable[[sqlite3.Connection], R]) -> R:
        t0 = time.perf_counter()
        result = await db.run(fn)
        ms = (time.perf_counter() - t0) * 1000
        report.batches += 1
        report.max_batch_ms = max(report.max_batch_ms, ms)
        await asyncio.sleep(pause)
        return result

    live = await db.run(_live_agents)
    audit_before = _cutoff(now, policy.audit_read_days)

    cursor: tuple[str, int] | None = ("", 0)
    while cursor is not None:
        deleted, cursor = await batch(
            partial(_denials, before=_cutoff(now, DENIAL_DAYS), cursor=cursor)
        )
        report.add("tool_audit", deleted)
    while removed := await batch(
        lambda c: (
            c.execute(
                "DELETE FROM audit_denials WHERE rowid IN (SELECT rowid FROM"
                " audit_denials"
                " WHERE day < ? OR NOT EXISTS (SELECT 1 FROM agents WHERE"
                " agents.id=audit_denials.agent_id"
                " AND deleted_at IS NULL) LIMIT ?)",
                (now.date().isoformat(), BATCH_ROWS),
            ).rowcount
        )
    ):
        report.add("audit_denials", removed)

    # The permitted reads in tool_audit.
    for agent_id in await db.run(audit_agents):
        is_live = agent_id in live
        cutoff = await db.run(
            partial(
                audit_cutoff,
                agent_id=agent_id,
                before=audit_before if is_live else _ALL,
                keep=policy.audit_reads_per_agent if is_live else 0,
            )
        )
        step = partial(prune_audit_batch, agent_id=agent_id, cutoff=cutoff)
        while count := await batch(step):
            report.add("tool_audit", count)

    await _prune_chat(db, policy, now, live=live, batch=batch, report=report)
    report.total_ms = (time.perf_counter() - started) * 1000
    return report


class RecordRetentionComponent:
    """The background prune of the audit and chat rows of agents.

    ``policy`` returns the values of the ``record_retention`` setting. The
    component reads it at each prune, so a change applies at the next one.
    """

    name = "record_retention"

    def __init__(
        self,
        policy: Callable[[], Mapping[str, Any]],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        first_delay: float = FIRST_DELAY_SECONDS,
        cycle: float = CYCLE_SECONDS,
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._first_delay = first_delay
        self._cycle = cycle
        self._db: Database | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self, ctx: AppContext) -> None:
        self._db = ctx.db
        self._task = asyncio.create_task(self._loop(), name="record-retention")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def run_once(self) -> PruneReport:
        """Run one prune now."""
        assert self._db is not None  # noqa: S101 - after start
        report = await prune(
            self._db, Policy.from_values(self._policy()), self._clock()
        )
        await record_run(self._db, "record_retention", report.deleted)
        if report.total:
            _LOG.info(
                "record retention: deleted %s in %d batches (longest %.1f ms)",
                report.deleted,
                report.batches,
                report.max_batch_ms,
            )
        return report

    async def _loop(self) -> None:
        await asyncio.sleep(self._first_delay)
        while True:
            try:
                await self.run_once()
            except Exception:
                _LOG.exception("record retention: the prune failed")
            await asyncio.sleep(self._cycle)
