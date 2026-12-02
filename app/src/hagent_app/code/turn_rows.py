"""The invocation rows of the conversation turns of code agents (TASK-71,
migration 1480).

Each conversation turn has one row in ``invocations``, so that the
Invocations screen, the trace and the cost views show it:

- **ID.** ``code-<agent ID>-<turn ID>`` (``invocation_id``): the meter ID of
  the turn. The provider calls and the audit rows of the turn use it.
- **Source.** ``wake:`` and the wake reasons of the turn, joined with ``+``
  (``turn_source``), for example ``wake:chat+schedule``. No caller can
  send this source: ``InvocationRequest`` refuses it.
- **Path.** ``conversation``. A chat invocation that a turn answered has
  the same path.
- **Queue.** ``<agent ID>/wake``, with the source key ``wake``. The router
  never runs these rows: its recovery skips them (``NOT_TURN_ROW``).
- **Cost.** The sum of the provider calls of the turn when it ended. The
  budget reads the provider calls, not this column.

The wake service writes the row in the same transaction as the row of
``code_turns`` (``code/wake_store.py``). The conversation runner adds the
tool calls of the turn (``code_turn_tool_calls``, ``add_tool_calls``).

``code_turn_tool_calls`` is the trace index of the tool calls, not a copy
of the history. Each row holds the order, the tool, the outcome, the
times and a preview of the arguments and of the result
(``PREVIEW_CHARS``). The full call is in the tree of the agent: the run of
the turn in ``.hagent/history/`` (the run ID is the invocation ID), at the
commit in ``code_turns.history_commit``. The ``tool_call_id`` of a row
finds the call in that run.

A chat invocation links to the turns that held its message through
``code_turn_chats`` (``chat_turns``). The wake service writes the links
with the turn row. The row of the chat invocation keeps its own cost (0),
so that the sums of the invocation summary count each provider call once.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic_ai.messages import (
    BaseToolCallPart,
    BaseToolReturnPart,
    ModelMessage,
    RetryPromptPart,
)

from hagent_app import json_text

# The source prefix, the source key and the path of a turn row.
TURN_SOURCE_PREFIX = "wake:"
TURN_SOURCE_KEY = "wake"
CONVERSATION_PATH = "conversation"
# An SQL condition on ``invocations`` (no table alias) that is true for
# every row that is not a turn row. The readers in other packages (router
# recovery, link, chat, export) hold the same text as a literal: an import
# of this package from there makes an import cycle.
NOT_TURN_ROW = "source NOT LIKE 'wake:%'"
# The most characters of the preview of one tool result, and of the
# arguments of one tool call, in ``code_turn_tool_calls``. The chat view
# uses the same size (``chat.queries.TOOL_RESULT_CHARS``). ``result_chars``
# holds the full length of the result. The tree holds the full call.
PREVIEW_CHARS = 2_000
# The most tool calls of one turn that ``code_turn_tool_calls`` keeps.
MAX_TOOL_CALLS = 2_000

# The status of a row of ``code_turns`` -> the status of the invocation.
_STATUS = {"ok": "ok", "failed": "error", "interrupted": "cancelled"}
# The error code of a turn that the daily budget stopped.
BUDGET_CODE = "budget"
TURN_FAILED = "turn_failed"
INTERRUPTED = "interrupted"


# The regular expression of the ID of a turn row (TASK-101). The turn ID has
# at most 18 digits, as in the transcript routes.
ID_PATTERN = r"code-[a-f0-9]{32}-[0-9]{1,18}"


def invocation_id(agent_id: str, turn_id: int) -> str:
    """The invocation ID and meter ID of the turn ``turn_id``."""
    return f"code-{agent_id}-{turn_id}"


def turn_source(reasons: Iterable[str]) -> str:
    """The source of a turn row for its wake reasons."""
    return TURN_SOURCE_PREFIX + "+".join(reasons)


def is_turn_source(source: object) -> bool:
    """True if ``source`` is the source of a turn row."""
    return isinstance(source, str) and source.startswith(TURN_SOURCE_PREFIX)


def _chat_ids(chat: Sequence[Mapping[str, Any]]) -> list[str]:
    ids = (m.get("invocation_id") for m in chat)
    return [i for i in ids if isinstance(i, str)]


def insert(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    turn_id: int,
    started_at: str,
    reasons: Sequence[str],
    chat: Sequence[Mapping[str, Any]],
) -> None:
    """Write the running row of a new turn, with the current definition
    version of the agent. Skip it for an agent that the database does not
    hold (the foreign key)."""
    source = turn_source(reasons)
    chat_ids = _chat_ids(chat)
    request = {
        "agent_id": agent_id,
        "source": source,
        "turn_id": turn_id,
        "reasons": list(reasons),
        "chat": chat_ids,
    }
    conn.execute(
        "INSERT OR IGNORE INTO invocations (id, agent_id, queue_key, source,"
        " source_key, dry_run, request, created_at, started_at, status, path,"
        " agent_version)"
        " SELECT ?, ?, ?, ?, ?, 0, ?, ?, ?, 'running', ?, current_version"
        " FROM agents WHERE id = ?",
        (
            invocation_id(agent_id, turn_id),
            agent_id,
            f"{agent_id}/{TURN_SOURCE_KEY}",
            source,
            TURN_SOURCE_KEY,
            json_text.dumps(request, ensure_ascii=False),
            started_at,
            started_at,
            CONVERSATION_PATH,
            agent_id,
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO code_turn_chats (chat_invocation_id, turn_id)"
        " VALUES (?, ?)",
        [(i, turn_id) for i in chat_ids],
    )


def extend(
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    turn_id: int,
    reasons: Sequence[str],
    chat: Sequence[Mapping[str, Any]],
) -> None:
    """Update the running row of a turn after more reasons joined it
    (TASK-80.3): its source, its request and the chat links."""
    chat_ids = _chat_ids(chat)
    request = {
        "agent_id": agent_id,
        "source": turn_source(reasons),
        "turn_id": turn_id,
        "reasons": list(reasons),
        "chat": chat_ids,
    }
    conn.execute(
        "UPDATE invocations SET source = ?, request = ? WHERE id = ?",
        (
            turn_source(reasons),
            json_text.dumps(request, ensure_ascii=False),
            invocation_id(agent_id, turn_id),
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO code_turn_chats (chat_invocation_id, turn_id)"
        " VALUES (?, ?)",
        [(i, turn_id) for i in chat_ids],
    )


def end(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    agent_id: str,
    turn_id: int,
    *,
    ended_at: str,
    status: str,
    error: str | None,
    reply: str | None,
    budget: bool = False,
    request_id: str | None = None,
) -> None:
    """Write the end of the row of a turn. ``status`` is the status of
    ``code_turns``. ``budget``: the daily budget stopped the turn.
    ``request_id``: the provider request ID of the error (TASK-91)."""
    ident = invocation_id(agent_id, turn_id)
    code: str | None = None
    if status == "failed":
        code = BUDGET_CODE if budget else TURN_FAILED
    elif status == "interrupted":
        code = INTERRUPTED
    conn.execute(
        "UPDATE invocations SET status = ?, finished_at = ?, error_code = ?,"
        " error = ?, request_id = ?, result = ?, cost_pusd ="
        " (SELECT COALESCE(SUM(cost_pusd), 0)"
        " FROM provider_calls WHERE invocation_id = ?) WHERE id = ?",
        (
            _STATUS.get(status, "error"),
            ended_at,
            code,
            error,
            request_id,
            None if reply is None else json.dumps(reply, ensure_ascii=False),
            ident,
            ident,
        ),
    )


# ------------------------------------------------------------ tool calls


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """One tool call of a turn, from the Pydantic AI messages."""

    tool: str
    tool_call_id: str | None
    arguments: Any
    ok: bool
    result: str
    error_code: str | None = None
    created_at: str = ""


def _iso(at: Any) -> str:
    return at.isoformat() if hasattr(at, "isoformat") else ""


def _arguments(part: BaseToolCallPart) -> Any:
    try:
        return part.args_as_dict()
    except Exception:
        return part.args


def _executor_outcome(text: str) -> tuple[bool, str | None]:
    """The outcome of a tool result text. A tool of the executor returns
    ``{"ok": false, "error": {"code": ...}}`` when it fails."""
    if not text.startswith('{"ok": false'):
        return True, None
    try:
        data = json.loads(text)
    except ValueError:
        return True, None
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return False, code if isinstance(code, str) else "error"


def run_messages(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """The messages of the newest run in ``messages``: the ones with the
    run ID of the last message. ``capture_run_messages`` also holds the
    message history that the run continued from."""
    if not messages:
        return []
    run = messages[-1].run_id
    if run is None:
        return list(messages)
    return [m for m in messages if m.run_id == run]


def tool_call_records(messages: Sequence[ModelMessage]) -> list[ToolCallRecord]:
    """The tool calls of the newest run in ``messages``, in call order,
    each with its return. A call with no return (the run stopped first)
    has ``ok`` false and the error code ``no_result``."""
    order: list[str] = []
    calls: dict[str, tuple[str, str | None, Any, str]] = {}
    returns: dict[str, tuple[bool, str | None, str, str]] = {}
    for message in run_messages(messages):
        for part in message.parts:
            if isinstance(part, BaseToolCallPart):
                key = part.tool_call_id or f"#{len(order)}"
                if key not in calls:
                    order.append(key)
                calls[key] = (
                    part.tool_name,
                    part.tool_call_id,
                    _arguments(part),
                    _iso(getattr(message, "timestamp", None)),
                )
            elif isinstance(part, BaseToolReturnPart):
                text = part.model_response_str()
                outcome = getattr(part, "outcome", "success")
                ok, code = outcome == "success", None
                if not ok:
                    code = str(outcome)
                else:
                    ok, code = _executor_outcome(text)
                returns[part.tool_call_id] = (ok, code, text, _iso(part.timestamp))
            elif isinstance(part, RetryPromptPart) and part.tool_name:
                returns[part.tool_call_id] = (
                    False,
                    "retry",
                    part.model_response(),
                    _iso(part.timestamp),
                )
    records = []
    for key in order:
        tool, call_id, arguments, at = calls[key]
        ok, code, result, done = returns.get(key, (False, "no_result", "", ""))
        records.append(
            ToolCallRecord(
                tool=tool,
                tool_call_id=call_id,
                arguments=arguments,
                ok=ok,
                result=result,
                error_code=code,
                created_at=done or at,
            )
        )
    return records


def _cut(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def add_tool_calls(
    conn: sqlite3.Connection,
    ident: str,
    calls: Sequence[ToolCallRecord],
    now: str,
) -> None:
    """Store the tool calls of the turn row ``ident``, in order. Earlier
    rows of the same turn go first: a turn stores its calls once."""
    conn.execute("DELETE FROM code_turn_tool_calls WHERE invocation_id = ?", (ident,))
    for seq, call in enumerate(calls[:MAX_TOOL_CALLS], start=1):
        result, cut = _cut(call.result, PREVIEW_CHARS)
        arguments, args_cut = _cut(
            json_text.dumps(call.arguments, ensure_ascii=False, default=str),
            PREVIEW_CHARS,
        )
        if args_cut:
            arguments = json_text.dumps(arguments, ensure_ascii=False)
        conn.execute(
            "INSERT INTO code_turn_tool_calls (invocation_id, seq, created_at,"
            " tool_call_id, tool, arguments, ok, error_code, result,"
            " result_chars, cut) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ident,
                seq,
                call.created_at or now,
                call.tool_call_id,
                call.tool,
                arguments,
                int(call.ok),
                call.error_code,
                result,
                len(call.result),
                int(cut or args_cut),
            ),
        )


def set_history_commit(
    conn: sqlite3.Connection, turn_id: int, commit: str | None
) -> None:
    """Store the commit of the brain folder that holds the run of the turn
    ``turn_id`` (the full tool calls of its trace)."""
    conn.execute(
        "UPDATE code_turns SET history_commit = ? WHERE id = ?", (commit, turn_id)
    )


def set_context(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    agent_id: str,
    turn_id: int,
    *,
    used: int,
    limit: int,
    resolved: bool,
) -> None:
    """Store the newest context reading of the turn ``turn_id``
    (``code/context.py``): the tokens of the request, the effective limit,
    and whether the window of the chat model resolved."""
    conn.execute(
        "UPDATE code_turns SET context_tokens = ?, context_limit = ?,"
        " context_resolved = ? WHERE id = ? AND agent_id = ?",
        (used, limit, int(resolved), turn_id, agent_id),
    )


def tool_calls(conn: sqlite3.Connection, ident: str) -> list[sqlite3.Row]:
    """The stored tool calls of the turn row ``ident``, in order."""
    return list(
        conn.execute(
            "SELECT * FROM code_turn_tool_calls WHERE invocation_id = ? ORDER BY seq",
            (ident,),
        )
    )


# ------------------------------------------------------------ chat links


@dataclass(frozen=True, slots=True)
class ChatTurn:
    """One turn that held a chat message."""

    invocation_id: str
    turn_id: int
    status: str


def chat_turns(
    conn: sqlite3.Connection, chat_ids: Sequence[str]
) -> dict[str, list[ChatTurn]]:
    """The turns that held each chat invocation of ``chat_ids``, oldest
    first. A failed turn counts too: its provider calls cost money."""
    found: dict[str, list[ChatTurn]] = {i: [] for i in chat_ids}
    if not chat_ids:
        return found
    rows = conn.execute(
        "SELECT l.chat_invocation_id, t.id, t.agent_id, t.status"
        " FROM code_turn_chats l JOIN code_turns t ON t.id = l.turn_id"
        " WHERE l.chat_invocation_id IN (SELECT value FROM json_each(?))"
        " ORDER BY t.id",
        (json.dumps(list(chat_ids)),),
    ).fetchall()
    for row in rows:
        found[str(row[0])].append(
            ChatTurn(invocation_id(str(row[2]), int(row[1])), int(row[1]), row[3])
        )
    return found
