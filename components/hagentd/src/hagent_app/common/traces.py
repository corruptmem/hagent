"""The trace context of the records of the app (TASK-210.18, design-machine
section 5.11.4).

A machine agent sends the header ``traceparent`` with a channel call. The
channel sets ``current_trace`` for the time of that call. The meter and the
audit log store the trace ID and the span ID with their records, and
``touch`` keeps the row of the trace in ``machine_traces``.

The trace context only groups records. No budget, scope check or identity
reads it. Each query of a trace ID also filters by the agent of the record,
so a trace ID of another agent links to nothing.

Read ``current_trace`` in the task of the call, not inside a database
function: the database thread has no context of the caller.
"""

from __future__ import annotations

import sqlite3
from contextvars import ContextVar
from datetime import UTC, datetime

# The trace ID (32 hex) and the span ID (16 hex) of the current channel
# call, or ``None``.
type TraceContext = tuple[str, str]
current_trace: ContextVar[TraceContext | None] = ContextVar(
    "hagent_current_trace", default=None
)


def utc_text(at: datetime) -> str:
    """A time as fixed-width UTC text: the text order is the time order."""
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def touch(
    conn: sqlite3.Connection,
    agent_id: str,
    trace_id: str,
    at: datetime,
    *,
    item_id: int | None = None,
) -> None:
    """Record that an app record of ``agent_id`` has this trace. ``at`` is a
    time of the app. Run it in the transaction of the record. A new row finds
    its inbox item itself: an item of a named inbox makes no row
    (``machine/inbox.py``)."""
    stamp = utc_text(at)
    conn.execute(
        "INSERT INTO machine_traces (agent_id, trace_id, item_id, first_at,"
        " last_at, app_records) VALUES (:agent, :trace, COALESCE(:item, (SELECT id"
        " FROM machine_inbox WHERE agent_id = :agent AND trace_id = :trace)),"
        " :at, :at, 1)"
        " ON CONFLICT (agent_id, trace_id) DO UPDATE SET"
        " item_id = COALESCE(excluded.item_id, item_id),"
        " first_at = MIN(first_at, excluded.first_at),"
        " last_at = MAX(last_at, excluded.last_at), app_records = 1",
        {"agent": agent_id, "trace": trace_id, "item": item_id, "at": stamp},
    )
