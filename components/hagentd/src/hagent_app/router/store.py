"""SQLite access for the ``invocations`` table (migration ``0600``).

Each function takes a connection. The router calls them through
``Database.run``.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from hagent_app import json_text
from hagent_app.harness.turns import TURN_SOURCE_LIKE
from hagent_app.providers.prices import to_pusd
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.storage import transaction


def now() -> str:
    """The current time as ISO 8601 text in UTC."""
    return datetime.now(UTC).isoformat()


def _dump(value: Any) -> str:
    return json_text.dumps(value, ensure_ascii=False, default=str)


@dataclass(frozen=True, slots=True)
class PendingRow:
    """A queued or running invocation from the last app run."""

    id: str
    request: InvocationRequest
    status: str
    agent_version: int | None
    dry_run: bool
    # The order number (``_Job.order``).
    arrival: int
    # A caller waited for the result (``RouterComponent.submit``).
    waits: bool
    deadline: datetime | None


def insert(  # noqa: PLR0913 - one value for each column
    conn: sqlite3.Connection,
    invocation_id: str,
    request: InvocationRequest,
    *,
    status: str,
    dry_run: bool = False,
    arrival: int = 0,
    waits: bool = False,
    deadline: datetime | None = None,
) -> None:
    """Write a new invocation row."""
    parent = request.caller.get("parent_invocation_id")
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " conversation_id, dry_run, request, created_at, status,"
        " parent_invocation_id, arrival, caller_waits, deadline,"
        " result_key, result_schema)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            invocation_id,
            request.agent_id,
            request.queue_key,
            request.source,
            request.source_key,
            request.conversation_id,
            int(dry_run),
            request.to_json(),
            now(),
            status,
            # Only a message of a parent agent links to a parent invocation
            # (task-51.5).
            parent if request.source == "parent" and isinstance(parent, str) else None,
            arrival,
            int(waits),
            None if deadline is None else deadline.isoformat(),
            request.result_key,
            request.schema_text(),
        ),
    )


def detach(conn: sqlite3.Connection, invocation_id: str) -> None:
    """No caller waits for the result any more."""
    conn.execute(
        "UPDATE invocations SET caller_waits = 0 WHERE id = ?", (invocation_id,)
    )


def settle_parts(
    conn: sqlite3.Connection, ids: list[str], head_id: str, status: str
) -> None:
    """End the parts that merged into ``head_id`` (task-57).

    ``status`` is ``coalesced`` (no cost) or ``cancelled`` (the head was
    cancelled). Only rows that still wait change.
    """
    marks = ", ".join("?" * len(ids))
    cancelled = status == "cancelled"
    conn.execute(
        "UPDATE invocations SET status = ?, finished_at = ?, coalesced_into = ?,"  # noqa: S608 - marks only
        f" cost_pusd = 0, error_code = ?, error = ? WHERE id IN ({marks})"
        " AND status = 'queued'",
        (
            status,
            now(),
            head_id,
            "cancelled" if cancelled else None,
            "the invocation that it merged into was cancelled" if cancelled else None,
            *ids,
        ),
    )


def mark_running(
    conn: sqlite3.Connection,
    invocation_id: str,
    agent_version: int,
    merged: tuple[InvocationRequest, int] | None = None,
) -> None:
    """Set status ``running``, the start time and the definition version. ``merged``
    is the request with the data of the merged parts, and the number of the newest
    part."""
    with transaction(conn):
        conn.execute(
            "UPDATE invocations SET status = 'running', started_at = ?,"
            " agent_version = ? WHERE id = ?",
            (now(), agent_version, invocation_id),
        )
        if merged is not None:
            request, arrival = merged
            conn.execute(
                "UPDATE invocations SET request = ?, arrival = ? WHERE id = ?",
                (request.to_json(), arrival, invocation_id),
            )


# The path of the machine harness (TASK-210.5). The CHECK of
# ``invocations.path`` does not allow it, so the row holds the stand-in
# ``agent_turn`` and the flag ``machine_path`` (migration 20261209092108).
MACHINE_PATH = "machine"
_MACHINE_STAND_IN = "agent_turn"


def path_sql(alias: str = "") -> str:
    """The path of an invocation row in SQL: ``machine`` for a row with
    the flag. ``alias`` is the table alias with its dot, for example
    ``i.``."""
    return (
        f"CASE WHEN {alias}machine_path = 1 THEN '{MACHINE_PATH}' ELSE {alias}path END"
    )


def path_filter(alias: str = "") -> str:
    """A SQL condition with two parameters, both the path: the row has
    that path."""
    return (
        f"(CASE WHEN ? = '{MACHINE_PATH}' THEN {alias}machine_path = 1"
        f" ELSE ({alias}machine_path = 0 AND {alias}path = ?) END)"
    )


def stored_path(row: Any) -> str | None:
    """The path of an invocation row (a mapping with ``path`` and
    ``machine_path``)."""
    if row["machine_path"]:
        return MACHINE_PATH
    path = row["path"]
    return None if path is None else str(path)


def finish(conn: sqlite3.Connection, result: InvocationResult) -> None:
    """Write the final state of an invocation."""
    machine = result.path == MACHINE_PATH
    conn.execute(
        "UPDATE invocations SET status = ?, finished_at = ?, path = ?,"
        " machine_path = ?,"
        " fallback_reason = ?, error_code = ?, error = ?, result = ?,"
        " agent_version = COALESCE(?, agent_version), cost_pusd = ?"
        " WHERE id = ?",
        (
            result.status,
            now(),
            _MACHINE_STAND_IN if machine else result.path,
            int(machine),
            result.fallback_reason,
            result.error_code,
            result.error,
            None if result.result is None else _dump(result.result),
            result.agent_version,
            _pusd(result),
            result.invocation_id,
        ),
    )


def _pusd(result: InvocationResult) -> int:
    return to_pusd(result.cost_usd)


def cost_pusd(conn: sqlite3.Connection, invocation_id: str) -> int:
    """The sum of the provider call costs of an invocation."""
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls"
        " WHERE invocation_id = ?",
        (invocation_id,),
    ).fetchone()
    return int(row[0])


def tree_cost_pusd(conn: sqlite3.Connection, invocation_id: str) -> int:
    """The cost of an invocation and of every sub-agent invocation that it
    sent, at any depth (task-51.5), in pico-USD."""
    return int(
        conn.execute(
            "WITH RECURSIVE tree(id) AS (SELECT ?"
            " UNION SELECT i.id FROM invocations i"
            " JOIN tree t ON i.parent_invocation_id = t.id)"
            " SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls"
            " WHERE invocation_id IN (SELECT id FROM tree)",
            (invocation_id,),
        ).fetchone()[0]
    )


def last_result(
    conn: sqlite3.Connection, request: InvocationRequest
) -> tuple[bool, Any]:
    """The result of the last successful invocation that asked the same: the same
    agent, source, conversation, ``result_key`` (or none) and result schema (or
    none). The label ``source_key`` is one for all sources of a conversation.

    Return ``(found, result)``. Dry runs and fallback results do not count,
    so that a fallback never repeats an earlier fallback.
    """
    # A row from before the migration has the keys of its schema in the order of the
    # request. Such a row is older than each other one.
    for schema in dict.fromkeys(
        (request.schema_text(), request.schema_text(sort_keys=False))
    ):
        row = conn.execute(
            "SELECT result FROM invocations INDEXED BY invocations_last_answer"
            " WHERE agent_id = ? AND source = ? AND source_key = ?"
            " AND result_key IS ? AND result_schema IS ? AND status = 'ok'"
            " AND dry_run = 0 ORDER BY finished_at DESC LIMIT 1",
            (
                request.agent_id,
                request.source,
                request.source_key,
                request.result_key,
                schema,
            ),
        ).fetchone()
        if row is not None:
            return True, None if row[0] is None else json.loads(row[0])
    return False, None


def pending(conn: sqlite3.Connection) -> list[PendingRow]:
    """Every running invocation and then every queued one, each in the order of
    arrival. The turn
    rows of the removed code harness do not count (``harness/turns.py``)."""
    rows = conn.execute(
        "SELECT id, request, status, agent_version, dry_run, arrival, caller_waits,"
        " deadline FROM invocations"
        " WHERE status IN ('queued', 'running') AND source NOT LIKE ?"
        " ORDER BY status = 'queued', arrival, rowid",
        (TURN_SOURCE_LIKE,),
    ).fetchall()
    return [
        PendingRow(
            id=row[0],
            request=InvocationRequest.from_json(row[1]),
            status=row[2],
            agent_version=row[3],
            dry_run=bool(row[4]),
            arrival=row[5],
            waits=bool(row[6]),
            deadline=None if row[7] is None else datetime.fromisoformat(row[7]),
        )
        for row in rows
    ]


def get(conn: sqlite3.Connection, invocation_id: str) -> dict[str, Any] | None:
    """One invocation row as a mapping, or ``None``."""
    row = conn.execute(
        "SELECT * FROM invocations WHERE id = ?", (invocation_id,)
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["path"] = stored_path(row)
    data["request"] = json.loads(data["request"])
    data["result"] = None if data["result"] is None else json.loads(data["result"])
    data["dry_run"] = bool(data["dry_run"])
    chain = data.get("handler_chain")
    data["handler_chain"] = [] if chain is None else json.loads(chain)
    return data


def insert_finished(
    conn: sqlite3.Connection,
    request: InvocationRequest,
    result: InvocationResult,
) -> None:
    """Write an invocation that ended at once (refused or rejected)."""
    with transaction(conn):
        insert(conn, result.invocation_id, request, status="queued")
        finish(conn, result)


def insert_merged(
    conn: sqlite3.Connection,
    request: InvocationRequest,
    result: InvocationResult,
    into: str | None,
    arrival: int,
) -> None:
    """Write an invocation that merged into the waiting item of ``into``. That one
    is as new as this one now."""
    with transaction(conn):
        insert(conn, result.invocation_id, request, status="queued", arrival=arrival)
        finish(conn, result)
        conn.execute(
            "UPDATE invocations SET arrival = MAX(arrival, ?) WHERE id = ?",
            (arrival, into),
        )
