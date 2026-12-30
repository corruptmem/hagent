"""The hand-over of the news of the rooms (TASK-276, design section 7.8).

The app writes the inbox item and the cursor of the member in one transaction. So
a crash neither loses news nor gives it two times. The times of the messages give
the time of the hand-over, so nothing else must stay across a restart.

The agent can need a start of its machine to read the news. ``room_wakes`` holds
this wish until the machine runs, because a start can fail. A failed start also
leaves ``room_hearing.hears`` false, whoever asked for the start. So the new messages
of an agent with an ``unconfirmed`` start also make a wish.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from hagent_app.machine.inbox import InboxError, put_news, waiting_news
from hagent_app.rooms.hearing import Heard, heard
from hagent_app.rooms.store import Known, _members
from hagent_app.storage.database import transaction

_LOG = logging.getLogger(__name__)

# The time after the last new message, and the longest time after the first one.
SETTLE: Final = timedelta(seconds=5)
LONGEST: Final = timedelta(seconds=30)
# The time to the next try after a full inbox or a fault.
RETRY_SECONDS: Final = 30.0
# The time to the next start of a machine that did not start. It doubles.
FIRST_WAKE: Final = timedelta(minutes=1)
LONGEST_WAKE: Final = timedelta(minutes=30)
# The members of one database call: other work runs between two calls.
GROUP: Final = 20
# One new notification per minute for a full hour, twice the quiet threshold.
# This window is independent of mentions, which start invocations.
NEWS_PER_HOUR = 60

# A member that hears the room, with messages after its cursor.
_BEHIND = (
    " FROM room_members m JOIN rooms r ON r.id = m.room_id"
    " LEFT JOIN room_hearing h ON h.agent_id = m.agent_id"
    " WHERE m.hears = 'all' AND r.paused_at IS NULL"
    " AND m.heard < COALESCE(r.quiet_after, r.last_message)"
)


@dataclass(frozen=True, slots=True)
class Handed:
    """News that is in the inbox of an agent now."""

    room_id: str
    agent_id: str


@dataclass(frozen=True, slots=True)
class Unheard:
    """The messages after the cursor of a member that are news for it. ``last``
    is the next value of the cursor."""

    room: str
    last: int
    can_hear: bool
    found: list[Heard]


def repair(conn: sqlite3.Connection) -> None:
    """Correct what an older release left: a member with no cursor starts at the
    newest message, and a message of a person ends the quiet state."""
    with transaction(conn):
        conn.execute(
            "UPDATE room_members SET heard ="
            " (SELECT last_message FROM rooms WHERE id = room_id) WHERE heard IS NULL"
        )
        conn.execute(
            "UPDATE rooms SET quiet_after = NULL WHERE quiet_after IS NOT NULL"
            " AND EXISTS (SELECT 1 FROM room_messages m WHERE m.room_id = rooms.id"
            " AND m.id > rooms.quiet_after AND m.sender_kind = 'person')"
        )


@contextlib.contextmanager
def _alone(conn: sqlite3.Connection) -> Iterator[None]:
    """The work for one member in a transaction: a fault undoes only this."""
    conn.execute("SAVEPOINT member")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO member")
        raise
    finally:
        conn.execute("RELEASE member")


def behind(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """The members (room ID, agent ID) that can have news."""
    rows = conn.execute(f"SELECT m.room_id, m.agent_id{_BEHIND} AND h.hears = 1")
    return [(r[0], r[1]) for r in rows.fetchall()]


def hand_over(
    conn: sqlite3.Connection,
    members: Sequence[tuple[str, str]],
    known: Known,
    now: datetime,
) -> tuple[list[Handed], float | None]:
    """Put the news of ``members`` that is due into the inboxes. Return it, and
    the seconds to the next news, or ``None`` when no message waits. The members
    are one transaction, because each commit waits for the disk. A fault of one
    member does not stop the others."""
    handed: list[Handed] = []
    waits: list[float] = []
    with transaction(conn):
        for room_id, agent_id in members:
            try:
                with _alone(conn):
                    found = _hand_over(conn, room_id, agent_id, known, now)
            except InboxError as err:
                _LOG.warning("no room news for agent %s: %s", agent_id, err)
                found = RETRY_SECONDS
            except Exception:
                _LOG.exception("no news of %s for agent %s", room_id, agent_id)
                found = RETRY_SECONDS
            if isinstance(found, Handed):
                handed.append(found)
            elif found is not None:
                waits.append(found)
    return handed, min(waits, default=None)


def _unheard(
    conn: sqlite3.Connection, room_id: str, agent_id: str, known: Known
) -> Unheard | None:
    """What the member did not hear yet. A mention that the router does not have
    yet ends it: a refusal makes the message news, so the cursor must not pass
    it."""
    row = conn.execute(
        "SELECT r.name, m.heard, h.hears,"  # noqa: S608 - fixed text
        " COALESCE(r.quiet_after, r.last_message) AS last,"
        " (SELECT MIN(n.message_id) FROM room_mentions n WHERE n.room_id = m.room_id"
        " AND n.agent_id = m.agent_id AND n.state = 'pending'"
        f" AND n.message_id > m.heard) AS pending{_BEHIND}"
        " AND m.room_id = ? AND m.agent_id = ?",
        (room_id, agent_id),
    ).fetchone()
    me = _members(conn, room_id, [agent_id], known).get(agent_id)
    if row is None or me is None or not me.agent.enabled:
        return None
    last = int(row["last"])
    if row["pending"] is not None:
        last = min(last, int(row["pending"]) - 1)
    span = (int(row["heard"]), last)
    found = heard(conn, room_id, me, span, known)
    return Unheard(row["name"], last, bool(row["hears"]), found)


def _admit_news(
    conn: sqlite3.Connection, recipient: str, messages: list[Heard], now: datetime
) -> list[Heard]:
    """Charge one new item to each participating agent. The savepoint
    rolls this back if the inbox refuses the item."""
    since = (now - timedelta(hours=1)).isoformat(timespec="microseconds")
    accepted = set()
    for sender in {m.sender for m in messages if m.sender is not None}:
        count = conn.execute(
            "SELECT count(*) FROM room_news_rate WHERE sender=? AND"
            " recipient=? AND at>?",
            (sender, recipient, since),
        ).fetchone()[0]
        if count < NEWS_PER_HOUR:
            conn.execute(
                "INSERT INTO room_news_rate(sender,recipient,at) VALUES(?,?,?)",
                (sender, recipient, now.isoformat(timespec="microseconds")),
            )
            accepted.add(sender)
    return [m for m in messages if m.sender is None or m.sender in accepted]


def _hand_over(
    conn: sqlite3.Connection, room_id: str, agent_id: str, known: Known, now: datetime
) -> Handed | float | None:
    """The hand-over to one member: the news, or the seconds until it is due."""
    news = _unheard(conn, room_id, agent_id, known)
    if news is None or not news.can_hear:
        return None
    handed = None
    if news.found:
        # The agent did not read the waiting item yet, so it can grow at once.
        waiting = waiting_news(conn, agent_id, room_id)
        wait = 0.0 if waiting else _wait(news.found, now)
        if wait > 0:
            return wait
        # A merge does not wake the agent a second time. Advance the cursor
        # even if every sender has reached the limit.
        found = news.found if waiting else _admit_news(conn, agent_id, news.found, now)
    else:
        found = []
    if found:
        put_news(
            conn,
            agent_id,
            {"id": room_id, "name": news.room},
            (found[0].id, found[-1].id, len(found)),
            now=now,
        )
        conn.execute(
            "INSERT INTO room_wakes (agent_id, tries, next_at) VALUES (?, 0, ?)"
            " ON CONFLICT (agent_id) DO UPDATE SET next_at = excluded.next_at",
            (agent_id, now.isoformat()),
        )
        handed = Handed(room_id, agent_id)
    conn.execute(
        "UPDATE room_members SET heard = ? WHERE room_id = ? AND agent_id = ?",
        (news.last, room_id, agent_id),
    )
    return handed


def wakes(
    conn: sqlite3.Connection, known: Known, now: datetime
) -> tuple[list[str], float | None]:
    """The agents whose machine must start now for their news, and the seconds to
    the next try. A machine that the operator stopped stays off, and an agent
    that is off gets its start when it is on again."""
    start: list[str] = []
    waits: list[float] = []
    with transaction(conn):
        # The first try is at the due time of the messages, not at ``next_at``.
        conn.execute(
            "INSERT OR IGNORE INTO room_wakes (agent_id, tries, next_at)"
            f" SELECT DISTINCT m.agent_id, 0, ?{_BEHIND} AND h.unconfirmed = 1",
            ((now + FIRST_WAKE).isoformat(),),
        )
        for row in conn.execute(
            "SELECT w.* FROM room_wakes w JOIN agents a ON a.id = w.agent_id"
            " WHERE a.enabled = 1 AND NOT EXISTS"
            " (SELECT 1 FROM machine_holds o WHERE o.agent_id = w.agent_id)"
        ).fetchall():
            agent_id = str(row["agent_id"])
            try:
                with _alone(conn):
                    wait = _next_wake(conn, row, known, now)
            except Exception:
                _LOG.exception("cannot start agent %s for its news", agent_id)
                wait = RETRY_SECONDS
            if wait is None:
                _end_wish(conn, agent_id)
            elif wait > 0:
                waits.append(wait)
            else:
                start.append(agent_id)
                tries = int(row["tries"])
                pause = min(FIRST_WAKE * 2 ** min(tries, 10), LONGEST_WAKE)
                conn.execute(
                    "UPDATE room_wakes SET tries = ?, tried_at = ?, next_at = ?"
                    " WHERE agent_id = ?",
                    (
                        tries + 1,
                        now.isoformat(),
                        (now + pause).isoformat(),
                        agent_id,
                    ),
                )
                waits.append(pause.total_seconds())
    return start, min(waits, default=None)


def _next_wake(
    conn: sqlite3.Connection, row: sqlite3.Row, known: Known, now: datetime
) -> float | None:
    """The seconds to the next start: after a time, or for a new message that is
    due. ``None``: no news waits any more, for example after a pause."""
    agent_id = str(row["agent_id"])
    waits = []
    rooms = conn.execute(
        f"SELECT m.room_id{_BEHIND} AND m.agent_id = ?",
        (agent_id,),
    ).fetchall()
    tried = row["tried_at"] and datetime.fromisoformat(row["tried_at"])
    waiting = _has_news(conn, agent_id)
    for room in rooms:
        news = _unheard(conn, room["room_id"], agent_id, known)
        if news is None or not news.found:
            continue
        waiting = True
        new = [m for m in news.found if tried is None or m.at > tried]
        if new:
            waits.append(_wait(new, now))
    if not waiting:
        return None
    left = datetime.fromisoformat(row["next_at"]) - now
    # The clock went back: do not wait until it is there again.
    waits.append(0.0 if left > LONGEST_WAKE else left.total_seconds())
    return max(0.0, min(waits))


def _has_news(conn: sqlite3.Connection, agent_id: str) -> bool:
    """An item that no read took waits, of a room with no pause."""
    row = conn.execute(
        "SELECT 1 FROM machine_inbox x INDEXED BY machine_inbox_rooms"
        " JOIN rooms r ON r.id = json_extract(x.data, '$.room.id')"
        " WHERE x.agent_id = ? AND x.kind IN ('room', 'room_news')"
        " AND x.state IN ('queued', 'leased') AND x.kind = 'room_news'"
        " AND x.state = 'queued' AND r.paused_at IS NULL LIMIT 1",
        (agent_id,),
    ).fetchone()
    return row is not None


def _end_wish(conn: sqlite3.Connection, agent_id: str) -> None:
    conn.execute("DELETE FROM room_wakes WHERE agent_id = ?", (agent_id,))


def woke(conn: sqlite3.Connection, agent_id: str) -> None:
    """The machine runs: the news wants no start any more. A program that never
    says that it can hear then causes no more starts."""
    with transaction(conn):
        _end_wish(conn, agent_id)
        conn.execute(
            "UPDATE room_hearing SET unconfirmed = 0 WHERE agent_id = ?", (agent_id,)
        )


def _wait(found: list[Heard], now: datetime) -> float:
    if now < found[-1].at:
        # The clock went back: do not wait until it is there again.
        return 0.0
    due = min(found[-1].at + SETTLE, found[0].at + LONGEST)
    return (due - now).total_seconds()
