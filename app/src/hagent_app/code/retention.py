"""The retention of the audit and trace rows of code agents (TASK-66.16,
TASK-214).

A code agent writes rows with no natural end: one audit row for each call
from its code, also a read (design-code-first 10.2), one turn row for each
conversation turn, and a trace index of the tool calls of each turn. The
background prune of this module deletes the old rows in small batches.

Terms:

- **Permitted read**: an audit row with ``code_read = 1``. The executor
  sets the flag on a permitted call from code that changes no HA state,
  writes nothing and is not of an audited tool (``tools/executor.py``).
- **Legacy read**: a permitted read from code that the app wrote before
  migration ``20261209024912``, without the flag. The prune finds it by
  its tool name (``LEGACY_READ_TOOLS``).
- **Live agent**: an agent row with no ``deleted_at``.
- **Prune marks**: the table ``code_retention``, one row for each agent.
  Each turn with an ID up to ``turns_through`` is deleted, or a pin keeps
  it. Each turn up to ``calls_through`` has no tool call index any more.

The rules, with the fields of the ``code_retention`` setting:

- ``tool_audit``, permitted reads: older than ``audit_read_days``, or
  past the newest ``audit_reads_per_agent`` rows of the agent. A service
  call on the read path counts as a read. A would-be write that shadow mode
  records does not (``ToolExecutor._record_shadow``).
- ``tool_audit``, legacy reads: older than ``audit_read_days``.
- A call of ``llm.ask`` or ``llm.decide`` from code is a read
  (TASK-214): it changes no HA state, and ``provider_calls`` keeps its
  cost.
- ``code_turn_tool_calls``: the turn started more than ``trace_days``
  ago, or the turn goes.
- ``code_goal_outcomes`` (TASK-224): the verdicts of the goal verifier and
  the reviews of the trajectory judge go with their turn.
- ``code_turns``, with ``code_turn_chats`` and the turn row of
  ``invocations``: older than ``turn_days``, or past the newest
  ``turns_per_agent`` turns of the agent.
- ``code_shadow_writes``: older than ``shadow_write_days``. The
  ``dry_run`` audit row of a would-be write goes with the last shadow row
  of its call that names it (TASK-214).
- ``code_invocations``, the **other invocation rows** of a code agent (each
  row of ``invocations`` that is not a turn row and is not queued or
  running: events, tests, chats) and the **free posts** of
  ``code_chat_posts`` (posts with no turn): the turn rule, by row kind.
  The cap never deletes a row newer than ``CAP_FLOOR_DAYS``: the readers of
  the app look back at most 7 days (the fingerprint counts of
  ``logs.errors``). The cap never deletes an invocation row that a provider
  call names, so the cost report keeps its paths. A pinned post stays. The
  posts of a turn and the chat messages that it answered
  (``code_turn_chats``) go with the turn (TASK-214).
- ``machine_inbox``, the operator ``message`` and ``answer`` items of a
  machine agent (TASK-210.16): the rule of the free posts, so that the
  operator side and the agent side of the chat go together. A waiting
  item stays. The pipeline retention deletes the other ended items after
  ``INBOX_DAYS``, and the files of a deleted item go with the next file
  prune (``machine/files.py``).
- ``code_fingerprints``: the blocked rows of an agent past the newest
  ``MAX_BLOCKED_FINGERPRINTS``.
- each table above, and ``code_wakes``: every row of an agent that is not
  live.

The rule never deletes:

- an audit row of an HA change, of an audited (``manage``) tool or of a
  denied call: these rows have ``code_read = 0``;
- a running turn, the newest turn of a live agent (the per-agent turn
  number counts on from it), or a turn that a pin names;
- a post that a pin names, and a queued or running invocation;
- the row with the highest ID of a table: SQLite gives the next row
  ``MAX(id) + 1``, so the ID of a deleted top row would come back. For the
  other row kinds, the rule keeps the row with the highest rowid: the chat
  pages read the rowid of ``invocations``.

A code agent that is not live keeps its row in ``code_retention`` while it
has invocation rows. So the prune finds the agent until the invocations
that a provider call names go after ``turn_days``.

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

from hagent_app.code import turn_rows
from hagent_app.harness.turns import TURN_SOURCE_LIKE
from hagent_app.settings.model import DEFAULT_CODE_RETENTION
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.storage.database import Database

_LOG = logging.getLogger(__name__)

# The most rows that one batch deletes from tool_audit or
# code_shadow_writes, or reads from tool_audit in the legacy pass.
BATCH_ROWS = 1000
# The most turns that one batch deletes. The tool call index of a turn goes
# in an earlier batch, so a turn batch deletes few rows of other tables.
TURN_BATCH = 200
# The tool call rows after which a trace batch ends. One turn holds at most
# turn_rows.MAX_TOOL_CALLS rows, and a batch deletes whole turns.
TRACE_BATCH_ROWS = 2000
# The pause between two batches, so that other database work runs.
PAUSE_SECONDS = 0.05
# The time from the start of the app to the first prune, and between two.
FIRST_DELAY_SECONDS = 300.0
CYCLE_SECONDS = 3600.0
# The most blocked rows of code_fingerprints for one agent. A blocked row is
# a repair issue; a normal agent has a few.
MAX_BLOCKED_FINGERPRINTS = 200
# The code tools that only read, for the audit rows of origin 'code' from
# before the code_read flag. A write tool with a read path is not here: its
# earlier rows stay.
LEGACY_READ_TOOLS = (
    "ha.admin_read",
    "ha.find_entities",
    "ha.get_history",
    "ha.get_state",
    "ha.get_statistics",
    "knowledge.list",
    "knowledge.read",
    "knowledge.search",
    "llm.ask",
    "llm.decide",
    "llm.list_models",
    "logs.errors",
    "logs.invocations",
    "logs.read",
    "peer.list",
    "self.list_pins",
)
# A time after each real row time: the cutoff of an agent that is not live.
_ALL = "9999"
# The cap of the other rows of code agents (code_invocations, the other
# invocation rows, the free posts) never deletes a row newer than this. The
# readers of the app look back at most 7 days.
CAP_FLOOR_DAYS = 8


@dataclass(frozen=True, slots=True)
class _Kind:
    """One table of the other rows of code agents: its name, its key, its
    time column and the filter of the rows that the rule can delete. The
    ``cap`` filter adds the rows that only the cap must keep."""

    table: str
    key: str
    time: str
    where: str
    cap: str = ""


_KINDS = (
    _Kind("code_invocations", "invocation_id", "started_at", "1"),
    _Kind(
        "invocations",
        "id",
        "created_at",
        # The turn rows go with their turn (``harness/turns.py``).
        f"source NOT LIKE '{TURN_SOURCE_LIKE}'"  # noqa: S608 - a fixed constant
        " AND status NOT IN ('queued', 'running')"
        # A chat message that a turn answered goes with the turn.
        " AND NOT EXISTS (SELECT 1 FROM code_turn_chats c"
        " WHERE c.chat_invocation_id = invocations.id)",
        # The cost report reads the path of the invocation of each provider
        # call: the cap keeps each invocation that a provider call names.
        " AND NOT EXISTS (SELECT 1 FROM provider_calls p"
        " WHERE p.invocation_id = invocations.id)",
    ),
    _Kind(
        "code_chat_posts",
        "id",
        "created_at",
        # A pin names its post as ``post-<ID>`` (``pins.store``).
        "turn_id IS NULL AND 'post-' || id NOT IN"
        " (SELECT message_id FROM code_pins WHERE agent_id = :agent)",
    ),
    # The operator side of the chat of a machine agent (TASK-210.16): its
    # messages and answers are inbox items. They follow the rule of the
    # free posts (the agent side), so the two sides of the chat go
    # together. A waiting item stays.
    _Kind(
        "machine_inbox",
        "id",
        "created_at",
        "kind IN ('message', 'answer') AND state NOT IN ('queued', 'leased')",
    ),
)


@dataclass(frozen=True, slots=True)
class Policy:
    """The limits of the prune: the fields of the ``code_retention``
    setting."""

    audit_read_days: int
    audit_reads_per_agent: int
    turn_days: int
    turns_per_agent: int
    trace_days: int
    shadow_write_days: int

    @classmethod
    def from_values(cls, values: Mapping[str, Any]) -> Policy:
        """The policy of the setting values. A missing value takes its
        default."""
        merged = dict(DEFAULT_CODE_RETENTION)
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


# ------------------------------------------------------------ the marks


def marks(conn: sqlite3.Connection, agent_id: str) -> tuple[int, int]:
    """The prune marks of an agent: ``turns_through`` and
    ``calls_through``. (0, 0) when the agent has none."""
    row = conn.execute(
        "SELECT turns_through, calls_through FROM code_retention WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    return (0, 0) if row is None else (int(row[0]), int(row[1]))


def _set_marks(
    conn: sqlite3.Connection, agent_id: str, *, turns: int = 0, calls: int = 0
) -> None:
    conn.execute(
        "INSERT INTO code_retention (agent_id, turns_through, calls_through)"
        " VALUES (?, ?, ?) ON CONFLICT (agent_id) DO UPDATE SET"
        " turns_through = MAX(turns_through, excluded.turns_through),"
        " calls_through = MAX(calls_through, excluded.calls_through)",
        (agent_id, turns, max(turns, calls)),
    )


def split_turn_id(invocation_id: str) -> tuple[str, int] | None:
    """The agent ID and the turn ID of the invocation ID of a turn
    (``code-<agent ID>-<turn ID>``), or ``None``."""
    if not invocation_id.startswith("code-"):
        return None
    agent_id, _, tail = invocation_id.removeprefix("code-").rpartition("-")
    if not agent_id or not tail.isdigit():
        return None
    return agent_id, int(tail)


def pruned_turn(conn: sqlite3.Connection, invocation_id: str) -> dict[str, Any] | None:
    """The pruned state of a turn that the prune deleted: its agent ID and
    turn ID. ``None`` when the ID names no such turn: the turn exists, or the
    prune never reached it.

    Turn IDs are global and the marks are per agent, so the function does
    not prove that the turn was of this agent. A deleted turn ID of agent B
    under the mark of agent A gives a pruned state for A. This is accepted:
    the ID was never a real ID of A, and the answer leaks nothing of B."""
    parts = split_turn_id(invocation_id)
    if parts is None:
        return None
    agent_id, turn_id = parts
    if turn_id > marks(conn, agent_id)[0]:
        return None
    row = conn.execute("SELECT 1 FROM code_turns WHERE id = ?", (turn_id,)).fetchone()
    if row is not None:
        return None
    return {"id": invocation_id, "agent_id": agent_id, "turn_id": turn_id}


def calls_pruned(conn: sqlite3.Connection, agent_id: str, turn_id: int) -> bool:
    """True when the prune deleted the tool call index of the turn."""
    return turn_id <= marks(conn, agent_id)[1]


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


def _legacy_read(row: sqlite3.Row) -> bool:
    return (
        row["origin"] == "code"
        and row["code_read"] == 0
        and row["decision"] == "allowed"
        and row["tool"] in LEGACY_READ_TOOLS
    )


def prune_legacy_batch(
    conn: sqlite3.Connection, before: str, live: set[str]
) -> tuple[int, bool]:
    """Look at the next ``BATCH_ROWS`` audit rows from before the flag and
    delete the legacy reads among them that are older than ``before`` (all
    the legacy reads of an agent that is not live). Return the count and
    True when more rows wait. The pass stops at the first legacy read that
    is too new, and goes on from it in a later prune."""
    with transaction(conn):
        state = conn.execute(
            "SELECT through, next_id FROM code_retention_legacy WHERE id = 1"
        ).fetchone()
        if state is None or state[1] > state[0]:
            return 0, False
        through, next_id = int(state[0]), int(state[1])
        rows = conn.execute(
            "SELECT id, created_at, agent_id, origin, code_read, decision, tool"
            " FROM tool_audit WHERE id >= ? AND id <= ? ORDER BY id LIMIT ?",
            (next_id, through, BATCH_ROWS),
        ).fetchall()
        doomed: list[int] = []
        stop: int | None = None
        for row in rows:
            if not _legacy_read(row):
                continue
            if row["agent_id"] in live and row["created_at"] >= before:
                stop = int(row["id"])
                break
            doomed.append(int(row["id"]))
        if stop is not None:
            new_next = stop
        elif rows and len(rows) == BATCH_ROWS:
            new_next = int(rows[-1]["id"]) + 1
        else:
            new_next = through + 1
        conn.execute(
            "UPDATE code_retention_legacy SET next_id = ? WHERE id = 1", (new_next,)
        )
        count = _delete_ids(conn, "tool_audit", doomed)
        return count, stop is None and new_next <= through


# ------------------------------------------------------------ the turns


def turn_agents(conn: sqlite3.Connection) -> list[str]:
    """The agents with turn rows."""
    return [
        r[0]
        for r in conn.execute("SELECT DISTINCT agent_id FROM code_turns ORDER BY 1")
    ]


def _newest_before(conn: sqlite3.Connection, agent_id: str, before: str) -> int:
    row = conn.execute(
        "SELECT MAX(id) FROM code_turns WHERE agent_id = ? AND started_at < ?",
        (agent_id, before),
    ).fetchone()
    return int(row[0] or 0)


def turn_targets(  # noqa: PLR0913 - one value for each cutoff
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    turns_before: str,
    keep: int,
    calls_before: str,
    live: bool,
) -> tuple[int, int]:
    """The highest turn ID whose row may go, and the highest turn ID whose
    tool call index may go. 0 means none."""
    turns = _newest_before(conn, agent_id, turns_before)
    row = conn.execute(
        "SELECT id FROM code_turns WHERE agent_id = ? ORDER BY id DESC"
        " LIMIT 1 OFFSET ?",
        (agent_id, keep),
    ).fetchone()
    if row is not None:
        turns = max(turns, int(row[0]))
    calls = max(turns, _newest_before(conn, agent_id, calls_before))
    newest = int(
        conn.execute(
            "SELECT MAX(id) FROM code_turns WHERE agent_id = ?", (agent_id,)
        ).fetchone()[0]
        or 0
    )
    running = conn.execute(
        "SELECT MIN(id) FROM code_turns WHERE agent_id = ? AND status = 'running'",
        (agent_id,),
    ).fetchone()[0]
    limit = newest
    if live:
        # The newest turn stays: start_turn numbers on from it.
        limit = newest - 1
    if running is not None:
        limit = min(limit, int(running) - 1)
    calls = min(calls, limit)
    # The top row of the table stays: its ID must not come back.
    turns = min(turns, limit, _max_id(conn, "code_turns") - 1)
    return max(turns, 0), max(calls, 0)


def prune_trace_batch(conn: sqlite3.Connection, agent_id: str, target: int) -> int:
    """Delete the tool call index of the next turns of an agent up to the
    turn ``target``, about ``TRACE_BATCH_ROWS`` rows. Return the count of
    deleted rows, or -1 when the batch only moved the mark."""
    with transaction(conn):
        _, mark = marks(conn, agent_id)
        if mark >= target:
            return 0
        ids = [
            int(r[0])
            for r in conn.execute(
                "SELECT id FROM code_turns WHERE agent_id = ? AND id > ? AND id <= ?"
                " ORDER BY id LIMIT ?",
                (agent_id, mark, target, TURN_BATCH),
            )
        ]
        deleted = 0
        last = target
        for turn_id in ids:
            cur = conn.execute(
                "DELETE FROM code_turn_tool_calls WHERE invocation_id = ?",
                (turn_rows.invocation_id(agent_id, turn_id),),
            )
            deleted += cur.rowcount
            if deleted >= TRACE_BATCH_ROWS and turn_id != ids[-1]:
                last = turn_id
                break
        else:
            if len(ids) == TURN_BATCH:
                last = ids[-1]
        _set_marks(conn, agent_id, calls=last)
        return deleted or -1


def _pinned_turns(conn: sqlite3.Connection, agent_id: str) -> set[int]:
    """The turns that a pin of the agent names, open or closed."""
    found: set[int] = set()
    for (message_id,) in conn.execute(
        "SELECT message_id FROM code_pins WHERE agent_id = ? AND message_id LIKE ?",
        (agent_id, "turn-%"),
    ):
        tail = str(message_id).removeprefix("turn-")
        if tail.isdigit():
            found.add(int(tail))
    return found


def prune_turn_batch(conn: sqlite3.Connection, agent_id: str, target: int) -> int:
    """Delete the next turns of an agent up to the turn ``target``, at most
    ``TURN_BATCH``, with their chat links, their tool call index, their
    posts, their invocation rows and the chat messages that they
    answered, and their goal outcomes (TASK-224). A pinned turn stays.
    Return the count of deleted
    turns, or -1 when the batch only moved the mark."""
    with transaction(conn):
        mark, calls = marks(conn, agent_id)
        # The tool call index goes first (prune_trace_batch), so this batch
        # deletes few rows of code_turn_tool_calls.
        target = min(target, calls)
        if mark >= target:
            return 0
        ids = [
            int(r[0])
            for r in conn.execute(
                "SELECT id FROM code_turns WHERE agent_id = ? AND id > ? AND id <= ?"
                " ORDER BY id LIMIT ?",
                (agent_id, mark, target, TURN_BATCH),
            )
        ]
        pinned = _pinned_turns(conn, agent_id)
        doomed = [i for i in ids if i not in pinned]
        if doomed:
            turn_ids = json.dumps(doomed)
            invocation_ids = json.dumps(
                [turn_rows.invocation_id(agent_id, i) for i in doomed]
            )
            chats = json.dumps(
                [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT chat_invocation_id FROM code_turn_chats"
                        " WHERE turn_id IN (SELECT value FROM json_each(?))",
                        (turn_ids,),
                    )
                ]
            )
            conn.execute(
                "DELETE FROM code_turn_chats WHERE turn_id IN"
                " (SELECT value FROM json_each(?))",
                (turn_ids,),
            )
            # The chat messages of the turns go with them, when no kept
            # turn names them (TASK-214).
            conn.execute(
                "DELETE FROM invocations WHERE id IN (SELECT value FROM json_each(?))"
                " AND agent_id = ? AND status NOT IN ('queued', 'running')"
                " AND NOT EXISTS (SELECT 1 FROM code_turn_chats c"
                " WHERE c.chat_invocation_id = invocations.id)",
                (chats, agent_id),
            )
            conn.execute(
                "DELETE FROM code_turn_tool_calls WHERE invocation_id IN"
                " (SELECT value FROM json_each(?))",
                (invocation_ids,),
            )
            conn.execute(
                "DELETE FROM code_goal_outcomes WHERE invocation_id IN"
                " (SELECT value FROM json_each(?))",
                (invocation_ids,),
            )
            # The posts of the turn go with it, but a pinned post stays
            # (TASK-214).
            conn.execute(
                "DELETE FROM code_chat_posts WHERE agent_id = ? AND turn_id IN"
                " (SELECT value FROM json_each(?)) AND 'post-' || id NOT IN"
                " (SELECT message_id FROM code_pins WHERE agent_id = ?)",
                (agent_id, turn_ids, agent_id),
            )
            conn.execute(
                "DELETE FROM invocations WHERE id IN (SELECT value FROM json_each(?))"
                " AND agent_id = ? AND source LIKE ?",
                (invocation_ids, agent_id, TURN_SOURCE_LIKE),
            )
            conn.execute(
                "DELETE FROM code_turns WHERE id IN (SELECT value FROM json_each(?))",
                (turn_ids,),
            )
        last = ids[-1] if len(ids) == TURN_BATCH else target
        _set_marks(conn, agent_id, turns=last)
        return len(doomed) or -1


# ------------------------------------------------------------ the rest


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


def shadow_agents(conn: sqlite3.Connection) -> list[str]:
    """The agents with would-be writes."""
    return _agents_of(conn, "code_shadow_writes")


def prune_shadow_batch(
    conn: sqlite3.Connection, agent_id: str, before: str
) -> tuple[int, int]:
    """Delete one batch of the would-be writes of an agent older than
    ``before``, and the ``dry_run`` audit row of each call whose last shadow
    row went (TASK-214). Return the counts of shadow rows and audit rows."""
    with transaction(conn):
        rows = conn.execute(
            "SELECT id, audit_id FROM code_shadow_writes WHERE agent_id = ?"
            " AND created_at < ? ORDER BY created_at LIMIT ?",
            (agent_id, before, BATCH_ROWS),
        ).fetchall()
        top = _max_id(conn, "code_shadow_writes")
        audit_ids = sorted(
            {int(r[1]) for r in rows if r[1] is not None and int(r[0]) != top}
        )
        count = _delete_ids(conn, "code_shadow_writes", [int(r[0]) for r in rows])
        if not audit_ids:
            return count, 0
        # One call can have several shadow rows: the audit row goes with the
        # last of them. The shadow rows of one call share its invocation ID.
        doomed = [
            int(r[0])
            for r in conn.execute(
                "SELECT a.id FROM tool_audit a WHERE a.id IN"
                " (SELECT value FROM json_each(?)) AND a.status = 'dry_run'"
                " AND a.agent_id = ? AND NOT EXISTS (SELECT 1 FROM"
                " code_shadow_writes s WHERE s.invocation_id = a.invocation_id"
                " AND s.audit_id = a.id)",
                (json.dumps(audit_ids), agent_id),
            )
        ]
        return count, _delete_ids(conn, "tool_audit", doomed)


# ------------------------------------------------------------ other rows


def other_agents(conn: sqlite3.Connection) -> list[str]:
    """The code agents and the machine agents with rows of the other kinds:
    each agent with turns, code invocations, posts or inbox items, and each
    agent that is not live, has a row in ``code_retention`` and still has
    invocation rows. A pipeline agent has none of them, so its invocation
    rows never go by this rule.

    The first prune after a delete takes the turns, the code invocations and
    the posts of the agent, but the invocations that a provider call names
    stay until ``turn_days`` (review S3). ``hold_agent`` writes a row in
    ``code_retention`` for the agent before that prune, so the later prunes
    still find the agent."""
    found = set(turn_agents(conn))
    found.update(_agents_of(conn, "code_invocations"))
    found.update(_agents_of(conn, "code_chat_posts"))
    found.update(_agents_of(conn, "machine_inbox"))
    found.update(
        r[0]
        for r in conn.execute(
            "SELECT r.agent_id FROM code_retention r WHERE NOT EXISTS"
            " (SELECT 1 FROM agents a WHERE a.id = r.agent_id"
            " AND a.deleted_at IS NULL) AND EXISTS (SELECT 1 FROM invocations i"
            " WHERE i.agent_id = r.agent_id)"
        )
    )
    return sorted(found)


def hold_agent(conn: sqlite3.Connection, agent_id: str) -> None:
    """Keep a code agent that is not live in ``other_agents`` while it has
    invocation rows: a row in ``code_retention`` with no new marks."""
    with transaction(conn):
        _set_marks(conn, agent_id)


def other_cutoff(  # noqa: PLR0913 - one value for each cutoff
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


def prune_other_batch(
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
                f" AND rowid < (SELECT MAX(rowid) FROM {kind.table})"
                f" ORDER BY {kind.time} LIMIT :rows",
                {"agent": agent_id, "age": age, "cap": cap, "rows": BATCH_ROWS},
            )
        ]
        if not keys:
            return 0
        return conn.execute(
            f"DELETE FROM {kind.table} WHERE {kind.key} IN"  # noqa: S608 - fixed names
            " (SELECT value FROM json_each(?))",
            (json.dumps(keys),),
        ).rowcount


def prune_small_tables(conn: sqlite3.Connection, live: set[str]) -> dict[str, int]:
    """Delete the code_wakes and code_fingerprints rows of each agent that
    is not live, and the blocked fingerprints of an agent past
    ``MAX_BLOCKED_FINGERPRINTS``. These tables hold a few rows for each
    agent, so one transaction does it."""
    live_ids = json.dumps(sorted(live))
    with transaction(conn):
        wakes = conn.execute(
            "DELETE FROM code_wakes WHERE agent_id NOT IN"
            " (SELECT value FROM json_each(?))",
            (live_ids,),
        ).rowcount
        fingerprints = conn.execute(
            "DELETE FROM code_fingerprints WHERE agent_id NOT IN"
            " (SELECT value FROM json_each(?))",
            (live_ids,),
        ).rowcount
        over = conn.execute(
            "SELECT agent_id FROM code_fingerprints WHERE blocked_at IS NOT NULL"
            " GROUP BY agent_id HAVING COUNT(*) > ?",
            (MAX_BLOCKED_FINGERPRINTS,),
        ).fetchall()
        for (agent_id,) in over:
            fingerprints += conn.execute(
                "DELETE FROM code_fingerprints WHERE agent_id = ?"
                " AND blocked_at IS NOT NULL AND fingerprint NOT IN ("
                "SELECT fingerprint FROM code_fingerprints WHERE agent_id = ?"
                " AND blocked_at IS NOT NULL ORDER BY last_at DESC LIMIT ?)",
                (agent_id, agent_id, MAX_BLOCKED_FINGERPRINTS),
            ).rowcount
    return {"code_wakes": wakes, "code_fingerprints": fingerprints}


# ------------------------------------------------------------ the run


def _cutoff(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).isoformat()


async def _prune_other(  # noqa: PLR0913 - the parts of the run
    db: Database,
    policy: Policy,
    now: datetime,
    *,
    live: set[str],
    batch: Callable[[Callable[[sqlite3.Connection], int]], Awaitable[int]],
    report: PruneReport,
) -> None:
    """The code invocations, the other invocation rows and the free posts
    (TASK-214): the turn rule for each kind (``_KINDS``)."""
    turns_before = _cutoff(now, policy.turn_days)
    floor = _cutoff(now, CAP_FLOOR_DAYS)
    for agent_id in await db.run(other_agents):
        if agent_id not in live:
            await db.run(partial(hold_agent, agent_id=agent_id))
        for rule in _KINDS:
            if agent_id in live:
                age = turns_before
                cap = await db.run(
                    partial(
                        other_cutoff,
                        kind=rule,
                        agent_id=agent_id,
                        before=turns_before,
                        keep=policy.turns_per_agent,
                        floor=floor,
                    )
                )
            else:
                # Each row of an agent that is not live goes, but the cost
                # report keeps the invocations of its provider calls up to
                # turn_days.
                age, cap = turns_before, _ALL
            step = partial(
                prune_other_batch, kind=rule, agent_id=agent_id, age=age, cap=cap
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

    # The reads from before the flag.
    legacy = partial(prune_legacy_batch, before=audit_before, live=live)
    while True:
        count, more = await batch(legacy)
        report.add("tool_audit", count)
        if not more:
            break

    # The tool call index, then the turns.
    turns_before = _cutoff(now, policy.turn_days)
    calls_before = _cutoff(now, policy.trace_days)
    for agent_id in await db.run(turn_agents):
        is_live = agent_id in live
        turns, calls = await db.run(
            partial(
                turn_targets,
                agent_id=agent_id,
                turns_before=turns_before if is_live else _ALL,
                keep=policy.turns_per_agent if is_live else 0,
                calls_before=calls_before if is_live else _ALL,
                live=is_live,
            )
        )
        trace = partial(prune_trace_batch, agent_id=agent_id, target=calls)
        while count := await batch(trace):
            report.add("code_turn_tool_calls", max(count, 0))
        turn = partial(prune_turn_batch, agent_id=agent_id, target=turns)
        while count := await batch(turn):
            report.add("code_turns", max(count, 0))

    # The would-be writes of shadow mode.
    shadow_before = _cutoff(now, policy.shadow_write_days)
    for agent_id in await db.run(shadow_agents):
        before = shadow_before if agent_id in live else _ALL
        shadow = partial(prune_shadow_batch, agent_id=agent_id, before=before)
        while True:
            count, audits = await batch(shadow)
            report.add("code_shadow_writes", count)
            report.add("tool_audit", audits)
            if not count:
                break

    await _prune_other(db, policy, now, live=live, batch=batch, report=report)

    small = await batch(partial(prune_small_tables, live=live))
    for kind, count in small.items():
        report.add(kind, count)
    report.total_ms = (time.perf_counter() - started) * 1000
    return report


class CodeRetentionComponent:
    """The background prune of the audit and trace rows of code agents.

    ``policy`` returns the values of the ``code_retention`` setting. The
    component reads it at each prune, so a change applies at the next one.
    """

    name = "code_retention"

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
        self._task = asyncio.create_task(self._loop(), name="code-retention")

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
        if report.total:
            _LOG.info(
                "code retention: deleted %s in %d batches (longest %.1f ms)",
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
                _LOG.exception("code retention: the prune failed")
            await asyncio.sleep(self._cycle)
