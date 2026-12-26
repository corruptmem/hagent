"""The hand-over of the news of the rooms (TASK-276, design section 7.8).

The app writes the inbox item and the cursor of the member in one transaction. So
a crash neither loses news nor gives it two times. The times of the messages give
the time of the hand-over, so nothing else must stay across a restart.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from hagent_app.machine.inbox import InboxError, put_news, waiting_news
from hagent_app.rooms.hearing import Heard, heard
from hagent_app.rooms.store import _members
from hagent_app.storage.database import transaction

_LOG = logging.getLogger(__name__)

# The time after the last new message, and the longest time after the first one.
SETTLE: Final = timedelta(seconds=5)
LONGEST: Final = timedelta(seconds=30)
# The time to the next try when the inbox of an agent is full.
RETRY_SECONDS: Final = 30.0


@dataclass(frozen=True, slots=True)
class Handed:
    """News that is in the inbox of an agent now. ``merged``: it changed an item
    that waits."""

    room_id: str
    agent_id: str
    merged: bool


def hand_over(
    conn: sqlite3.Connection, now: datetime
) -> tuple[list[Handed], float | None]:
    """Put the news that is due into the inboxes. Return it, and the seconds to
    the next news, or ``None`` when no message waits."""
    rows = conn.execute(
        "SELECT m.room_id, m.agent_id FROM room_hearing h"
        " JOIN room_members m ON m.agent_id = h.agent_id"
        " JOIN rooms r ON r.id = m.room_id WHERE h.hears = 1 AND m.hears = 'all'"
        " AND r.paused_at IS NULL"
        " AND m.heard < COALESCE(r.quiet_after, r.last_message)"
    ).fetchall()
    handed: list[Handed] = []
    waits: list[float] = []
    for row in rows:
        try:
            with transaction(conn):
                found = _hand_over(conn, row["room_id"], row["agent_id"], now)
        except InboxError as err:
            _LOG.warning("no room news for agent %s: %s", row["agent_id"], err)
            found = RETRY_SECONDS
        if isinstance(found, Handed):
            handed.append(found)
        elif found is not None:
            waits.append(found)
    return handed, min(waits, default=None)


def _hand_over(
    conn: sqlite3.Connection, room_id: str, agent_id: str, now: datetime
) -> Handed | float | None:
    """The hand-over to one member: the news, or the seconds until it is due."""
    me = _members(conn, room_id, [agent_id]).get(agent_id)
    if me is None or not me.agent.enabled:
        return None
    room = conn.execute(
        "SELECT r.name, m.heard, COALESCE(r.quiet_after, r.last_message) AS last"
        " FROM rooms r JOIN room_members m ON m.room_id = r.id"
        " WHERE r.id = ? AND m.agent_id = ?",
        (room_id, agent_id),
    ).fetchone()
    last = int(room["last"])
    found = heard(conn, room_id, me, int(room["heard"]), last)
    handed = None
    if found:
        # The agent did not read the waiting item yet, so it can grow at once.
        wait = 0.0 if waiting_news(conn, agent_id, room_id) else _wait(found, now)
        if wait > 0:
            return wait
        put = put_news(
            conn,
            agent_id,
            {"id": room_id, "name": room["name"]},
            (found[0].id, found[-1].id, len(found)),
            now=now,
        )
        handed = Handed(room_id, agent_id, put.merged)
    conn.execute(
        "UPDATE room_members SET heard = ? WHERE room_id = ? AND agent_id = ?",
        (last, room_id, agent_id),
    )
    return handed


def _wait(found: list[Heard], now: datetime) -> float:
    if now < found[-1].at:
        # The clock went back: do not wait until it is there again.
        return 0.0
    due = min(found[-1].at + SETTLE, found[0].at + LONGEST)
    return (due - now).total_seconds()
