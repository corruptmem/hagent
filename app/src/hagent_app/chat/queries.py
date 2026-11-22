"""The SQL reads of the chat screen (task-23).

A chat conversation has no table of its own. It is the set of invocations
with the source ``chat`` and one conversation ID. Each statement filters by
the agent ID, so a conversation of one agent never shows in another agent.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from hagent_app.providers.prices import from_pusd

CHAT_SOURCE = "chat"
# The chat shows at most this many characters of a tool result. The trace
# shows the full result.
TOOL_RESULT_CHARS = 2000
# The title of a conversation is the start of its first message.
TITLE_CHARS = 80
MAX_MESSAGES = 200

APPROVAL_COLUMNS = (
    "id, invocation_id, status, tool, summary, created_at, expires_at,"
    " finished_at, answered_by, reason, diff"
)


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def list_conversations(
    conn: sqlite3.Connection, agent_id: str, limit: int
) -> list[dict[str, Any]]:
    """The recent chat conversations of the agent, newest first."""
    rows = conn.execute(
        "SELECT conversation_id, MIN(created_at) AS started_at,"
        " MAX(created_at) AS last_at, COUNT(*) AS messages,"
        " SUM(cost_pusd) AS cost_pusd"
        " FROM invocations WHERE agent_id = ? AND source = ?"
        " AND conversation_id IS NOT NULL AND dry_run = 0"
        " GROUP BY conversation_id ORDER BY last_at DESC LIMIT ?",
        (agent_id, CHAT_SOURCE, limit),
    ).fetchall()
    found = []
    for row in rows:
        first = conn.execute(
            "SELECT request FROM invocations WHERE agent_id = ? AND source = ?"
            " AND conversation_id = ? ORDER BY created_at, rowid LIMIT 1",
            (agent_id, CHAT_SOURCE, row["conversation_id"]),
        ).fetchone()
        text = (_load(first["request"]) or {}).get("text") or ""
        title, cut = _clip(" ".join(str(text).split()), TITLE_CHARS)
        found.append(
            {
                "id": row["conversation_id"],
                "title": title + ("…" if cut else ""),
                "started_at": row["started_at"],
                "last_at": row["last_at"],
                "messages": row["messages"],
                "cost_usd": float(from_pusd(row["cost_pusd"] or 0)),
            }
        )
    return found


def message_status(row: sqlite3.Row, waiting: bool) -> str:
    """The status word of one chat message for the screen.

    ``queued``, ``running``, ``waiting_approval``, ``ok``, ``budget``
    (the budget blocked the turn), ``cancelled`` or ``failed``.
    """
    status = row["status"]
    if status == "queued":
        return "queued"
    if status == "running":
        return "waiting_approval" if waiting else "running"
    if status == "ok":
        return "ok"
    if status == "cancelled":
        return "cancelled"
    if row["fallback_reason"] == "budget":
        return "budget"
    return "failed"


def conversation_messages(
    conn: sqlite3.Connection, agent_id: str, conversation_id: str
) -> list[dict[str, Any]]:
    """The messages of one conversation, oldest first.

    Each message is one invocation: the text of the person, the reply of
    the agent, its status, the tool calls of its turns, its cost and its
    approval requests.
    """
    # The newest MAX_MESSAGES messages, so that a new message and its
    # approval card always show, then in time order.
    rows = conn.execute(
        "SELECT * FROM (SELECT *, rowid AS row_order FROM invocations"
        " WHERE agent_id = ? AND source = ? AND conversation_id = ?"
        " AND dry_run = 0 ORDER BY created_at DESC, rowid DESC LIMIT ?)"
        " ORDER BY created_at, row_order",
        (agent_id, CHAT_SOURCE, conversation_id, MAX_MESSAGES),
    ).fetchall()
    ids = [r["id"] for r in rows]
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    turns: dict[str, sqlite3.Row] = {}
    for turn in conn.execute(
        "SELECT id, invocation_id, status, stop_reason FROM turns"  # noqa: S608
        f" WHERE agent_id = ? AND invocation_id IN ({marks})"
        " ORDER BY started_at",
        (agent_id, *ids),
    ):
        turns.setdefault(turn["invocation_id"], turn)
    calls: dict[str, list[dict[str, Any]]] = {}
    for call in conn.execute(
        "SELECT t.invocation_id, c.seq, c.tool, c.arguments, c.ok,"  # noqa: S608
        " c.error_code, c.result FROM turn_tool_calls c"
        " JOIN turns t ON t.id = c.turn_id"
        f" WHERE t.agent_id = ? AND t.invocation_id IN ({marks})"
        " ORDER BY t.started_at, c.seq",
        (agent_id, *ids),
    ):
        result, cut = _clip(call["result"], TOOL_RESULT_CHARS)
        calls.setdefault(call["invocation_id"], []).append(
            {
                "seq": call["seq"],
                "tool": call["tool"],
                "arguments": _load(call["arguments"]),
                "ok": bool(call["ok"]),
                "error_code": call["error_code"],
                "result": result,
                "result_cut": cut,
            }
        )
    approvals: dict[str, list[dict[str, Any]]] = {}
    for approval in conn.execute(
        f"SELECT {APPROVAL_COLUMNS} FROM approval_requests"  # noqa: S608
        f" WHERE agent_id = ? AND invocation_id IN ({marks})"
        " ORDER BY created_at",
        (agent_id, *ids),
    ):
        approvals.setdefault(approval["invocation_id"], []).append(
            {
                "id": approval["id"],
                "status": approval["status"],
                "tool": approval["tool"],
                "summary": approval["summary"],
                "created_at": approval["created_at"],
                "expires_at": approval["expires_at"],
                "finished_at": approval["finished_at"],
                "answered_by": approval["answered_by"],
                "reason": approval["reason"],
                "diff": _load(approval["diff"]),
                "channel": "chat",
            }
        )
    messages = []
    for row in rows:
        request = _load(row["request"]) or {}
        own = approvals.get(row["id"], [])
        waiting = any(a["status"] == "pending" for a in own)
        turn = turns.get(row["id"])
        pusd = row["cost_pusd"]
        if row["status"] in {"queued", "running"}:
            # The row gets its cost when it ends. Until then, add the calls.
            pusd = conn.execute(
                "SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls"
                " WHERE invocation_id = ?",
                (row["id"],),
            ).fetchone()[0]
        error = None
        if row["error_code"] is not None or row["error"] is not None:
            error = {"code": row["error_code"], "message": row["error"]}
        messages.append(
            {
                "invocation_id": row["id"],
                "text": request.get("text"),
                "created_at": row["created_at"],
                "finished_at": row["finished_at"],
                "status": message_status(row, waiting),
                "invocation_status": row["status"],
                "path": row["path"],
                "fallback_reason": row["fallback_reason"],
                "error": error,
                "reply": _load(row["result"]),
                "turn_id": row["turn_id"] or (turn["id"] if turn else None),
                "stop_reason": turn["stop_reason"] if turn else None,
                "tool_calls": calls.get(row["id"], []),
                "approvals": own,
                "cost_usd": float(from_pusd(pusd or 0)),
            }
        )
    return messages


def create_conversation(
    conn: sqlite3.Connection, agent_id: str, conversation_id: str, created_at: str
) -> None:
    """Record a conversation ID that the app made for the agent."""
    conn.execute(
        "INSERT INTO chat_conversations (id, agent_id, created_at) VALUES (?, ?, ?)",
        (conversation_id, agent_id, created_at),
    )


def conversation_known(
    conn: sqlite3.Connection, agent_id: str, conversation_id: str
) -> bool:
    """True if the app made this conversation ID for this agent."""
    row = conn.execute(
        "SELECT 1 FROM chat_conversations WHERE id = ? AND agent_id = ?",
        (conversation_id, agent_id),
    ).fetchone()
    return row is not None


def foreign_conversation(
    conn: sqlite3.Connection, agent_id: str, conversation_id: str
) -> bool:
    """True if another source or agent already uses this conversation ID.

    The chat never adds a message to an Assist conversation or to the chat
    of another agent.
    """
    row = conn.execute(
        "SELECT 1 FROM invocations WHERE conversation_id = ?"
        " AND (source != ? OR agent_id != ?) LIMIT 1",
        (conversation_id, CHAT_SOURCE, agent_id),
    ).fetchone()
    return row is not None
