"""Account for message text in the write transaction and during upgrades."""

from __future__ import annotations

import sqlite3

from hagent_app.storage import transaction

# More than 1,000 maximum-size messages. Charge at least 1 KiB for the
# metadata and indexes, so even a full-size write displaces at most 250 rows.
CHAT_BYTES = 256 * 1024 * 1024
BATCH = 256

# A request card has an open pin. Also check the state independently so
# retention protects the conversation while the operator makes a decision.
_UNPROTECTED = """
NOT EXISTS (SELECT 1 FROM machine_messages m
    LEFT JOIN machine_requests r ON r.id=m.request_id
    WHERE m.id=code_chat_posts.id AND (m.state='draft'
    OR m.question_state='open' OR r.state='open'))
"""


# Age and count follow the lifetime of the pin, including closed history.
# Only an open pin reserves space against the hard byte limit.
_PIN = """ AND NOT EXISTS (SELECT 1 FROM code_pins p WHERE p.agent_id=:agent
    AND p.message_id='post-' || code_chat_posts.id"""
CHAT_REMOVABLE = _UNPROTECTED + _PIN + ")"
_BYTE_REMOVABLE = _UNPROTECTED + _PIN + " AND p.unpinned_at IS NULL)"


def backfill(conn: sqlite3.Connection, kind: str = "chat") -> int:
    """Resume the upgrade at the next page. Writes already have their size."""
    with transaction(conn):
        row = conn.execute(
            "SELECT cursor FROM message_backfill WHERE kind=?", (kind,)
        ).fetchone()
        if row is None:
            return 0
        if kind == "chat":
            rows = conn.execute(
                "SELECT rowid,agent_id,id,0,created_at,MAX(1024,octet_length(text))"
                " FROM code_chat_posts WHERE rowid<=? ORDER BY rowid DESC LIMIT ?",
                (row[0], BATCH),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT m.rowid,r.creator_id,m.room_id,m.id,m.at,"
                "MAX(1024,octet_length(m.text))"
                " FROM room_messages m LEFT JOIN rooms r ON r.id=m.room_id"
                " AND r.creator_kind='agent'"
                " WHERE m.rowid<=? ORDER BY m.rowid DESC LIMIT ?",
                (row[0], BATCH),
            ).fetchall()
        conn.executemany(
            "INSERT OR IGNORE INTO message_sizes(kind,agent_id,item,number,at,bytes)"
            " VALUES(?,?,?,?,?,?)",
            [(kind, *r[1:]) for r in rows if r[1] is not None],
        )
        if len(rows) < BATCH:
            conn.execute("DELETE FROM message_backfill WHERE kind=?", (kind,))
        else:
            conn.execute(
                "UPDATE message_backfill SET cursor=? WHERE kind=?",
                (rows[-1][0] - 1, kind),
            )
        return len(rows)


def excess(conn: sqlite3.Connection, kind: str, agent: str, limit: int) -> int:
    row = conn.execute(
        "SELECT bytes FROM message_usage WHERE kind=? AND agent_id=?", (kind, agent)
    ).fetchone()
    return 0 if row is None else int(row[0]) - limit


def trim_chat(conn: sqlite3.Connection, agent: str, keep: str = "") -> int:
    """Remove at most one batch. The caller owns the transaction."""
    over = excess(conn, "chat", agent, CHAT_BYTES)
    if over <= 0:
        return 0
    rows = conn.execute(
        "SELECT item,bytes FROM message_sizes s JOIN code_chat_posts ON id=s.item"  # noqa: S608 - constant predicate
        " WHERE s.kind='chat' AND s.agent_id=:agent AND item!=:keep AND "
        + _BYTE_REMOVABLE
        + " ORDER BY s.at,s.rowid LIMIT :batch",
        {"agent": agent, "keep": keep, "batch": BATCH},
    )
    doomed = []
    for ident, size in rows:
        doomed.append((ident,))
        over -= size
        if over <= 0:
            break
    conn.executemany("DELETE FROM code_chat_posts WHERE id=?", doomed)
    return len(doomed)


def prune_chat(conn: sqlite3.Connection, agent: str) -> int:
    with transaction(conn):
        return trim_chat(conn, agent)
