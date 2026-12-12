"""The run durations of an agent for its duration sensors in HA (TASK-153).

The link sends two duration objects in the agent snapshot (revision 10):

- ``last_invocation``: the last finished invocation of the agent. For a
  code agent, this is a handler run. For a pipeline agent, this is a
  pipeline run.
- ``last_turn``: the last finished conversation (model) turn of a code
  agent. The turn rows of ``invocations`` (``code/turn_rows.py``) hold them.

The two objects stay apart, so that a slow model turn does not hide the
time of the handler.

A **duration** is the time from ``started_at`` to ``finished_at`` of the
row in ``invocations``, in seconds. The **window** is the last
``WINDOW`` finished runs of the same kind. Each object also holds the mean
and the 95th percentile (nearest rank) of the window.

These rows are not runs of the agent, so the objects leave them out:
dry runs, coalesced invocations, invocations that never started, forks
(internal work, task-58), and each chat invocation of a code agent
(source ``chat``). A code agent never runs a chat in its handler: a
conversation turn answers the chat, so its time is in ``last_turn``. The
router also refuses a chat (status ``error``, 0 s) or an operator cancels
a waiting chat (status ``cancelled``, the wait time). Such a row is not a
handler run either.

Both queries read only the newest ``SCAN_ROWS`` rows of the agent (index
``invocations_agent``), so the cost of a query does not grow with the age
of the agent.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from typing import Any

from hagent_app.harness.turns import TURN_SOURCE_KEY, TURN_SOURCE_LIKE, turn_reasons

# The most finished runs in the rolling figures.
WINDOW = 100
# The most recent rows of an agent that each query reads. The queries skip
# rows of the other kind and rows that are not runs, so this bound keeps
# their cost fixed for an agent with many such rows.
SCAN_ROWS = 2_000

# Each query reads the newest rows of the agent first, by the index
# ``invocations_agent`` (agent_id, created_at), then filters them.
_INVOCATIONS_SQL = (
    "SELECT id, source, status, started_at, finished_at FROM ("
    " SELECT id, source, path, status, started_at, finished_at, dry_run,"
    " created_at"
    " FROM invocations WHERE agent_id = ?"
    " ORDER BY created_at DESC LIMIT ?)"
    " WHERE dry_run = 0 AND status IN ('ok', 'fallback', 'error', 'cancelled')"
    " AND started_at IS NOT NULL AND finished_at IS NOT NULL"
    # The turn rows of code agents (TASK-71): see ``_TURNS_SQL``.
    " AND source NOT LIKE ? AND source != 'fork'"
    " AND (path IS NULL OR path != 'conversation')"
    # A code agent (parameter 1) never runs a chat in its handler.
    " AND (? = 0 OR source != 'chat')"
    " ORDER BY created_at DESC LIMIT ?"
)
# The turn rows have the source key ``TURN_SOURCE_KEY`` (``harness/turns.py``).
_TURNS_SQL = (
    "SELECT id, source, status, started_at, finished_at FROM ("
    " SELECT id, source, source_key, status, started_at, finished_at, dry_run"
    " FROM invocations WHERE agent_id = ?"
    " ORDER BY created_at DESC LIMIT ?)"
    " WHERE source_key = ? AND dry_run = 0"
    " AND status IN ('ok', 'fallback', 'error', 'cancelled')"
    " AND started_at IS NOT NULL AND finished_at IS NOT NULL"
    " ORDER BY finished_at DESC LIMIT ?"
)


def last_invocation(
    conn: sqlite3.Connection, agent_id: str, *, code: bool = False
) -> dict[str, Any] | None:
    """The ``last_invocation`` object of the agent, or ``None``. ``code``:
    the agent is a code agent, so no chat row is a handler run."""
    params = (agent_id, SCAN_ROWS, TURN_SOURCE_LIKE, int(code), WINDOW)
    rows = conn.execute(_INVOCATIONS_SQL, params).fetchall()
    return duration_data([tuple(r) for r in rows])


def last_turn(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any] | None:
    """The ``last_turn`` object of a code agent, or ``None``."""
    rows = conn.execute(
        _TURNS_SQL, (agent_id, SCAN_ROWS, TURN_SOURCE_KEY, WINDOW)
    ).fetchall()
    return duration_data([tuple(r) for r in rows])


def _seconds(started_at: str, finished_at: str) -> float:
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(finished_at)
    # ty: a naive and an aware time raise TypeError; duration_data skips that row.
    return max(0.0, (end - start).total_seconds())  # ty: ignore[unsupported-operator]


def kind_of(source: str) -> str:
    """The invocation kind: the source, or the wake reasons of a turn row
    (for example ``chat+schedule``)."""
    return turn_reasons(source)


def duration_data(rows: list[tuple[Any, ...]]) -> dict[str, Any] | None:
    """The duration object of the rows ``(id, source, status, started_at,
    finished_at)``, in any order. ``None`` for no row."""
    runs = []
    for inv_id, source, status, started_at, finished_at in rows:
        try:
            seconds = _seconds(started_at, finished_at)
        except TypeError, ValueError:
            continue
        runs.append((str(finished_at), str(inv_id), str(source), str(status), seconds))
    if not runs:
        return None
    finished_at, inv_id, source, status, seconds = max(runs)
    values = sorted(r[4] for r in runs)
    rank = math.ceil(0.95 * len(values)) - 1
    return {
        "invocation_id": inv_id,
        "kind": kind_of(source),
        "status": status,
        "duration_s": round(seconds, 3),
        "ended_at": finished_at,
        "count": len(values),
        "mean_s": round(sum(values) / len(values), 3),
        "p95_s": round(values[rank], 3),
    }
