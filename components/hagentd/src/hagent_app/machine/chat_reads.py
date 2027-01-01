"""The unread messages of each chat (TASK-267.3).

Terms:

- **Position**: the number of a message in the order in which the messages
  ended (``machine_chat_order``). It only grows. A draft gets its number at
  its end, so a reader who saw a part of it still has it unread.
- **Reader**: the HA user who signed in, or ``ALL`` for all people while the
  login is off. So two devices of one person show the same count.

A text message of the agent and the card of a harness request count. A step, an
interim message and a message of the operator do not count.

A reader has one position in each chat. A chat with no position of the reader
uses the position at which the reader first asked: a new person does not start
with the whole history as unread.
"""

from __future__ import annotations

import sqlite3

from hagent_app.storage.database import transaction

# The reader while the login is off.
ALL = ""
# The count stops here. The UI then shows "99+".
MAX_UNREAD = 100


def message_ended(
    conn: sqlite3.Connection, agent_id: str, ident: str, now: str
) -> None:
    """Give a message its position, in the transaction of the caller. Do
    nothing for a draft, a step, an interim message and a message with no text."""
    conn.execute(
        "INSERT OR IGNORE INTO machine_chat_order (agent_id, message_id, at)"
        " SELECT m.agent_id, m.id, ? FROM machine_messages m"
        " JOIN code_chat_posts p ON p.id = m.id"
        " WHERE m.id = ? AND m.agent_id = ? AND m.kind = 'text'"
        " AND m.state != 'draft' AND m.interim = 0 AND p.text != ''",
        (now, ident, agent_id),
    )


def last_position(conn: sqlite3.Connection, agent_id: str) -> int:
    """The position of the newest message of the agent, or 0."""
    row = conn.execute(
        "SELECT MAX(seq) FROM machine_chat_order WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return int(row[0] or 0)


def _start(conn: sqlite3.Connection, reader: str) -> int:
    """The position at which the reader first asked. The first call stores
    it (in the transaction of the caller)."""
    conn.execute(
        "INSERT OR IGNORE INTO machine_chat_readers (reader, seq)"
        " SELECT ?, COALESCE(MAX(seq), 0) FROM machine_chat_order",
        (reader,),
    )
    row = conn.execute(
        "SELECT seq FROM machine_chat_readers WHERE reader = ?", (reader,)
    ).fetchone()
    return int(row[0])


def unread_counts(
    conn: sqlite3.Connection, agent_ids: list[str], reader: str
) -> dict[str, int]:
    """The unread messages of each agent, at most ``MAX_UNREAD``."""
    with transaction(conn):
        start = _start(conn, reader)
    reads = {
        str(r["agent_id"]): int(r["seq"])
        for r in conn.execute(
            "SELECT agent_id, seq FROM machine_chat_reads WHERE reader = ?", (reader,)
        )
    }
    return {
        agent_id: int(
            conn.execute(
                "SELECT COUNT(*) FROM (SELECT 1 FROM machine_chat_order"
                " WHERE agent_id = ? AND seq > ? LIMIT ?)",
                (agent_id, reads.get(agent_id, start), MAX_UNREAD),
            ).fetchone()[0]
        )
        for agent_id in agent_ids
    }


def mark_read(
    conn: sqlite3.Connection, agent_id: str, reader: str, position: int
) -> bool:
    """Move the reader to ``position`` in the chat of the agent, but not past
    its newest message, and never back. Return True when it moved."""
    with transaction(conn):
        start = _start(conn, reader)
        row = conn.execute(
            "SELECT seq FROM machine_chat_reads WHERE agent_id = ? AND reader = ?",
            (agent_id, reader),
        ).fetchone()
        now = start if row is None else int(row[0])
        # A number above the newest message would hide later messages.
        new = min(position, last_position(conn, agent_id))
        if new <= now:
            return False
        conn.execute(
            "INSERT INTO machine_chat_reads (agent_id, reader, seq) VALUES (?, ?, ?)"
            " ON CONFLICT (agent_id, reader) DO UPDATE SET seq = excluded.seq",
            (agent_id, reader, new),
        )
        return True
