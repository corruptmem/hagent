"""The tool audit log (design section 8, "Audit").

The executor writes one row for each tool call that changes HA, one row
for each call of an ``audited`` tool (the ``manage`` tools, task-31), and
a daily count after the limit of individual denials. For a change or an audited call,
it writes the row with status ``pending`` before the call, and it sets the
final status after the call. If the first write fails, the call does not
run.

``origin`` is ``machine`` for each HA call from the channel of a machine
(design-machine 5.2). Each such call has a row, also a read. Old rows can
hold ``code``: a call from the code of the removed code harness.

The table stores the origin ``machine`` as the flag column ``machine``
with the column ``origin`` NULL (migration 20261209072337). The CHECK of
``origin`` allows only ``code``, and a change of the CHECK rewrites the
table. The machine gateway also reads for chat panels. Its two dedicated
tool names distinguish these rows without a change to the table.

``trace_id`` and ``span_id`` hold the trace context of a call from the
channel of a machine (``common/traces.py``). They only group the rows.
"""

from __future__ import annotations

import hashlib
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
    code_read: bool = False


MACHINE_ORIGIN = "machine"


def _stored(origin: str | None) -> tuple[str | None, int]:
    """The values of the columns ``origin`` and ``machine`` for an origin."""
    if origin == MACHINE_ORIGIN:
        return None, 1
    return origin, 0


def row_origin(row: sqlite3.Row) -> str | None:
    """The origin of a ``tool_audit`` row, ``machine`` included."""
    if row["machine"] and row["tool"] in {"panel.get_history", "panel.get_statistics"}:
        return "panel"
    return MACHINE_ORIGIN if row["machine"] else row["origin"]


# Ten minutes of continuous refusals even at one per second would be 600.
DENIALS_PER_DAY = 1000
# One page of 100 ordinary requests needs at most 400 KiB of JSON.
REQUEST_BYTES = 4096
# Keep complete ordinary dashboards and expanded area calls in the permanent
# record. A single change can use as much as 64 ordinary read requests.
CHANGE_BYTES = 256 * 1024
# Keep a page of IDs and scalar fields up to HA's usual identifier length.
_TARGET_SAMPLE = 20
_SHORT_TEXT = 255
_ID_KEYS = ("entity_id", "entity_ids", "device_id", "area_id", "floor_id", "label_id")


def _targets(request: dict[str, Any]) -> dict[str, Any]:
    """Keep target IDs in the original shape for the list of changed entities."""
    kept: dict[str, Any] = {}
    count = 0
    for key in ("target", "data", ""):
        group = request.get(key) if key else request
        if not isinstance(group, dict):
            continue
        ids: dict[str, Any] = {}
        for name in _ID_KEYS:
            value = group.get(name)
            if isinstance(value, list):
                count += len(value)
                ids[name] = [
                    v
                    for v in value[:_TARGET_SAMPLE]
                    if isinstance(v, str) and len(v) <= _SHORT_TEXT
                ]
            elif isinstance(value, str) and len(value) <= _SHORT_TEXT:
                ids[name] = value
                count += 1
        if ids:
            if key:
                kept[key] = ids
            else:
                kept.update(ids)
            kept["target_count"] = count
            break
    return kept


def _request(request: Any, *, change: bool = False) -> str:
    raw = _json(request)
    limit = CHANGE_BYTES if change else REQUEST_BYTES
    if len(raw) <= limit:
        return raw
    # Keep structured fields so the normal redaction still applies. Never
    # embed a fragment of a JSON string that could hide a sensitive key.
    part: dict[str, Any] = {
        "request_bytes": len(raw),
        "sha256": hashlib.sha256(raw.encode()).hexdigest(),
    }
    if isinstance(request, dict):
        targets = _targets(request)
        if len(_json({**part, **targets})) <= limit:
            part.update(targets)
        remaining = limit - len(_json(part))
        for key, value in request.items():
            if key in part or key == "target_count":
                continue
            if isinstance(value, (list, dict)) or (
                isinstance(value, str) and len(value) > _SHORT_TEXT
            ):
                continue
            # A one-field object has two braces instead of the comma and space.
            size = len(_json({key: value}))
            if size <= remaining:
                part[key] = value
                remaining -= size
    return _json(part)


def _summary(
    conn: sqlite3.Connection, agent: str, version: int, now: str
) -> int | None:
    day = now[:10]
    calls, ident = conn.execute(
        "INSERT INTO audit_denials(agent_id,day,calls) VALUES(?,?,1)"
        " ON CONFLICT(agent_id,day) DO UPDATE SET calls=calls+1 RETURNING"
        " calls,summary",
        (agent, day),
    ).fetchone()
    if calls <= DENIALS_PER_DAY:
        return None
    request = _json({"count": calls - DENIALS_PER_DAY})
    if ident is not None:
        conn.execute(
            "UPDATE tool_audit SET request=?, finished_at=? WHERE id=?",
            (request, now, ident),
        )
        return int(ident)
    cur = conn.execute(
        "INSERT INTO tool_audit (id,created_at,finished_at,agent_id,agent_version,"
        " tool,level,request,decision,status,reason_code,reason)"
        " VALUES((SELECT last_id+1 FROM"
        " audit_sequence),?,?,?,?,'audit.denied','read',?,"
        " 'denied','denied','daily_summary','Additional refusals today')",
        (now, now, agent, version, request),
    )
    conn.execute(
        "UPDATE audit_denials SET summary=? WHERE agent_id=? AND day=?",
        (cur.lastrowid, agent, day),
    )
    return int(cur.lastrowid or 0)


class AuditLog:
    """Write and read the audit log."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def denied(self, call: AuditCall, code: str, reason: str) -> int:
        """Record a denied call. Return the row ID."""
        trace = current_trace.get()

        def run(conn: sqlite3.Connection) -> int:
            now = _now()
            summary = _summary(conn, call.agent_id, call.agent_version, now)
            if summary is not None:
                return summary
            cur = conn.execute(
                "INSERT INTO tool_audit (id,created_at, finished_at, agent_id,"
                " agent_version, invocation_id, tool, level, request, decision,"
                " reason_code, reason, status, origin, machine, trace_id, span_id)"
                " VALUES ((SELECT last_id+1 FROM audit_sequence), ?, ?, ?, ?,"
                " ?, ?, ?, ?, 'denied', ?, ?, 'denied', ?, ?,"
                " ?, ?)",
                (
                    now,
                    now,
                    call.agent_id,
                    call.agent_version,
                    call.invocation_id,
                    call.tool,
                    call.level,
                    _request(call.request),
                    code,
                    reason[:1024],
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
                "INSERT INTO tool_audit (id,created_at, agent_id, agent_version,"
                " invocation_id, tool, level, request, decision, status,"
                " previous, previous_note, origin, machine, code_read, trace_id,"
                " span_id) VALUES ((SELECT last_id+1 FROM audit_sequence), ?,"
                " ?, ?, ?, ?, ?, ?, 'allowed', 'pending',"
                " ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    call.agent_id,
                    call.agent_version,
                    call.invocation_id,
                    call.tool,
                    call.level,
                    _request(
                        call.request, change=not call.code_read and call.level != "read"
                    ),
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

        def run(conn: sqlite3.Connection) -> int:
            with transaction(conn):
                row = insert(conn)
                if trace is not None:
                    touch(conn, call.agent_id, trace[0], datetime.now(UTC))
                return row

        return await self._db.run(run)

    async def refused(
        self, row_id: int, call: AuditCall, code: str, reason: str
    ) -> None:
        """Turn the row of a permitted call into a denied one: a new check
        after ``begin`` refused the call, so it did not run."""

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = conn.execute(
                    "SELECT agent_id,agent_version FROM tool_audit WHERE id=?"
                    " AND status='pending'",
                    (row_id,),
                ).fetchone()
                if row is None:
                    return
                now = _now()
                if _summary(conn, row[0], row[1], now) is not None:
                    conn.execute("DELETE FROM tool_audit WHERE id=?", (row_id,))
                    return
                # Use the original arguments for the digest, even if the
                # pending row already held a shortened change request.
                conn.execute(
                    "DELETE FROM audit_large_calls WHERE audit_id=?", (row_id,)
                )
                conn.execute(
                    "UPDATE tool_audit SET decision = 'denied', status = 'denied',"
                    " request=?, reason_code=?, reason=?, code_read=0, finished_at=?"
                    " WHERE id = ?",
                    (_request(call.request), code, reason[:1024], now, row_id),
                )

        await self._db.run(run)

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
