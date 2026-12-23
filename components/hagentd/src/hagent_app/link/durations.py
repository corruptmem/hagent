"""The run duration of an agent for its duration sensor in HA (TASK-153).

The link sends the object ``last_invocation`` in the agent snapshot
(revision 10): the last finished invocation of the agent.

A **duration** is the time from ``started_at`` to ``finished_at`` of the
row in ``invocations``, in seconds. The **window** is the last ``WINDOW``
finished runs. The object also holds the mean and the 95th percentile
(nearest rank) of the window.

These rows are not runs of the agent, so the object leaves them out: dry
runs, coalesced invocations, invocations that never started and forks
(internal work, task-58).

The query reads only the newest ``SCAN_ROWS`` rows of the agent (index
``invocations_agent``), so its cost does not grow with the age of the agent.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from typing import Any

from hagent_app.harness.turns import TURN_SOURCE_LIKE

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
    # The turn rows of the removed code harness (``harness/turns.py``).
    " AND source NOT LIKE ? AND source != 'fork'"
    " AND (path IS NULL OR path != 'conversation')"
    " ORDER BY created_at DESC LIMIT ?"
)


def last_invocation(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any] | None:
    """The ``last_invocation`` object of the agent, or ``None``."""
    params = (agent_id, SCAN_ROWS, TURN_SOURCE_LIKE, WINDOW)
    rows = conn.execute(_INVOCATIONS_SQL, params).fetchall()
    return duration_data([tuple(r) for r in rows])


def _seconds(started_at: str, finished_at: str) -> float:
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(finished_at)
    # ty: a naive and an aware time raise TypeError; duration_data skips that row.
    return max(0.0, (end - start).total_seconds())  # ty: ignore[unsupported-operator]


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
        "kind": source,
        "status": status,
        "duration_s": round(seconds, 3),
        "ended_at": finished_at,
        "count": len(values),
        "mean_s": round(sum(values) / len(values), 3),
        "p95_s": round(values[rank], 3),
    }
