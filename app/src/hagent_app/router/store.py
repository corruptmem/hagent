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


def insert(
    conn: sqlite3.Connection,
    invocation_id: str,
    request: InvocationRequest,
    *,
    status: str,
    dry_run: bool = False,
) -> None:
    """Write a new invocation row."""
    parent = request.caller.get("parent_invocation_id")
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " conversation_id, dry_run, request, created_at, status,"
        " parent_invocation_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
        ),
    )


def set_request(
    conn: sqlite3.Connection, invocation_id: str, request: InvocationRequest
) -> None:
    """Replace the request of an invocation (the review data, task-43)."""
    conn.execute(
        "UPDATE invocations SET request = ? WHERE id = ?",
        (request.to_json(), invocation_id),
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
    conn: sqlite3.Connection, invocation_id: str, agent_version: int
) -> None:
    """Set status ``running``, the start time and the definition version."""
    conn.execute(
        "UPDATE invocations SET status = 'running', started_at = ?,"
        " agent_version = ? WHERE id = ?",
        (now(), agent_version, invocation_id),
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
        " agent_version = COALESCE(?, agent_version), rule_id = ?,"
        " rule_version = ?, rule_detail = ?, turn_id = ?, cost_pusd = ?,"
        " pipeline_version = COALESCE(?, pipeline_version), handler_chain = ?"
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
            result.rule_id,
            result.rule_version,
            None if result.rule_detail is None else result.rule_detail[:2000],
            result.turn_id,
            _pusd(result),
            result.pipeline_version,
            (
                None
                if not result.handler_chain
                else json_text.dumps(
                    [dict(s) for s in result.handler_chain], default=str
                )
            ),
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
    conn: sqlite3.Connection, agent_id: str, source_key: str
) -> tuple[bool, Any]:
    """The result of the last successful invocation from the same source.

    Return ``(found, result)``. Dry runs and fallback results do not count,
    so that a fallback never repeats an earlier fallback.
    """
    row = conn.execute(
        "SELECT result FROM invocations WHERE agent_id = ? AND source_key = ?"
        " AND status = 'ok' AND dry_run = 0"
        " ORDER BY finished_at DESC LIMIT 1",
        (agent_id, source_key),
    ).fetchone()
    if row is None:
        return False, None
    return True, None if row[0] is None else json.loads(row[0])


def pending(conn: sqlite3.Connection) -> list[PendingRow]:
    """Every queued or running invocation, oldest first. The rows of the
    conversation turns of code agents (TASK-71) do not count: the wake
    service owns them."""
    rows = conn.execute(
        "SELECT id, request, status, agent_version, dry_run FROM invocations"
        " WHERE status IN ('queued', 'running') AND source NOT LIKE ?"
        " ORDER BY created_at, rowid",
        (TURN_SOURCE_LIKE,),
    ).fetchall()
    return [
        PendingRow(
            id=row[0],
            request=InvocationRequest.from_json(row[1]),
            status=row[2],
            agent_version=row[3],
            dry_run=bool(row[4]),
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
