"""The reactions on room messages (TASK-276, design section 7.8).

A **reaction** is one emoji of a sender on a message. It wakes nobody. Both calls
are idempotent: a repeat changes nothing.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any, Final

import regex

from hagent_app.rooms.store import RoomError, Sender, _acting, _room_of
from hagent_app.storage.database import transaction

# The emojis of one sender on a message, and the different ones on a message.
MAX_OWN: Final = 5
MAX_EMOJIS: Final = 20

# One emoji character with its form: a skin tone, or U+FE0F (the emoji form of a
# character that also has a text form).
_PART = (
    r"(?:\p{Emoji_Modifier_Base}\p{Emoji_Modifier}"
    r"|(?=\p{Emoji})\p{Extended_Pictographic}\uFE0F?)"
)
# At most five parts with U+200D between them: a family has four.
_JOINED = rf"{_PART}(?:\u200D{_PART}){{0,4}}"
_FLAG = r"\p{Regional_Indicator}{2}"
# The flag of a region: a black flag, tag characters and the end tag.
_REGION = r"\U0001F3F4[\U000E0030-\U000E0039\U000E0061-\U000E007A]{3,6}\U000E007F"
_KEYCAP = r"[0-9#*]\uFE0F?\u20E3"
_EMOJI = regex.compile(rf"{_REGION}|{_FLAG}|{_KEYCAP}|{_JOINED}")
_TEXT_FORM = regex.compile(
    r"((?=\p{Extended_Pictographic})\P{Emoji_Presentation})"
    r"(?![\uFE0F\p{Emoji_Modifier}])"
)
_NEEDLESS = regex.compile(r"(\p{Emoji_Presentation})\uFE0F")


def checked_emoji(value: Any) -> str:
    """Exactly one emoji, in its emoji form: a heart with and without U+FE0F is
    the same reaction."""
    if not isinstance(value, str) or _EMOJI.fullmatch(value) is None:
        raise RoomError("bad_request", "emoji must be exactly one emoji")
    if value[-1] == "\u20e3":
        return f"{value[0]}\ufe0f\u20e3"
    return _NEEDLESS.sub(r"\1", _TEXT_FORM.sub("\\1\ufe0f", value))


def _check_message(
    conn: sqlite3.Connection, room_id: str, message_id: int, by: Sender
) -> None:
    """A message that ``by`` can read. A withheld message gives the error of an
    unknown one."""
    reader = str(by.id) if by.kind == "agent" else None
    _room_of(conn, room_id, reader)
    row = conn.execute(
        "SELECT 1 FROM room_messages m WHERE m.room_id = ? AND m.id = ?"
        " AND NOT EXISTS (SELECT 1 FROM room_withheld w WHERE w.room_id = m.room_id"
        " AND w.message_id = m.id AND w.agent_id = ?)",
        (room_id, message_id, reader),
    ).fetchone()
    if row is None:
        raise RoomError("not_found", "the room has no message with this number")


def add(
    conn: sqlite3.Connection, room_id: str, message_id: int, by: Sender, emoji: str
) -> bool:
    """Add a reaction. False when it is there already."""
    with transaction(conn):
        _check_message(conn, room_id, message_id, by)
        if by.kind == "agent":
            agent = _acting(conn, str(by.id))
            by = Sender("agent", agent.id, agent.name)
        own, there, kinds, known = conn.execute(
            "SELECT COALESCE(SUM(mine), 0), COALESCE(SUM(mine AND same), 0),"
            " COUNT(DISTINCT emoji), COALESCE(MAX(same), 0) FROM (SELECT emoji,"
            " sender_kind = ? AND sender_id = ? AS mine, emoji = ? AS same"
            " FROM room_reactions WHERE room_id = ? AND message_id = ?)",
            (by.kind, by.id or "", emoji, room_id, message_id),
        ).fetchone()
        if there:
            return False
        if own >= MAX_OWN:
            msg = f"you have {MAX_OWN} emojis on this message, the limit"
            raise RoomError("conflict", msg)
        if not known and kinds >= MAX_EMOJIS:
            msg = f"the message has {MAX_EMOJIS} different emojis, the limit"
            raise RoomError("conflict", msg)
        conn.execute(
            "INSERT INTO room_reactions (room_id, message_id, emoji, sender_kind,"
            " sender_id, sender_name, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                room_id,
                message_id,
                emoji,
                by.kind,
                by.id or "",
                by.name,
                datetime.now(UTC).isoformat(),
            ),
        )
    return True


def remove(
    conn: sqlite3.Connection, room_id: str, message_id: int, by: Sender, emoji: str
) -> bool:
    """Remove a reaction. False when it is not there."""
    with transaction(conn):
        _check_message(conn, room_id, message_id, by)
        gone = conn.execute(
            "DELETE FROM room_reactions WHERE room_id = ? AND message_id = ?"
            " AND emoji = ? AND sender_kind = ? AND sender_id = ?",
            (room_id, message_id, emoji, by.kind, by.id or ""),
        ).rowcount
    return bool(gone)
