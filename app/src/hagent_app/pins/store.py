"""The SQL of the pins of code agents (TASK-158).

Terms:

- **Chat message of the agent**: a message that a code agent wrote in its
  chat. There are two kinds. A **post** is a message that the agent posted
  with ``self.pin`` (a row of ``code_chat_posts``). A **turn reply** is the
  final text of a conversation turn that ended ok (``code_turns.reply``).
- **Message ID**: the ID of a chat message of the agent. ``post-<32 hex>``
  names a post. ``turn-<turn ID>`` names a turn reply.
- **Pin**: a mark on one chat message of the agent. It says that the
  message needs a response from the operator. A pin is **open** until the
  operator or the agent unpins it. A message has at most one open pin.
- **Reply**: a chat message of the operator that answers a pin.

Each function takes the agent ID, and each statement filters by it. So a
pin, a post or a turn of another agent is ``not_found``, as a missing ID
is.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any

# The most open pins of one agent. It only stops a runaway agent. The
# stall pin of the app does not count against it (TASK-159 review N3).
MAX_OPEN_PINS = 20
# The title of the stall pin: the pin that the app posts when a goal stops
# with no progress (``code/goal.py``). Only the app uses this title. The
# agent cannot unpin such a pin: the operator unpins it, replies to it or
# resumes the goal.
STALL_TITLE = "Goal paused: the agent needs the operator"
MAX_TITLE_CHARS = 120
MAX_POST_CHARS = 8000
# The most replies of one pin in a list. The newest replies stay.
MAX_LIST_REPLIES = 20
# The most characters of a quoted message in a list or a wake reason.
QUOTE_CHARS = 2000
POST_PREFIX = "post-"
TURN_PREFIX = "turn-"
AGENT_UNPIN = "agent"
_POST_ID = re.compile(r"post-[0-9a-f]{32}")
_TURN_ID = re.compile(r"turn-[0-9]{1,18}")
PIN_ID = re.compile(r"[0-9a-f]{32}")


class PinError(Exception):
    """A refused pin action, with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Message:
    """One chat message of the agent."""

    id: str
    text: str
    at: str | None
    turn_id: int | None


def new_id() -> str:
    """A new random ID (32 hex characters)."""
    return uuid.uuid4().hex


def clean_title(title: str) -> str:
    """The title on one line, without outer spaces. Raise ``PinError``."""
    flat = " ".join(title.split())
    if not flat:
        raise PinError("invalid_arguments", "the title is empty")
    if len(flat) > MAX_TITLE_CHARS:
        raise PinError(
            "invalid_arguments",
            f"the title has more than {MAX_TITLE_CHARS} characters",
        )
    return flat


def valid_message_id(message_id: str) -> bool:
    """True when ``message_id`` has the form of a message ID."""
    return bool(_POST_ID.fullmatch(message_id) or _TURN_ID.fullmatch(message_id))


def add_post(  # noqa: PLR0913 - one column each
    conn: sqlite3.Connection,
    agent_id: str,
    text: str,
    *,
    origin: str,
    turn_id: int | None,
    invocation_id: str | None,
    at: str,
) -> str:
    """Store one post of the agent. Return its message ID."""
    ident = new_id()
    conn.execute(
        "INSERT INTO code_chat_posts (id, agent_id, turn_id, invocation_id, "
        "origin, text, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (ident, agent_id, turn_id, invocation_id, origin, text, at),
    )
    return POST_PREFIX + ident


def message(conn: sqlite3.Connection, agent_id: str, message_id: str) -> Message | None:
    """One chat message of the agent, or ``None``."""
    if _POST_ID.fullmatch(message_id):
        row = conn.execute(
            "SELECT text, created_at, turn_id FROM code_chat_posts "
            "WHERE id = ? AND agent_id = ?",
            (message_id.removeprefix(POST_PREFIX), agent_id),
        ).fetchone()
        if row is None:
            return None
        return Message(message_id, row[0], row[1], row[2])
    if _TURN_ID.fullmatch(message_id):
        turn = int(message_id.removeprefix(TURN_PREFIX))
        row = conn.execute(
            "SELECT reply, ended_at FROM code_turns "
            "WHERE id = ? AND agent_id = ? AND status = 'ok'",
            (turn, agent_id),
        ).fetchone()
        if row is None or not row[0]:
            return None
        return Message(message_id, row[0], row[1], turn)
    return None


def open_count(conn: sqlite3.Connection, agent_id: str) -> int:
    """The number of open pins of the agent. The pin of a harness request
    (an app card of a machine agent, TASK-210.17) does not count."""
    row = conn.execute(
        "SELECT COUNT(*) FROM code_pins p WHERE p.agent_id = ?"
        " AND p.unpinned_at IS NULL AND NOT EXISTS (SELECT 1 FROM machine_messages m"
        " WHERE m.id = substr(p.message_id, 6) AND m.request_id IS NOT NULL)",
        (agent_id,),
    ).fetchone()
    return int(row[0])


def open_pin_of(conn: sqlite3.Connection, agent_id: str, message_id: str) -> str | None:
    """The ID of the open pin of a message, or ``None``."""
    row = conn.execute(
        "SELECT id FROM code_pins WHERE agent_id = ? AND message_id = ? "
        "AND unpinned_at IS NULL",
        (agent_id, message_id),
    ).fetchone()
    return None if row is None else str(row[0])


def pin(  # noqa: PLR0913 - one argument per column, and the limit switch
    conn: sqlite3.Connection,
    agent_id: str,
    message_id: str,
    title: str,
    at: str,
    *,
    limit: bool = True,
) -> tuple[str, bool]:
    """Pin one chat message of the agent. Return the pin ID and True for a
    new pin. An open pin of the message stays, with its title: the result
    is its ID and False. Raise ``PinError``: ``not_found`` or
    ``pin_limit``. ``limit=False``: a pin of the app that may go over
    ``MAX_OPEN_PINS``."""
    if message(conn, agent_id, message_id) is None:
        raise PinError(
            "not_found", f"you have no chat message with the ID {message_id!r}"
        )
    found = open_pin_of(conn, agent_id, message_id)
    if found is not None:
        return found, False
    count = open_count(conn, agent_id)
    if limit and count >= MAX_OPEN_PINS:
        raise PinError(
            "pin_limit",
            f"you have {count} open pins; the limit is {MAX_OPEN_PINS}. Unpin "
            "a resolved pin with self.unpin first",
        )
    ident = new_id()
    conn.execute(
        "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (ident, agent_id, message_id, title, at),
    )
    return ident, True


def get(conn: sqlite3.Connection, agent_id: str, pin_id: str) -> dict[str, Any] | None:
    """One pin of the agent with its message and replies, or ``None``."""
    row = conn.execute(
        "SELECT * FROM code_pins WHERE id = ? AND agent_id = ?", (pin_id, agent_id)
    ).fetchone()
    return None if row is None else _pin(conn, row, all_replies=True)


def unpin(
    conn: sqlite3.Connection, agent_id: str, pin_id: str, by: str, at: str
) -> bool:
    """Unpin an open pin of the agent. Return False when it was not open.
    Raise ``PinError`` ``not_found`` for a pin that the agent does not
    have."""
    row = conn.execute(
        "SELECT unpinned_at FROM code_pins WHERE id = ? AND agent_id = ?",
        (pin_id, agent_id),
    ).fetchone()
    if row is None:
        raise PinError("not_found", f"no pin with the ID {pin_id!r}")
    if row[0] is not None:
        return False
    conn.execute(
        "UPDATE code_pins SET unpinned_at = ?, unpinned_by = ? "
        "WHERE id = ? AND agent_id = ? AND unpinned_at IS NULL",
        (at, by, pin_id, agent_id),
    )
    return True


def add_reply(  # noqa: PLR0913 - one column each
    conn: sqlite3.Connection,
    agent_id: str,
    pin_id: str,
    *,
    invocation_id: str,
    user_id: str | None,
    text: str,
    at: str,
) -> None:
    """Store one reply of the operator to a pin of the agent."""
    found = conn.execute(
        "SELECT 1 FROM code_pins WHERE id = ? AND agent_id = ?", (pin_id, agent_id)
    ).fetchone()
    if found is None:
        raise PinError("not_found", f"no pin with the ID {pin_id!r}")
    conn.execute(
        "INSERT INTO code_pin_replies (pin_id, invocation_id, user_id, text, "
        "created_at) VALUES (?, ?, ?, ?, ?)",
        (pin_id, invocation_id, user_id, text, at),
    )


def list_pins(
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    open_only: bool,
    limit: int = 100,
    replies: str = "1 = 1",
) -> list[dict[str, Any]]:
    """The pins of the agent, newest first. ``replies`` is a fixed SQL test
    of the rows of ``code_pin_replies`` to show."""
    where = "agent_id = ?" + (" AND unpinned_at IS NULL" if open_only else "")
    rows = conn.execute(
        f"SELECT * FROM code_pins WHERE {where} "  # noqa: S608 - fixed text
        "ORDER BY pinned_at DESC, id LIMIT ?",
        (agent_id, limit),
    ).fetchall()
    return [_pin(conn, row, all_replies=False, shown=replies) for row in rows]


def open_pins_all(conn: sqlite3.Connection, limit: int = 500) -> list[dict[str, Any]]:
    """The open pins of all agents that exist, newest first, with the agent
    name."""
    rows = conn.execute(
        "SELECT p.*, a.name AS agent_name FROM code_pins AS p "
        "JOIN agents AS a ON a.id = p.agent_id "
        "WHERE p.unpinned_at IS NULL AND a.deleted_at IS NULL "
        "ORDER BY p.pinned_at DESC, p.id LIMIT ?",
        (limit,),
    ).fetchall()
    found = []
    for row in rows:
        item = _pin(conn, row, all_replies=False)
        item["agent_name"] = row["agent_name"]
        found.append(item)
    return found


def open_titles(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    """The titles of the open pins of the agent, oldest first."""
    return [
        str(r[0])
        for r in conn.execute(
            "SELECT title FROM code_pins WHERE agent_id = ? AND unpinned_at IS NULL "
            "ORDER BY pinned_at, id",
            (agent_id,),
        )
    ]


def posts_of_turns(
    conn: sqlite3.Connection, agent_id: str, turn_ids: list[int]
) -> dict[int, list[dict[str, Any]]]:
    """The posts of the agent in each turn of ``turn_ids``, oldest first."""
    if not turn_ids:
        return {}
    marks = ",".join("?" * len(turn_ids))
    rows = conn.execute(
        "SELECT id, turn_id, text, created_at FROM code_chat_posts "  # noqa: S608
        f"WHERE agent_id = ? AND turn_id IN ({marks}) ORDER BY created_at, id",
        (agent_id, *turn_ids),
    ).fetchall()
    found: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault(int(row["turn_id"]), []).append(
            {
                "message_id": POST_PREFIX + row["id"],
                "text": row["text"],
                "at": row["created_at"],
            }
        )
    return found


def posts_without_turn(
    conn: sqlite3.Connection,
    agent_id: str,
    after: str | None,
    until: str | None,
) -> list[dict[str, Any]]:
    """The posts of the agent with no turn (handler code, migration), oldest
    first: each one at or after ``after`` and before ``until``. ``None``
    gives no bound."""
    rows = conn.execute(
        "SELECT id, text, created_at FROM code_chat_posts "
        "WHERE agent_id = ? AND turn_id IS NULL "
        "AND (? IS NULL OR created_at >= ?) AND (? IS NULL OR created_at < ?) "
        "ORDER BY created_at, id",
        (agent_id, after, after, until, until),
    ).fetchall()
    return [
        {
            "message_id": POST_PREFIX + row["id"],
            "text": row["text"],
            "at": row["created_at"],
        }
        for row in rows
    ]


def _critical(conn: sqlite3.Connection, agent_id: str, message_id: str) -> bool:
    """True if the agent sent the pinned message as a critical notice and
    the operator lets it (``machine.notify_critical`` of the definition).
    Only a machine agent sends one."""
    if not _POST_ID.fullmatch(message_id):
        return False
    row = conn.execute(
        "SELECT 1 FROM machine_messages AS m "
        "JOIN agents AS a ON a.id = m.agent_id "
        "JOIN agent_versions AS v "
        "ON v.agent_id = a.id AND v.version = a.current_version "
        "WHERE m.id = ? AND m.agent_id = ? AND m.notify = 'critical' "
        "AND json_extract(v.definition, '$.machine.notify_critical') = 1",
        (message_id.removeprefix(POST_PREFIX), agent_id),
    ).fetchone()
    return row is not None


def _subject(
    conn: sqlite3.Connection, agent_id: str, message_id: str
) -> dict[str, Any]:
    """What the pin asks of the operator (TASK-210.26): ``kind`` is
    ``question``, ``request`` (a harness request) or ``notice``. ``state`` is
    the state of the question or the request, else null. ``question`` holds
    what a client needs to show the question."""
    notice: dict[str, Any] = {"kind": "notice", "state": None, "question": None}
    if not _POST_ID.fullmatch(message_id):
        return notice
    row = conn.execute(
        "SELECT m.question_state, m.choices, m.expires_at, m.request_id,"
        " r.state AS request_state FROM machine_messages AS m"
        " LEFT JOIN machine_requests AS r"
        " ON r.id = m.request_id AND r.agent_id = m.agent_id"
        " WHERE m.id = ? AND m.agent_id = ?",
        (message_id.removeprefix(POST_PREFIX), agent_id),
    ).fetchone()
    if row is None:
        return notice
    if row["request_id"] is not None:
        return {"kind": "request", "state": row["request_state"], "question": None}
    if row["question_state"] is None:
        return notice
    return {
        "kind": "question",
        "state": row["question_state"],
        "question": {
            "choices": json.loads(row["choices"] or "[]"),
            "expires_at": row["expires_at"],
        },
    }


def _pin(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    all_replies: bool,
    shown: str = "1 = 1",
) -> dict[str, Any]:
    """The JSON form of one pin row."""
    agent_id = row["agent_id"]
    found = message(conn, agent_id, row["message_id"])
    replies = conn.execute(
        "SELECT invocation_id, user_id, text, created_at FROM code_pin_replies "  # noqa: S608 - fixed text
        f"WHERE pin_id = ? AND {shown} ORDER BY id DESC LIMIT ?",
        (row["id"], -1 if all_replies else MAX_LIST_REPLIES),
    ).fetchall()
    count = conn.execute(
        f"SELECT COUNT(*) FROM code_pin_replies WHERE pin_id = ? AND {shown}",  # noqa: S608
        (row["id"],),
    ).fetchone()[0]
    return {
        "id": row["id"],
        "agent_id": agent_id,
        "message_id": row["message_id"],
        "title": row["title"],
        "pinned_at": row["pinned_at"],
        "open": row["unpinned_at"] is None,
        "critical": _critical(conn, agent_id, row["message_id"]),
        **_subject(conn, agent_id, row["message_id"]),
        "unpinned_at": row["unpinned_at"],
        "unpinned_by": row["unpinned_by"],
        "message": None
        if found is None
        else {"text": found.text, "at": found.at, "turn_id": found.turn_id},
        "reply_count": int(count),
        "replies": [
            {
                "invocation_id": r["invocation_id"],
                "user_id": r["user_id"],
                "text": r["text"],
                "at": r["created_at"],
            }
            for r in reversed(replies)
        ],
    }
