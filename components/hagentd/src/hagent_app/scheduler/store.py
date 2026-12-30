"""SQL for the scheduler tables (migrations 0800, 1160 and TASK-160).

Each function takes a ``sqlite3.Connection`` and runs inside ``db.run``.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from hagent_app import json_text
from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.storage import transaction

# Each item is a trigger since TASK-160: ``spec.type`` is time or event.
type ItemKind = Literal["trigger"]


@dataclass(frozen=True, slots=True)
class Item:
    """One trigger of an agent."""

    id: str
    agent_id: str
    kind: ItemKind
    spec: dict[str, Any]
    enabled: bool
    run_at: str | None
    created_at: str
    updated_at: str
    # The ID that an old agent.toml gave the item (task-66.6), or
    # None for an item of the self tools.
    declared_id: str | None = None


class LimitError(Exception):
    """The agent has the maximum number of triggers."""


_COLUMNS = (
    "id, agent_id, kind, spec, enabled, run_at, created_at, updated_at, declared_id"
)


def _item(row: sqlite3.Row | tuple[Any, ...]) -> Item:
    return Item(
        id=row[0],
        agent_id=row[1],
        kind=row[2],
        spec=json.loads(row[3]),
        enabled=bool(row[4]),
        run_at=row[5],
        created_at=row[6],
        updated_at=row[7],
        declared_id=row[8],
    )


def _json(value: Mapping[str, Any]) -> str:
    return json_text.dumps(dict(value), ensure_ascii=False, sort_keys=True)


def get_item(conn: sqlite3.Connection, item_id: str) -> Item | None:
    """One item, or ``None``."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM scheduler_items WHERE id = ?",  # noqa: S608
        (item_id,),
    ).fetchone()
    return None if row is None else _item(row)


def list_items(
    conn: sqlite3.Connection,
    *,
    agent_id: str | None = None,
    kind: ItemKind | None = None,
) -> list[Item]:
    """Items, oldest first, for one agent and one kind if given."""
    sql = f"SELECT {_COLUMNS} FROM scheduler_items WHERE 1 = 1"  # noqa: S608
    params: list[Any] = []
    if agent_id is not None:
        sql += " AND agent_id = ?"
        params.append(agent_id)
    if kind is not None:
        sql += " AND kind = ?"
        params.append(kind)
    sql += " ORDER BY created_at, id"
    return [_item(row) for row in conn.execute(sql, params)]


def insert_item(  # noqa: PLR0913
    conn: sqlite3.Connection,
    *,
    agent_id: str,
    kind: ItemKind,
    spec: Mapping[str, Any],
    run_at: str | None,
    limit: int,
    now: str,
    declared_id: str | None = None,
) -> Item:
    """Insert an item. Raise ``LimitError`` if the agent has ``limit`` items.

    ``declared_id`` is the ID of the item in agent.toml (task-66.6).

    The count and the insert run in one transaction, so that parallel
    invocations cannot pass the limit together.
    """
    with transaction(conn):
        (count,) = conn.execute(
            "SELECT COUNT(*) FROM scheduler_items WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if count >= limit:
            raise LimitError
        item_id = uuid.uuid4().hex
        conn.execute(
            f"INSERT INTO scheduler_items ({_COLUMNS}) "  # noqa: S608
            "VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)",
            (item_id, agent_id, kind, _json(spec), run_at, now, now, declared_id),
        )
    return Item(
        item_id, agent_id, kind, dict(spec), True, run_at, now, now, declared_id
    )


def update_item(
    conn: sqlite3.Connection,
    item_id: str,
    *,
    spec: Mapping[str, Any],
    run_at: str | None,
    now: str,
) -> Item | None:
    """Replace the spec of an item. Return the item, or ``None``."""
    conn.execute(
        "UPDATE scheduler_items SET spec = ?, run_at = ?, updated_at = ? WHERE id = ?",
        (_json(spec), run_at, now, item_id),
    )
    return get_item(conn, item_id)


def set_inbox(
    conn: sqlite3.Connection, agent_id: str, item_id: str, inbox: str, now: str
) -> Item | None:
    """Set the inbox of a trigger of the agent. Nothing else changes: a one-off
    trigger keeps its time. Return the item, or ``None``."""
    with transaction(conn):
        item = get_item(conn, item_id)
        if item is None or item.agent_id != agent_id:
            return None
        spec = {k: v for k, v in item.spec.items() if k != "inbox"}
        if inbox != DEFAULT_INBOX:
            spec["inbox"] = inbox
        return update_item(conn, item_id, spec=spec, run_at=item.run_at, now=now)


def set_enabled(
    conn: sqlite3.Connection, item_id: str, enabled: bool, now: str
) -> Item | None:
    """Turn an item on or off. Return the item, or ``None``."""
    conn.execute(
        "UPDATE scheduler_items SET enabled = ?, updated_at = ? WHERE id = ?",
        (int(enabled), now, item_id),
    )
    return get_item(conn, item_id)


def delete_item(conn: sqlite3.Connection, item_id: str) -> None:
    """Delete an item."""
    conn.execute("DELETE FROM scheduler_items WHERE id = ?", (item_id,))


def delete_agent_items(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    """Delete every item of an agent. Return their IDs."""
    with transaction(conn):
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM scheduler_items WHERE agent_id = ?", (agent_id,)
            )
        ]
        conn.execute("DELETE FROM scheduler_items WHERE agent_id = ?", (agent_id,))
    return ids


# ------------------------------------------------------------------- runs


def insert_run(  # noqa: PLR0913
    conn: sqlite3.Connection,
    *,
    agent_id: str,
    item_id: str | None,
    source: str,
    due_at: str,
    at: str,
    status: str,
    missed_count: int = 1,
    invocation_id: str | None = None,
    result_code: str | None = None,
    inbox: str = DEFAULT_INBOX,
) -> int:
    """Record one due time of a time trigger. Return the row ID. ``inbox`` is
    the inbox of a submitted run."""
    cursor = conn.execute(
        "INSERT INTO scheduler_runs (agent_id, item_id, source, due_at, at, "
        "status, missed_count, invocation_id, result_code, inbox) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            item_id,
            source,
            due_at,
            at,
            status,
            missed_count,
            invocation_id,
            result_code,
            inbox,
        ),
    )
    return int(cursor.lastrowid or 0)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    result_status: str,
    result_code: str | None,
) -> None:
    """Record the result of a submitted run.

    A run with an error result before the agent ran (for example
    ``agent_off`` or ``queue_full``) becomes ``refused``.
    """
    refused = result_status == "error" and result_code is not None
    conn.execute(
        "UPDATE scheduler_runs SET result_status = ?, result_code = ?, "
        "status = CASE WHEN ? THEN 'refused' ELSE status END WHERE id = ?",
        (result_status, result_code, int(refused), run_id),
    )


def last_scheduled_run(conn: sqlite3.Connection, agent_id: str) -> str | None:
    """The time of the last submitted trigger run of an agent into the inbox
    ``default``. The minimum interval is for the turns of the model.

    Runs of the minimum wake-up before TASK-160 (``item_id IS NULL``) do
    not count.
    """
    row = conn.execute(
        "SELECT MAX(at) FROM scheduler_runs WHERE agent_id = ? "
        "AND item_id IS NOT NULL AND status = 'submitted' AND inbox = 'default'",
        (agent_id,),
    ).fetchone()
    return None if row is None else row[0]


def list_runs(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """Every run of an agent, oldest first."""
    rows = conn.execute(
        "SELECT * FROM scheduler_runs WHERE agent_id = ? ORDER BY id", (agent_id,)
    ).fetchall()
    return [dict(row) for row in rows]


# ----------------------------------------------------------------- events


@dataclass(frozen=True, slots=True)
class EventRow:
    """One event that matched an event trigger. ``subscription_id`` is the
    item ID of the trigger (the column name predates TASK-160)."""

    subscription_id: str
    agent_id: str
    event_type: str
    entity_id: str | None
    context_id: str | None
    origin: str
    origin_agent_id: str | None
    received_at: str
    outcome: str
    detail: str | None = None
    invocation_id: str | None = None


def insert_events(conn: sqlite3.Connection, rows: Iterable[EventRow]) -> None:
    """Record events that matched an event trigger."""
    conn.executemany(
        "INSERT INTO scheduler_events (subscription_id, agent_id, event_type, "
        "entity_id, context_id, origin, origin_agent_id, received_at, outcome, "
        "detail, invocation_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                r.subscription_id,
                r.agent_id,
                r.event_type,
                r.entity_id,
                r.context_id,
                r.origin,
                r.origin_agent_id,
                r.received_at,
                r.outcome,
                r.detail,
                r.invocation_id,
            )
            for r in rows
        ],
    )


def list_events(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """Every recorded event of an agent, oldest first."""
    rows = conn.execute(
        "SELECT * FROM scheduler_events WHERE agent_id = ? ORDER BY id",
        (agent_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def prune(conn: sqlite3.Connection, before: datetime) -> dict[str, int]:
    """Delete runs and events older than ``before``."""
    cutoff = before.isoformat()
    return {
        "scheduler_runs": conn.execute(
            "DELETE FROM scheduler_runs WHERE at < ?", (cutoff,)
        ).rowcount,
        "scheduler_events": conn.execute(
            "DELETE FROM scheduler_events WHERE received_at < ?", (cutoff,)
        ).rowcount,
    }
