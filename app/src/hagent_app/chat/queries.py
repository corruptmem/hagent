"""The SQL reads of the chat screen (task-23, task-33).

Each agent has one chat. The chat screen shows a timeline: the
invocations of the agent from all sources, newest first, and a marker at
the start of each history epoch. Each statement filters by the agent ID,
so the data of one agent never shows in another agent.

Terms:

- **Timeline entry**: one item of the timeline. ``type`` is ``turn`` (one
  invocation, of any source) or ``epoch`` (the start of a history epoch).
- **Anchor**: the place of an epoch marker in the timeline (see
  ``epochs_between``).
- **Cursor**: the ``rowid`` of the oldest invocation of a page. The next
  page holds the invocations before it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from hagent_app.providers.prices import from_pusd
from hagent_app.turns.models import REVIEW_KEY, review_reason

CHAT_SOURCE = "chat"
# The one conversation ID of the chat of each agent. The router gives the
# chat its own queue (``<agent>/chat:chat``), and the epoch carry treats
# all chat messages as one conversation. Rows from before task-33 keep
# their old IDs, and still show as chat turns.
CHAT_CONVERSATION = "chat"
# The key of the pin reference of a reply of the operator in the caller data
# of a chat message and in the chat message of a wake (TASK-158).
REPLY_TO = "reply_to"
# The chat shows at most this many characters of a tool result. The trace
# shows the full result.
TOOL_RESULT_CHARS = 2000

APPROVAL_COLUMNS = (
    "id, invocation_id, status, tool, summary, created_at, expires_at,"
    " finished_at, answered_by, reason, diff"
)
# An invocation that the router refused at once (agent off, busy, queue
# full) never reached the history. The timeline leaves it out, except for
# a chat message and a peer message: the receiver sees each refused peer
# message with its code (task-55). A fork (task-58) always shows: a router
# never records a fork that it refused, and a fork that failed or declined
# keeps its turn.
_SHOWN = (
    "agent_id = ? AND dry_run = 0"
    " AND (source IN ('chat', 'peer', 'fork') OR path IS NOT NULL"
    " OR status != 'error')"
    # A coalesced invocation shows through the invocation that answered it.
    " AND status != 'coalesced'"
    # The rows of the conversation turns of code agents (TASK-71): the chat
    # shows the chat invocation that the turn answered.
    " AND source NOT LIKE 'wake:%'"
)


class CursorError(ValueError):
    """The cursor names no invocation of the agent."""


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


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


def timeline(
    conn: sqlite3.Connection, agent_id: str, before: int | None, limit: int
) -> dict[str, Any]:
    """One page of the timeline of the agent, newest first.

    ``before`` is a cursor from an earlier page, or ``None`` for the
    newest page. Raise ``CursorError`` if the cursor names no invocation
    of the agent.
    """
    params: list[Any] = [agent_id]
    where = _SHOWN
    newest: str | None = None
    if before is not None:
        row = conn.execute(
            "SELECT created_at FROM invocations WHERE rowid = ? AND agent_id = ?",
            (before, agent_id),
        ).fetchone()
        if row is None:
            msg = "the cursor names no invocation of this agent"
            raise CursorError(msg)
        newest = row["created_at"]
        where += " AND (created_at < ? OR (created_at = ? AND rowid < ?))"
        params += [newest, newest, before]
    rows = conn.execute(
        f"SELECT *, rowid AS row_order FROM invocations WHERE {where}"  # noqa: S608
        " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (*params, limit + 1),
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    entries = [{"type": "turn", **item} for item in describe(conn, agent_id, rows)]
    # The epochs that started in the time span of this page. The oldest
    # page also takes every older epoch.
    oldest = rows[-1]["created_at"] if more and rows else None
    entries += epochs_between(conn, agent_id, oldest, newest)
    # Newest first. An epoch marker sorts just before (older than) the
    # turn at its anchor.
    entries.sort(
        key=lambda e: (
            (e["anchor"], 0) if e["type"] == "epoch" else (e["created_at"], 1)
        ),
        reverse=True,
    )
    return {
        "entries": entries,
        "next_cursor": str(rows[-1]["row_order"]) if more else None,
    }


def epochs_between(
    conn: sqlite3.Connection, agent_id: str, oldest: str | None, newest: str | None
) -> list[dict[str, Any]]:
    """The epoch markers with ``oldest <= anchor < newest``.

    ``None`` leaves that end open. The anchor of an epoch is the time of
    the oldest invocation whose turn wrote into the epoch, or the start
    of the epoch if that is earlier. A fork marker does not count: a fork
    can start long before its marker. A turn can start an epoch (for
    example the first turn of the agent), so the start of the epoch comes
    after the invocation. The anchor keeps the marker before that turn.
    """
    where = ""
    params: list[Any] = [agent_id]
    if oldest is not None:
        where += " AND anchor >= ?"
        params.append(oldest)
    if newest is not None:
        where += " AND anchor < ?"
        params.append(newest)
    rows = conn.execute(
        "SELECT * FROM (SELECT e.epoch, e.created_at, e.reasons, e.summary,"  # noqa: S608
        " e.summary_model, e.summary_error, t.invocation_id,"
        " COALESCE(MIN(e.created_at, ("
        "SELECT MIN(i.created_at) FROM history_entries h"
        " JOIN turns tu ON tu.id = h.turn_id AND tu.agent_id = h.agent_id"
        " JOIN invocations i ON i.id = tu.invocation_id"
        " AND i.agent_id = h.agent_id"
        " WHERE h.agent_id = e.agent_id AND h.epoch = e.epoch"
        " AND h.kind = 'turn' AND COALESCE(h.source, '') != 'fork'"
        ")), e.created_at) AS anchor"
        " FROM history_epochs e"
        " LEFT JOIN turns t ON t.id = e.trace_turn_id AND t.agent_id = e.agent_id"
        f" WHERE e.agent_id = ?) WHERE 1 = 1{where} ORDER BY epoch",
        params,
    ).fetchall()
    return [
        {
            "type": "epoch",
            "epoch": row["epoch"],
            "created_at": row["created_at"],
            "anchor": row["anchor"],
            "reasons": _load(row["reasons"]),
            "summary": row["summary"],
            "model": row["summary_model"],
            "summary_error": row["summary_error"],
            "trace_invocation_id": row["invocation_id"],
        }
        for row in rows
    ]


def describe(
    conn: sqlite3.Connection, agent_id: str, rows: list[sqlite3.Row]
) -> list[dict[str, Any]]:
    """One timeline item for each invocation row, in the same order.

    Each item holds the source, the text of the request, the reply, the
    status, the tool calls of its turns and the cost. A message from a peer
    agent (source ``peer``) also names its sender in ``peer``; else
    ``peer`` is ``None``. A fork (source ``fork``, task-58) holds its task,
    its origin, the invocation that started it and, for a handler fork, the
    handler in ``fork``; else ``fork`` is ``None``. A chat item also
    holds its approval requests, because the chat answers them.
    """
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
    chat_ids = [r["id"] for r in rows if r["source"] == CHAT_SOURCE]
    approvals: dict[str, list[dict[str, Any]]] = {}
    if chat_ids:
        chat_marks = ", ".join("?" for _ in chat_ids)
        for approval in conn.execute(
            f"SELECT {APPROVAL_COLUMNS} FROM approval_requests"  # noqa: S608
            f" WHERE agent_id = ? AND invocation_id IN ({chat_marks})"
            " ORDER BY created_at",
            (agent_id, *chat_ids),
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
    items = []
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
        peer = None
        sender = (request.get("caller") or {}).get("peer")
        if row["source"] == "peer" and isinstance(sender, dict):
            # The sender of a message from a peer agent (task-55).
            peer = {
                "agent_id": sender.get("agent_id"),
                "agent_name": sender.get("agent_name"),
                "depth": sender.get("depth"),
            }
        review = _review(row["source"], request)
        fork = None
        block = (request.get("caller") or {}).get("fork")
        if row["source"] == "fork" and isinstance(block, dict):
            fork = {
                "task": block.get("task"),
                "origin": block.get("origin"),
                "started_by": block.get("started_by"),
                "handler": block.get("handler"),
            }
        error = None
        if row["error_code"] is not None or row["error"] is not None:
            error = {"code": row["error_code"], "message": row["error"]}
        items.append(
            {
                "invocation_id": row["id"],
                "source": row["source"],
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
                "peer": peer,
                "fork": fork,
                "review": review,
            }
        )
    return items


def _review(source: str, request: dict[str, Any]) -> str | None:
    """The review reason of a stored request, or ``None`` (task-59).

    A schedule carries a review only with the mark of the scheduler.
    """
    caller = request.get("caller") or {}
    if source == "schedule" and caller.get(REVIEW_KEY) != "schedule":
        return None
    return review_reason(source, request.get("data") or {})
