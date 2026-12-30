"""The client IDs of the chat messages of machine agents (TASK-292.41).

The sender of a message gives it an ID. The app claims the ID in the
transaction that writes the invocation of the message, so one ID makes one
message, also when the item of the inbox is not there yet and after a restart.
No time limit frees an ID. It goes free only when the delivery ended with no
item. The record goes with the message (``agents/retention.py``).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Sent:
    """The message of a client ID."""

    invocation_id: str
    options: dict[str, Any]
    #: The row of the inbox item, or ``None`` when no item is there yet.
    item: int | None
    #: The invocation waits or runs, so it can still write the item.
    pending: bool


def claim(  # noqa: PLR0913, PLR0917 - one value for each column
    conn: sqlite3.Connection,
    agent_id: str,
    client_id: str,
    invocation_id: str,
    options: dict[str, Any],
    now: str,
) -> bool:
    """Take the ID for ``invocation_id``. ``False``: another message has it."""
    cursor = conn.execute(
        "INSERT OR IGNORE INTO machine_chat_sends (agent_id, client_id,"
        " invocation_id, options, created_at) VALUES (?, ?, ?, ?, ?)",
        (agent_id, client_id, invocation_id, json.dumps(options), now),
    )
    return cursor.rowcount == 1


def find(conn: sqlite3.Connection, agent_id: str, client_id: str) -> Sent | None:
    row = conn.execute(
        "SELECT s.invocation_id, s.options, s.item_id,"
        " COALESCE(i.status IN ('queued', 'running'), 0)"
        " FROM machine_chat_sends s"
        " LEFT JOIN invocations i ON i.id = s.invocation_id"
        " WHERE s.agent_id = ? AND s.client_id = ?",
        (agent_id, client_id),
    ).fetchone()
    if row is None:
        return None
    return Sent(row[0], json.loads(row[1]), row[2], bool(row[3]))


def delivered(
    conn: sqlite3.Connection, agent_id: str, client_id: str, item_row: int
) -> None:
    """The inbox has the item of the message. Call it in the transaction that
    writes the item."""
    conn.execute(
        "UPDATE machine_chat_sends SET item_id = ?"
        " WHERE agent_id = ? AND client_id = ?",
        (item_row, agent_id, client_id),
    )


def release(
    conn: sqlite3.Connection, agent_id: str, client_id: str, invocation_id: str
) -> None:
    """Free the ID of a message whose delivery ended with no item."""
    conn.execute(
        "DELETE FROM machine_chat_sends WHERE agent_id = ? AND client_id = ?"
        " AND invocation_id = ? AND item_id IS NULL",
        (agent_id, client_id, invocation_id),
    )
