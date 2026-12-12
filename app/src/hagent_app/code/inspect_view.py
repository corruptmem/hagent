"""The inspect view of the code harness (TASK-71, TASK-99, TASK-243).

The inspect routes and the manage tools show the conversation turns of code
agents through this view (``CodeTraceView``, ``harness/views.py``). The app
binds it. The view adds:

- ``answered_by`` to each chat invocation that a turn answered, and
  ``turn`` to each turn row (``code/turn_rows.py``);
- the trace turn of a turn row: the wake of the turn as its input, its
  reply as its result, and the trace index of its tool calls;
- the trace of a cache compaction run, which has no invocation row
  (``code/precompaction.py``);
- the pruned state of a turn that the retention deleted
  (``code/retention.py``).
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from hagent_app.code import retention, turn_rows
from hagent_app.code.precompaction import EVENT as CACHE_EVENT
from hagent_app.code.precompaction import RUN_SUFFIX
from hagent_app.harness.views import TraceView
from hagent_app.inspection import queries
from hagent_app.repos.brain import HISTORY_DIR
from hagent_app.scheduler.redact import redact


def _is_chat_answer(item: dict[str, Any]) -> bool:
    return item.get("path") == turn_rows.CONVERSATION_PATH and not (
        turn_rows.is_turn_source(item.get("source"))
    )


def _answers(conn: sqlite3.Connection, chat_ids: list[str]) -> dict[str, Any]:
    """For each chat invocation of a code agent: the turns that held its
    message, and the sums of their provider calls (TASK-71). A turn that
    held two messages counts in full for each of them."""
    links = turn_rows.chat_turns(conn, chat_ids)
    turn_ids = sorted({t.invocation_id for ts in links.values() for t in ts})
    sums: dict[str, sqlite3.Row] = {}
    if turn_ids:
        marks = ", ".join("?" * len(turn_ids))
        sql = (
            "SELECT invocation_id, COUNT(*) AS calls, SUM(cost_pusd) AS cost,"  # noqa: S608 - fixed clauses
            f" {queries.TOKEN_SUMS} FROM provider_calls"
            f" WHERE invocation_id IN ({marks}) GROUP BY invocation_id"
        )
        sums = {r["invocation_id"]: r for r in conn.execute(sql, turn_ids)}
    found: dict[str, Any] = {}
    for chat_id, turns in links.items():
        cost = 0
        calls = 0
        tokens = dict.fromkeys(queries.ALL_TOKENS, 0)
        for turn in turns:
            row = sums.get(turn.invocation_id)
            if row is None:
                continue
            cost += int(row["cost"] or 0)
            calls += int(row["calls"] or 0)
            for k in queries.ALL_TOKENS:
                tokens[k] += int(row[k] or 0)
        found[chat_id] = {
            "turns": [
                {
                    "invocation_id": t.invocation_id,
                    "turn_id": t.turn_id,
                    "status": t.status,
                }
                for t in turns
            ],
            "cost_usd": queries.usd(cost),
            "model_calls": calls,
            **tokens,
        }
    return found


def _turn_number(ident: str) -> int | None:
    """The turn ID in the ID ``code-<agent ID>-<turn ID>`` of a turn row."""
    _, _, tail = ident.rpartition("-")
    return int(tail) if tail.isdigit() else None


def _turn_infos(conn: sqlite3.Connection, ids: list[str]) -> dict[str, Any]:
    """For each turn row: the turn ID, the wake reasons, the chat
    invocations that the turn held and the place of its run in the tree.
    It reads ``code_turns`` by its primary key, then checks the agent."""
    wanted = set(ids)
    numbers = sorted({n for n in map(_turn_number, ids) if n is not None})
    if not numbers:
        return {}
    rows = conn.execute(
        "SELECT t.id, t.agent_id, t.reasons, t.status, t.reloaded,"
        " t.history_commit,"
        " (SELECT json_group_array(json_extract(c.value, '$.invocation_id'))"
        " FROM json_each(t.wake, '$.chat') c) AS chat"
        " FROM code_turns t WHERE t.id IN (SELECT value FROM json_each(?))",
        (json.dumps(numbers),),
    ).fetchall()
    found: dict[str, Any] = {}
    for r in rows:
        ident = turn_rows.invocation_id(r["agent_id"], r["id"])
        if ident not in wanted:
            continue
        found[ident] = {
            "turn_id": r["id"],
            "reasons": json.loads(r["reasons"]),
            "status": r["status"],
            "reloaded": bool(r["reloaded"]),
            "chat_invocation_ids": [i for i in json.loads(r["chat"]) if i],
            "history": {
                "run_id": ident,
                "path": f"{HISTORY_DIR}/{ident}",
                "commit": r["history_commit"],
            },
        }
    return found


def _add_conversation(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    """Add ``answered_by`` to each chat invocation of a code agent and
    ``turn`` to each turn row (TASK-71)."""
    answers = _answers(conn, [i["id"] for i in items if _is_chat_answer(i)])
    infos = _turn_infos(
        conn, [i["id"] for i in items if turn_rows.is_turn_source(i.get("source"))]
    )
    for item in items:
        if item["id"] in answers:
            item["answered_by"] = answers[item["id"]]
        if item["id"] in infos:
            item["turn"] = infos[item["id"]]


def _code_turn_calls(
    conn: sqlite3.Connection, ident: str, audit_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The tool calls of a conversation turn in the form of ``_turn``. A
    failed call takes the first unused denied audit row of the same tool
    and error code."""
    denied = [a for a in audit_rows if a["decision"] == "denied"]
    calls = []
    for c in turn_rows.tool_calls(conn, ident):
        entry = None
        if not c["ok"]:
            for a in denied:
                tool = str(a["tool"]).replace(".", "__")
                if tool == c["tool"] and a["reason_code"] == c["error_code"]:
                    entry = a
                    denied.remove(a)
                    break
        calls.append(
            {
                "seq": c["seq"],
                "created_at": c["created_at"],
                "tool": c["tool"],
                "tool_call_id": c["tool_call_id"],
                "arguments": redact(queries.load_json(c["arguments"])),
                "ok": bool(c["ok"]),
                "error_code": c["error_code"],
                "result": redact(c["result"]),
                "result_chars": c["result_chars"],
                "cut": bool(c["cut"]),
                "scope_decision": "denied" if entry else "allowed",
                "audit": entry,
            }
        )
    return calls


# The status of a row of ``code_turns`` -> the status of a trace turn.
_TURN_STATUS = {"interrupted": "cancelled"}


def _code_turn(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    info: dict[str, Any] | None,
    calls: list[dict[str, Any]],
    audit_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """The trace turn of a turn row (TASK-71): the wake of the turn as its
    input, its reply as its result, and the trace index of its tool calls.
    The tree of the agent holds the messages and the full tool calls
    (``history``: the run in ``.hagent/history/`` and the commit)."""
    wake = None
    if info is not None:
        found = conn.execute(
            "SELECT wake FROM code_turns WHERE id = ?", (info["turn_id"],)
        ).fetchone()
        wake = None if found is None else queries.load_json(found[0])
    tool_calls = _code_turn_calls(conn, row["id"], audit_rows)
    status = info["status"] if info else row["status"]
    return {
        "id": row["id"],
        "agent_version": row["agent_version"],
        "source": row["source"],
        "source_key": row["source_key"],
        "dry_run": bool(row["dry_run"]),
        "started_at": row["started_at"] or row["created_at"],
        "finished_at": row["finished_at"],
        "status": _TURN_STATUS.get(status, status),
        "stop_reason": None,
        "error": row["error"],
        "request_id": row["request_id"],
        "input": redact(wake),
        "prompt": "",
        "result": redact(queries.load_json(row["result"])),
        "messages": None,
        "usage": {
            "requests": len(calls),
            "tool_calls": len(tool_calls),
            **{k: sum(int(c[k]) for c in calls) for k in queries.TOKENS},
        },
        "tool_calls": tool_calls,
        "compactions": [],
        "history": info["history"] if info else None,
        # TASK-66.16: the retention rule deleted the tool call index. The
        # tree still holds the calls (``history``).
        "calls_pruned": info is not None
        and retention.calls_pruned(conn, row["agent_id"], info["turn_id"]),
    }


# The run of a compaction before the prompt cache expired (TASK-99):
# ``code-<agent ID>-<turn ID>-cache``. The groups are the agent ID and the
# turn ID of the turn that it compacted.
_CACHE_RUN = re.compile(r"code-([a-f0-9]{32})-([0-9]{1,18})" + re.escape(RUN_SUFFIX))
# The source of the trace of a cache compaction run.
CACHE_SOURCE = "cache_compaction"


def _cache_run_trace(
    conn: sqlite3.Connection, invocation_id: str
) -> dict[str, Any] | None:
    """The trace of a cache compaction run, or ``None`` (TASK-101).

    The run has no invocation row: the meter records its provider calls
    under the run ID. The trace takes the times, the status and the cost
    from these calls, and the result from the ``cache_compaction`` event of
    the agent. ``compacted_turn`` names the turn that the run compacted."""
    match = _CACHE_RUN.fullmatch(invocation_id)
    if match is None:
        return None
    agent_id, turn = match.group(1), int(match.group(2))
    calls = [
        queries.provider_call(r)
        for r in conn.execute(
            "SELECT * FROM provider_calls WHERE invocation_id = ? AND agent_id = ?"
            " ORDER BY id",
            (invocation_id, agent_id),
        )
    ]
    if not calls:
        return None
    event = conn.execute(
        "SELECT detail FROM code_repo_events WHERE agent_id = ? AND kind = ?"
        " AND json_extract(detail, '$.turn_id') = ? ORDER BY id DESC LIMIT 1",
        (agent_id, CACHE_EVENT, turn),
    ).fetchone()
    detail = None if event is None else redact(queries.load_json(event["detail"]))
    failed = any(c["status"] == "error" for c in calls) or (
        isinstance(detail, dict) and detail.get("action") == "failed"
    )
    cost = queries.trace_cost(calls)
    started = min(c["started_at"] for c in calls)
    finished = max(c["finished_at"] for c in calls)
    invocation = {
        "id": invocation_id,
        "agent_id": agent_id,
        "source": CACHE_SOURCE,
        "source_key": None,
        "conversation_id": None,
        "dry_run": False,
        "created_at": started,
        "started_at": started,
        "finished_at": finished,
        "status": "error" if failed else "ok",
        "path": turn_rows.CONVERSATION_PATH,
        "fallback_reason": None,
        "error_code": None,
        "request_id": None,
        "agent_version": None,
        "rule_id": None,
        "rule_version": None,
        "rule_detail": None,
        "turn_id": None,
        "pipeline_version": None,
        "coalesced_into": None,
        "cost_usd": cost["total_usd"],
        "request": None,
        "result": detail,
        "error": detail.get("error") if isinstance(detail, dict) else None,
        "compacted_turn": {
            "invocation_id": turn_rows.invocation_id(agent_id, turn),
            "turn_id": turn,
        },
    }
    return {
        "invocation": invocation,
        "coalesced": {"count": 0, "invocation_ids": []},
        "turns": [],
        "audit": [],
        "provider_calls": calls,
        "trials": [],
        "cost": cost,
    }


class CodeTraceView(TraceView):
    """The inspect view of the code harness. See the module text."""

    # A turn row (``code-<agent ID>-<turn ID>``) or a cache compaction run
    # (``code-<agent ID>-<turn ID>-cache``).
    id_pattern = turn_rows.ID_PATTERN + f"(?:{RUN_SUFFIX})?"

    def annotate(self, conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
        _add_conversation(conn, items)

    def turns(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        invocation: dict[str, Any],
        calls: list[dict[str, Any]],
        audit: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not turn_rows.is_turn_source(row["source"]):
            return []
        return [_code_turn(conn, row, invocation.get("turn"), calls, audit)]

    def trace(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> dict[str, Any] | None:
        return _cache_run_trace(conn, invocation_id)

    def pruned(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> dict[str, Any] | None:
        return retention.pruned_turn(conn, invocation_id)
