"""Which messages of a room an agent hears (TASK-276, design section 7.8).

Terms:

- **Hear**: the app gives an agent the new messages of a room, also without a
  mention.
- **News**: one inbox item for the new messages of one room.
- **Cursor**: ``room_members.heard``, the number of the last message that the app
  handed over or left out.

An agent hears a room when its program said so (``room_hearing``) and when no
person set it to mentions only (``room_members.hears``). ``news.py`` makes the
items. The inbox asks ``news_refusal`` before the first read of an item.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hagent_app.peers.rules import sender_refusal
from hagent_app.rooms.store import (
    NOT_FOUND,
    Known,
    Member,
    Refusal,
    RoomError,
    _members,
    _room,
    end_news,
    pair_refusal,
    start_at_newest,
)
from hagent_app.storage.database import transaction


@dataclass(frozen=True, slots=True)
class Heard:
    """A message that is news for an agent."""

    id: int
    at: datetime
    sender: str | None


def heard(
    conn: sqlite3.Connection,
    room_id: str,
    me: Member,
    span: tuple[int, int],
    known: Known | None = None,
) -> list[Heard]:
    """The messages after ``span[0]`` and up to ``span[1]`` that are news for ``me``,
    the oldest first: messages of others that it can read. A mention has its own
    item, so its message is no news, but a refused mention has none. The sender
    must have the permission now, as for a mention."""
    agent_id = me.agent.id
    rows = conn.execute(
        "SELECT m.id, m.at, m.sender_kind, m.sender_id FROM room_messages m"
        " WHERE m.room_id = ? AND m.id > ? AND m.id <= ?"
        " AND NOT (m.sender_kind = 'agent' AND m.sender_id = ?)"
        " AND NOT EXISTS (SELECT 1 FROM room_withheld w WHERE w.room_id = m.room_id"
        " AND w.message_id = m.id AND w.agent_id = ?)"
        " AND NOT EXISTS (SELECT 1 FROM room_mentions n WHERE n.room_id = m.room_id"
        " AND n.message_id = m.id AND n.agent_id = ? AND n.state != 'refused')"
        " ORDER BY m.id",
        (room_id, *span, agent_id, agent_id, agent_id),
    ).fetchall()
    senders = {str(r["sender_id"]) for r in rows if r["sender_kind"] == "agent"}
    talking = {
        other.agent.id
        for other in _members(conn, room_id, senders, known).values()
        if (sender_refusal(other.agent) or pair_refusal(other, me)) is None
    }
    return [
        Heard(
            int(r["id"]),
            datetime.fromisoformat(r["at"]),
            r["sender_id"] if r["sender_kind"] == "agent" else None,
        )
        for r in rows
        if r["sender_kind"] == "person" or r["sender_id"] in talking
    ]


def news_refusal(
    conn: sqlite3.Connection, agent_id: str, data: Mapping[str, Any]
) -> Refusal | None:
    """Why the news ``data`` must not reach ``agent_id`` now, or ``None``: as
    ``store.wake_refusal`` for a mention. After ``peer_off`` the item waits: the
    agent can be on again."""
    room_id = str(data["room"]["id"])
    row = conn.execute(
        "SELECT r.paused_at, m.hears FROM room_members m JOIN rooms r"
        " ON r.id = m.room_id WHERE m.room_id = ? AND m.agent_id = ?",
        (room_id, agent_id),
    ).fetchone()
    me = _members(conn, room_id, [agent_id]).get(agent_id)
    if row is None or me is None:
        return "not_member", "the agent is not in the room"
    if row["paused_at"] is not None:
        return "room_paused", "a person paused the room"
    if row["hears"] != "all":
        return "mentions_only", "a person set the agent to mentions only"
    if not me.agent.enabled:
        return "peer_off", "the agent is turned off"
    if not heard(conn, room_id, me, (int(data["from"]) - 1, int(data["to"]))):
        return "no_message", "no message of the item may reach the agent now"
    return None


def set_hears(
    conn: sqlite3.Connection, room_id: str, agent_id: str, hears: str
) -> None:
    """A person sets what a member hears. ``all`` starts at the newest message."""
    with transaction(conn):
        _room(conn, room_id)
        row = conn.execute(
            "SELECT hears FROM room_members WHERE room_id = ? AND agent_id = ?",
            (room_id, agent_id),
        ).fetchone()
        if row is None:
            raise RoomError("not_found", NOT_FOUND)
        if row["hears"] == hears:
            return
        conn.execute(
            "UPDATE room_members SET hears = ? WHERE room_id = ? AND agent_id = ?",
            (hears, room_id, agent_id),
        )
        start_at_newest(conn, room_id, agent_id)


def can_hear(conn: sqlite3.Connection, agent_id: str) -> bool:
    """The program of the agent said that it knows news."""
    row = conn.execute(
        "SELECT hears FROM room_hearing WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return row is not None and bool(row["hears"])


def set_hearing(
    conn: sqlite3.Connection, agent_id: str, *, hears: bool, starting: bool = False
) -> tuple[bool, list[str]]:
    """The program of the agent says if it knows news. Return if this changed, and
    the rooms of the agent that it changed.

    The first ``True`` starts each room at the newest message: old messages are
    no news. ``False`` takes back the items that no read took, so that their
    messages are in the news after the next ``True``. The item that the agent has
    stays.

    ``starting``: the app says it, before a start of the machine. The start of an
    agent that could hear is unconfirmed until the machine runs (``news.woke``) or
    its program calls."""
    with transaction(conn):
        rooms = [
            str(r[0])
            for r in conn.execute(
                "SELECT room_id FROM room_members WHERE agent_id = ?", (agent_id,)
            ).fetchall()
        ]
        row = conn.execute(
            "SELECT hears FROM room_hearing WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is not None:
            conn.execute(
                "UPDATE room_hearing SET unconfirmed = ? AND (hears OR unconfirmed)"
                " WHERE agent_id = ?",
                (int(starting), agent_id),
            )
        if (row is not None and bool(row["hears"])) == hears:
            return False, []
        if row is None:
            for room_id in rooms:
                start_at_newest(conn, room_id, agent_id)
        elif not hears:
            for data in end_news(conn, agent_id):
                conn.execute(
                    "UPDATE room_members SET heard = MIN(heard, ?)"
                    " WHERE room_id = ? AND agent_id = ?",
                    (int(data["from"]) - 1, data["room"]["id"], agent_id),
                )
        conn.execute(
            "INSERT INTO room_hearing (agent_id, hears) VALUES (?, ?)"
            " ON CONFLICT (agent_id) DO UPDATE SET hears = excluded.hears",
            (agent_id, int(hears)),
        )
    return True, rooms


def mark_reading(
    conn: sqlite3.Connection, room_id: str, agent_id: str, now: str
) -> bool:
    """The agent read the messages of the room. True when it has an item of the
    room that it did not read with before: it reads now."""
    changed = conn.execute(
        "UPDATE room_members SET read_item = x.item FROM (SELECT MAX(id) AS item"
        " FROM machine_inbox INDEXED BY machine_inbox_rooms WHERE agent_id = ?"
        " AND kind IN ('room', 'room_news') AND state IN ('queued', 'leased')"
        " AND state = 'leased' AND lease_until > ?"
        " AND json_extract(data, '$.room.id') = ?) x"
        " WHERE room_id = ? AND agent_id = ? AND x.item > read_item",
        (agent_id, now, room_id, room_id, agent_id),
    ).rowcount
    return bool(changed)
