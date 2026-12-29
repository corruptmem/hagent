"""The tool audit log (design section 8, "Audit").

The executor writes one row for each tool call that changes HA, one row
for each call of an ``audited`` tool (the ``manage`` tools, task-31), and
one row for each denied call of any tool. For a change or an audited call,
it writes the row with status ``pending`` before the call, and it sets the
final status after the call. If the first write fails, the call does not
run.

``origin`` is ``machine`` for each HA call from the channel of a machine
(design-machine 5.2). Each such call has a row, also a read. Old rows can
hold ``code``: a call from the code of the removed code harness.

The table stores the origin ``machine`` as the flag column ``machine``
with the column ``origin`` NULL (migration 20261209072337). The CHECK of
``origin`` allows only ``code``, and a change of the CHECK rewrites the
table. ``_stored`` and ``row_origin`` convert between the two forms.

``trace_id`` and ``span_id`` hold the trace context of a call from the
channel of a machine (``common/traces.py``). They only group the rows.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from hagent_app import json_text
from hagent_app.common.traces import TraceContext, current_trace, touch
from hagent_app.storage import Database, transaction

type Status = Literal["ok", "error", "dry_run"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json_text.dumps(value, sort_keys=True, default=str)


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One row of the audit log."""

    id: int
    created_at: str
    finished_at: str | None
    agent_id: str
    agent_version: int
    invocation_id: str | None
    tool: str
    level: str
    request: Any
    decision: str
    reason_code: str | None
    reason: str | None
    status: str
    error: str | None
    context_id: str | None
    previous: Any
    previous_note: str | None
    origin: str | None = None


@dataclass(frozen=True, slots=True)
class AuditCall:
    """The fields that identify a tool call in the audit log."""

    agent_id: str
    agent_version: int
    invocation_id: str | None
    tool: str
    level: str
    request: Any
    origin: str | None = None
    # TASK-66.16: a permitted read from code (``tool_audit.code_read``).
    # Only such rows go by the retention rule (``code/retention.py``).
    code_read: bool = False


MACHINE_ORIGIN = "machine"


def _stored(origin: str | None) -> tuple[str | None, int]:
    """The values of the columns ``origin`` and ``machine`` for an origin."""
    if origin == MACHINE_ORIGIN:
        return None, 1
    return origin, 0


def row_origin(row: sqlite3.Row) -> str | None:
    """The origin of a ``tool_audit`` row, ``machine`` included."""
    return MACHINE_ORIGIN if row["machine"] else row["origin"]


class AuditLog:
    """Write and read the audit log."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def denied(self, call: AuditCall, code: str, reason: str) -> int:
        """Record a denied call. Return the row ID."""
        trace = current_trace.get()

        def run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO tool_audit (created_at, finished_at, agent_id,"
                " agent_version, invocation_id, tool, level, request, decision,"
                " reason_code, reason, status, origin, machine, trace_id, span_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'denied', ?, ?, 'denied', ?, ?,"
                " ?, ?)",
                (
                    _now(),
                    _now(),
                    call.agent_id,
                    call.agent_version,
                    call.invocation_id,
                    call.tool,
                    call.level,
                    _json(call.request),
                    code,
                    reason,
                    *_stored(call.origin),
                    *(trace or (None, None)),
                ),
            )
            return int(cur.lastrowid or 0)

        return await self._write(call, trace, run)

    async def begin(
        self,
        call: AuditCall,
        *,
        previous: Any = None,
        previous_note: str | None = None,
    ) -> int:
        """Record a permitted change before it runs. Return the row ID."""
        trace = current_trace.get()

        def run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO tool_audit (created_at, agent_id, agent_version,"
                " invocation_id, tool, level, request, decision, status,"
                " previous, previous_note, origin, machine, code_read, trace_id,"
                " span_id) VALUES (?, ?, ?, ?, ?, ?, ?, 'allowed', 'pending',"
                " ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    call.agent_id,
                    call.agent_version,
                    call.invocation_id,
                    call.tool,
                    call.level,
                    _json(call.request),
                    None if previous is None else _json(previous),
                    previous_note,
                    *_stored(call.origin),
                    int(call.code_read),
                    *(trace or (None, None)),
                ),
            )
            return int(cur.lastrowid or 0)

        return await self._write(call, trace, run)

    async def _write(
        self,
        call: AuditCall,
        trace: TraceContext | None,
        insert: Callable[[sqlite3.Connection], int],
    ) -> int:
        """Run ``insert``, and keep the row of its trace with it."""
        if trace is None:
            return await self._db.run(insert)
        trace_id, now = trace[0], datetime.now(UTC)

        def run(conn: sqlite3.Connection) -> int:
            with transaction(conn):
                row = insert(conn)
                touch(conn, call.agent_id, trace_id, now)
                return row

        return await self._db.run(run)

    async def refused(self, row_id: int, code: str, reason: str) -> None:
        """Turn the row of a permitted call into a denied one: a new check
        after ``begin`` refused the call, so it did not run."""
        await self._db.run(
            lambda c: c.execute(
                "UPDATE tool_audit SET decision = 'denied', status = 'denied',"
                " reason_code = ?, reason = ?, code_read = 0, finished_at = ?"
                " WHERE id = ?",
                (code, reason, _now(), row_id),
            )
        )

    async def finish(
        self,
        row_id: int,
        status: Status,
        *,
        error: str | None = None,
        context_id: str | None = None,
    ) -> None:
        """Set the final status of a change."""
        await self._db.run(
            lambda c: c.execute(
                "UPDATE tool_audit SET status = ?, error = ?, context_id = ?,"
                " finished_at = ? WHERE id = ?",
                (status, error, context_id, _now(), row_id),
            )
        )

    async def entries(
        self, agent_id: str | None = None, limit: int = 100
    ) -> list[AuditEntry]:
        """The latest rows, newest first."""

        def run(conn: sqlite3.Connection) -> list[AuditEntry]:
            sql = "SELECT * FROM tool_audit"
            args: list[Any] = []
            if agent_id is not None:
                sql += " WHERE agent_id = ?"
                args.append(agent_id)
            sql += " ORDER BY id DESC LIMIT ?"
            args.append(limit)
            return [_entry(row) for row in conn.execute(sql, args)]

        return await self._db.run(run)


def _entry(row: sqlite3.Row) -> AuditEntry:
    return AuditEntry(
        id=row["id"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        agent_id=row["agent_id"],
        agent_version=row["agent_version"],
        invocation_id=row["invocation_id"],
        tool=row["tool"],
        level=row["level"],
        request=json.loads(row["request"]),
        decision=row["decision"],
        reason_code=row["reason_code"],
        reason=row["reason"],
        status=row["status"],
        error=row["error"],
        context_id=row["context_id"],
        previous=None if row["previous"] is None else json.loads(row["previous"]),
        previous_note=row["previous_note"],
        origin=row_origin(row),
    )
