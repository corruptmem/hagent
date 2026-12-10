"""Read-only SQL for the inspect routes (design section 7.2, "Inspect").

Each function takes a connection. ``InspectApi`` calls them through
``Database.run``. No function writes. No function reads the ``rules`` or
``rule_versions`` tables: the UI reads rules through the rule routes.

Every payload passes ``redact``, so that an approval action ID or tag from a
tool result or a request never reaches the UI.
"""

from __future__ import annotations

import json
import re
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Any

from hagent_app.code import retention, turn_rows
from hagent_app.code.precompaction import EVENT as CACHE_EVENT
from hagent_app.code.precompaction import RUN_SUFFIX
from hagent_app.machine import inbox as inbox_rows
from hagent_app.providers.prices import MILLION, from_pusd, uncached_input
from hagent_app.repos.brain import HISTORY_DIR
from hagent_app.router.store import path_filter, path_sql, stored_path
from hagent_app.scheduler.redact import redact
from hagent_app.tools.audit import row_origin

# An invocation row without its large text columns.
_LIST_COLUMNS = (
    "id, agent_id, source, source_key, conversation_id, dry_run, created_at,"
    " started_at, finished_at, status, path, fallback_reason, error_code, request_id,"
    " agent_version, rule_id, rule_version, rule_detail, turn_id, cost_pusd,"
    " pipeline_version, coalesced_into, machine_path"
)
# The most merged invocation IDs in a trace (task-57).
COALESCED_SHOWN = 50
_TOKENS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
# The token types that the price table prices, and their rate columns.
_TYPES = ("input", "cache_read", "cache_write", "output")
_TYPE_TOKENS = {
    "input": "uncached_input_tokens",
    "cache_read": "cache_read_tokens",
    "cache_write": "cache_write_tokens",
    "output": "output_tokens",
}
# Uncached input of one row. Clamp each row, as the price table does.
_UNCACHED = "MAX(input_tokens - cache_read_tokens - cache_write_tokens, 0)"
# The token sums of a group of provider calls, with uncached input.
_TOKEN_SUMS = ", ".join(
    [f"SUM({k}) AS {k}" for k in _TOKENS]
    + [f"SUM({_UNCACHED}) AS uncached_input_tokens"]
    + ["SUM(reasoning_tokens) AS reasoning_tokens"]
)
_ALL_TOKENS = (*_TOKENS, "uncached_input_tokens", "reasoning_tokens")


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _usd(pusd: int | None) -> float:
    return float(from_pusd(int(pusd or 0)))


def _usd_or_none(pusd: int | None) -> float | None:
    return None if pusd is None else _usd(pusd)


def _ratio(part: int, whole: int) -> float | None:
    return None if whole <= 0 else part / whole


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------- invocations


@dataclass(frozen=True, slots=True)
class InvocationFilter:
    """The filters of the invocation list. ``None`` means no filter."""

    agent_id: str | None = None
    source: str | None = None
    path: str | None = None
    status: str | None = None
    query: str | None = None
    before: str | None = None
    since: str | None = None
    dry_run: bool = False
    limit: int = 100
    # Add the raw heads of the result and the error (``result_head``,
    # ``error_head``). The caller builds the preview from them.
    heads: bool = False


# The first characters of the result (a JSON text decoded to plain text)
# and of the error, without leading white space. The preview needs only the
# first line. A JSON null is no result. ``json_extract`` works on every
# SQLite with JSON support; ``->>`` needs 3.38.
HEAD_CHARS = 2000
_BLANK = "char(32, 9, 10, 13)"
_HEADS = (
    ", CASE WHEN i.result IS NULL OR i.result = 'null' THEN NULL"
    " WHEN json_valid(i.result) AND json_type(i.result) = 'text'"
    f" THEN substr(ltrim(json_extract(i.result, '$'), {_BLANK}), 1, {HEAD_CHARS})"
    f" ELSE substr(ltrim(i.result, {_BLANK}), 1, {HEAD_CHARS}) END AS result_head,"
    f" substr(ltrim(i.error, {_BLANK}), 1, {HEAD_CHARS}) AS error_head"
)


def _invocation_brief(row: sqlite3.Row) -> dict[str, Any]:
    data = {
        k: row[k]
        for k in row.keys()  # noqa: SIM118
        if k not in {"cost_pusd", "machine_path"}
    }
    if "machine_path" in row.keys():  # noqa: SIM118
        data["path"] = stored_path(row)
    data["dry_run"] = bool(row["dry_run"])
    data["cost_usd"] = _usd(row["cost_pusd"])
    # The decline reason can hold the end of a rule script's stderr.
    if data.get("rule_detail") is not None:
        data["rule_detail"] = redact(data["rule_detail"])
    # The handler chain (task-51.1): each handler, its outcome and reason.
    if "handler_chain" in data:
        chain = data["handler_chain"]
        data["handler_chain"] = [] if chain is None else redact(_load(chain))
    return data


def list_invocations(
    conn: sqlite3.Connection, filters: InvocationFilter
) -> list[dict[str, Any]]:
    """Invocations, newest first.

    ``query`` is the history search: a case-insensitive text match on the
    request, the result and the error of the invocation, and on the input
    and the result of its agent turns.
    """
    where = ["1 = 1"]
    args: list[Any] = []
    for column, value in (
        ("i.agent_id", filters.agent_id),
        ("i.source", filters.source),
        ("i.status", filters.status),
    ):
        if value is not None:
            where.append(f"{column} = ?")
            args.append(value)
    if filters.path is not None:
        where.append(path_filter("i."))
        args += [filters.path, filters.path]
    if not filters.dry_run:
        where.append("i.dry_run = 0")
    if filters.before is not None:
        where.append("i.created_at < ?")
        args.append(filters.before)
    if filters.since is not None:
        where.append("i.created_at >= ?")
        args.append(filters.since)
    if filters.query:
        pattern = "%" + _escape_like(filters.query) + "%"
        where.append(
            "(i.request LIKE ? ESCAPE '\\' OR i.result LIKE ? ESCAPE '\\'"
            " OR i.error LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM turns t"
            " WHERE t.invocation_id = i.id AND (t.input LIKE ? ESCAPE '\\'"
            " OR t.result LIKE ? ESCAPE '\\')))"
        )
        args += [pattern] * 5
    columns = ", ".join(f"i.{c.strip()}" for c in _LIST_COLUMNS.split(","))
    if filters.heads:
        columns += _HEADS
    sql = (
        f"SELECT {columns} FROM invocations i WHERE {' AND '.join(where)}"  # noqa: S608
        " ORDER BY i.created_at DESC, i.rowid DESC LIMIT ?"
    )
    args.append(filters.limit)
    items = [_invocation_brief(r) for r in conn.execute(sql, args)]
    _add_token_sums(conn, items)
    _add_conversation(conn, items)
    return items


def _add_token_sums(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    """Add the token sums of the provider calls of each invocation."""
    zero = dict.fromkeys(_ALL_TOKENS, 0)
    for item in items:
        item.update(zero)
    by_id = {item["id"]: item for item in items}
    ids = list(by_id)
    # SQLite allows 32766 parameters; the list limit is far below that.
    if not ids:
        return
    marks = ", ".join("?" * len(ids))
    sql = (
        f"SELECT invocation_id, {_TOKEN_SUMS} FROM provider_calls"  # noqa: S608 - fixed clauses
        f" WHERE invocation_id IN ({marks}) GROUP BY invocation_id"
    )
    for row in conn.execute(sql, ids):
        by_id[row["invocation_id"]].update({k: int(row[k] or 0) for k in _ALL_TOKENS})


# ---------------------------------------------------- conversation turns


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
            f" {_TOKEN_SUMS} FROM provider_calls"
            f" WHERE invocation_id IN ({marks}) GROUP BY invocation_id"
        )
        sums = {r["invocation_id"]: r for r in conn.execute(sql, turn_ids)}
    found: dict[str, Any] = {}
    for chat_id, turns in links.items():
        cost = 0
        calls = 0
        tokens = dict.fromkeys(_ALL_TOKENS, 0)
        for turn in turns:
            row = sums.get(turn.invocation_id)
            if row is None:
                continue
            cost += int(row["cost"] or 0)
            calls += int(row["calls"] or 0)
            for k in _ALL_TOKENS:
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
            "cost_usd": _usd(cost),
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
                "arguments": redact(_load(c["arguments"])),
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
        wake = None if found is None else _load(found[0])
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
        "result": redact(_load(row["result"])),
        "messages": None,
        "usage": {
            "requests": len(calls),
            "tool_calls": len(tool_calls),
            **{k: sum(int(c[k]) for c in calls) for k in _TOKENS},
        },
        "tool_calls": tool_calls,
        "compactions": [],
        "history": info["history"] if info else None,
        # TASK-66.16: the retention rule deleted the tool call index. The
        # tree still holds the calls (``history``).
        "calls_pruned": info is not None
        and retention.calls_pruned(conn, row["agent_id"], info["turn_id"]),
    }


def _audit(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "agent_id": row["agent_id"],
        "agent_version": row["agent_version"],
        "invocation_id": row["invocation_id"],
        "tool": row["tool"],
        "level": row["level"],
        "request": redact(_load(row["request"])),
        "decision": row["decision"],
        "reason_code": row["reason_code"],
        "reason": row["reason"],
        "status": row["status"],
        "error": row["error"],
        "context_id": row["context_id"],
        "previous": redact(_load(row["previous"])),
        "previous_note": row["previous_note"],
        "origin": row_origin(row),
    }


def _provider_call(row: sqlite3.Row) -> dict[str, Any]:
    """One provider call with its token, rate and cost detail.

    ``rates`` are USD per million tokens. ``costs`` are the price table cost
    of each token type: tokens times rate. Both are ``None`` when the meter
    knew no price. ``cost_usd`` is the cost that counts; ``cost_source``
    says where it comes from. ``cache_lifetime`` is the prompt cache
    lifetime of the call (task-29), or ``None``; ``cache_lifetime_sent``
    says whether the request named it or the provider default applied.
    ``reasoning_effort`` is the reasoning effort of the model reference
    (task-40), or ``None``; ``reasoning_effort_sent`` says whether the
    request carried it. ``stream`` is the stream statistics of the call
    (TASK-110, ``providers/chat.py``), or ``None``. ``upstream`` is the
    upstream provider that OpenRouter named for the call (TASK-198), or
    ``None``.
    """
    tokens = {k: int(row[k]) for k in _TOKENS}
    tokens["uncached_input_tokens"] = uncached_input(
        tokens["input_tokens"],
        tokens["cache_read_tokens"],
        tokens["cache_write_tokens"],
    )
    tokens["reasoning_tokens"] = int(row["reasoning_tokens"])
    rate_pusd = {t: row[f"{t}_rate_pusd"] for t in _TYPES}
    rates: dict[str, float] | None = None
    costs: dict[str, float] | None = None
    if all(v is not None for v in rate_pusd.values()):
        rates = {t: _usd(rate_pusd[t]) for t in _TYPES}
        costs = {
            t: float(from_pusd(tokens[_TYPE_TOKENS[t]] * rate_pusd[t]) / MILLION)
            for t in _TYPES
        }
    return {
        "id": row["id"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "provider": row["provider"],
        "call_type": row["call_type"],
        "purpose": row["purpose"],
        "model": row["model"],
        "status": row["status"],
        "error": row["error"],
        "request_id": row["request_id"],
        "stream": _load(row["stream_stats"]),
        "upstream": row["upstream"],
        **tokens,
        "cache_hit_ratio": _ratio(tokens["cache_read_tokens"], tokens["input_tokens"]),
        "cache_lifetime": row["cache_lifetime"],
        "cache_lifetime_sent": bool(row["cache_lifetime_sent"]),
        "reasoning_effort": row["reasoning_effort"],
        "reasoning_effort_sent": bool(row["reasoning_effort_sent"]),
        "rates": rates,
        "costs": costs,
        "cost_usd": _usd(row["cost_pusd"]),
        "cost_source": row["cost_source"],
        "computed_cost_usd": _usd_or_none(row["computed_cost_pusd"]),
        "provider_cost_usd": _usd_or_none(row["provider_cost_pusd"]),
        "drift": row["drift"],
        "price_source": row["price_source"],
        "price_version": row["price_version"],
        "reserved_usd": _usd(row["reserved_pusd"]),
    }


def _turn(
    conn: sqlite3.Connection, row: sqlite3.Row, audit: dict[int, dict[str, Any]]
) -> dict[str, Any]:
    calls = []
    for c in conn.execute(
        "SELECT * FROM turn_tool_calls WHERE turn_id = ? ORDER BY seq", (row["id"],)
    ):
        entry = audit.get(c["audit_id"]) if c["audit_id"] is not None else None
        # The executor writes an audit row for each denial and each write.
        # A call without a row passed the scope check.
        calls.append(
            {
                "seq": c["seq"],
                "created_at": c["created_at"],
                "tool": c["tool"],
                "tool_call_id": c["tool_call_id"],
                "arguments": redact(_load(c["arguments"])),
                "ok": bool(c["ok"]),
                "error_code": c["error_code"],
                "result": redact(_load(c["result"])),
                "result_chars": c["result_chars"],
                "cut": bool(c["cut"]),
                "scope_decision": entry["decision"] if entry else "allowed",
                "audit": entry,
            }
        )
    compactions = [
        {
            "id": c["id"],
            "created_at": c["created_at"],
            "kind": c["kind"],
            "detail": redact(_load(c["detail"])),
            "summary": c["summary"],
        }
        for c in conn.execute(
            "SELECT * FROM turn_compactions WHERE turn_id = ? ORDER BY id",
            (row["id"],),
        )
    ]
    return {
        "id": row["id"],
        "agent_version": row["agent_version"],
        "source": row["source"],
        "source_key": row["source_key"],
        "dry_run": bool(row["dry_run"]),
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "status": row["status"],
        "stop_reason": row["stop_reason"],
        "error": row["error"],
        "input": redact(_load(row["input"])),
        "prompt": redact(row["prompt"]),
        "result": redact(_load(row["result"])),
        "messages": redact(_load(row["messages"])),
        "usage": {
            "requests": row["requests"],
            "tool_calls": row["tool_calls"],
            **{k: row[k] for k in _TOKENS},
        },
        "tool_calls": calls,
        "compactions": compactions,
    }


def invocation_trace(
    conn: sqlite3.Connection, invocation_id: str
) -> dict[str, Any] | None:
    """The full trace of one invocation, or ``None``."""
    row = conn.execute(
        "SELECT * FROM invocations WHERE id = ?", (invocation_id,)
    ).fetchone()
    if row is None:
        return _cache_run_trace(conn, invocation_id)
    invocation = _invocation_brief(row)
    invocation["request"] = redact(_load(row["request"]))
    invocation["result"] = redact(_load(row["result"]))
    invocation["error"] = row["error"]
    audit_rows = [
        _audit(r)
        for r in conn.execute(
            "SELECT * FROM tool_audit WHERE invocation_id = ? ORDER BY id",
            (invocation_id,),
        )
    ]
    audit = {a["id"]: a for a in audit_rows}
    turns = [
        _turn(conn, r, audit)
        for r in conn.execute(
            "SELECT * FROM turns WHERE invocation_id = ? ORDER BY started_at, rowid",
            (invocation_id,),
        )
    ]
    calls = [
        _provider_call(r)
        for r in conn.execute(
            "SELECT * FROM provider_calls WHERE invocation_id = ? ORDER BY id",
            (invocation_id,),
        )
    ]
    # The conversation turns of code agents (TASK-71).
    _add_conversation(conn, [invocation])
    if turn_rows.is_turn_source(row["source"]):
        turns.append(_code_turn(conn, row, invocation.get("turn"), calls, audit_rows))
    trials = [
        {
            "id": r["id"],
            "rule_id": r["rule_id"],
            "version": r["version"],
            "turn_id": r["turn_id"],
            "status": r["status"],
            "rule_result": redact(_load(r["rule_result"])),
            "agent_result": redact(_load(r["agent_result"])),
            "detail": r["detail"],
            "cost_usd": _usd(r["cost_pusd"]),
        }
        for r in conn.execute(
            "SELECT * FROM rule_trials WHERE invocation_id = ? ORDER BY created_at",
            (invocation_id,),
        )
    ]
    # The invocations that merged into this one (task-57): the count and
    # the first ones.
    coalesced = {
        "count": conn.execute(
            "SELECT COUNT(*) FROM invocations WHERE coalesced_into = ?",
            (invocation_id,),
        ).fetchone()[0],
        "invocation_ids": [
            r[0]
            for r in conn.execute(
                "SELECT id FROM invocations WHERE coalesced_into = ?"
                " ORDER BY created_at, rowid LIMIT ?",
                (invocation_id, COALESCED_SHOWN),
            )
        ],
    }
    # The inbox item of an invocation of a machine agent (TASK-210.16).
    item = inbox_rows.item_of_invocation(conn, invocation_id)
    return {
        "invocation": invocation,
        "inbox_items": [] if item is None else [item.to_json()],
        "coalesced": coalesced,
        "turns": turns,
        "audit": audit_rows,
        "provider_calls": calls,
        "trials": trials,
        "cost": _trace_cost(calls),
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
        _provider_call(r)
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
    detail = None if event is None else redact(_load(event["detail"]))
    failed = any(c["status"] == "error" for c in calls) or (
        isinstance(detail, dict) and detail.get("action") == "failed"
    )
    cost = _trace_cost(calls)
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


def _trace_cost(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """The totals of the provider calls of a trace.

    ``costs`` sums the cost of each token type over the calls with a known
    price. ``unpriced_calls`` counts the calls without one.
    """
    tokens = {k: sum(int(c[k]) for c in calls) for k in _ALL_TOKENS}
    priced = [c for c in calls if c["costs"] is not None]
    return {
        "total_usd": sum(c["cost_usd"] for c in calls),
        **tokens,
        "cache_hit_ratio": _ratio(tokens["cache_read_tokens"], tokens["input_tokens"]),
        "costs": {t: sum(c["costs"][t] for c in priced) for t in _TYPES},
        "unpriced_calls": len(calls) - len(priced),
    }


# ------------------------------------------------------------ invocation summary

# Each path of ``router.models.Path``, and ``none``. A machine invocation
# has the path ``machine`` (TASK-210.12).
SUMMARY_PATHS = (
    "rule",
    "agent_turn",
    "fallback",
    "code",
    "conversation",
    "machine",
    "none",
)


@dataclass(frozen=True, slots=True)
class SummaryRange:
    """The range of an invocation summary.

    ``since`` and ``until`` are aware times; the range is ``[since, until)``.
    ``bucket`` is ``hour`` or ``day``. ``tz`` is the local time zone that
    aligns the buckets.
    """

    since: datetime
    until: datetime
    bucket: str
    tz: tzinfo
    agent_id: str | None = None
    dry_run: bool = False


def _next_start(start: datetime, bucket: str, tz: tzinfo) -> datetime:
    if bucket == "hour":
        return (start.astimezone(UTC) + timedelta(hours=1)).astimezone(tz)
    return datetime.combine(start.date() + timedelta(days=1), time(), tzinfo=tz)


def bucket_starts(span: SummaryRange) -> list[datetime]:
    """The local starts of the buckets that overlap the range.

    An hour bucket starts at a full local hour, a day bucket at local
    midnight. A day can have 23 or 25 hours when the clock changes.
    """
    local = span.since.astimezone(span.tz)
    if span.bucket == "hour":
        start = local.replace(minute=0, second=0, microsecond=0)
    else:
        start = datetime.combine(local.date(), time(), tzinfo=span.tz)
    starts: list[datetime] = []
    while start < span.until:
        starts.append(start)
        start = _next_start(start, span.bucket, span.tz)
    return starts


def _empty_group() -> dict[str, Any]:
    return {
        "count": 0,
        "cost_pusd": 0,
        "by_path": dict.fromkeys(SUMMARY_PATHS, 0),
        "by_source": {},
        "by_status": {},
        **dict.fromkeys(_ALL_TOKENS, 0),
    }


def _public_group(group: dict[str, Any]) -> dict[str, Any]:
    data = {k: v for k, v in group.items() if k != "cost_pusd"}
    data["cost_usd"] = _usd(group["cost_pusd"])
    return data


def summary_statements(span: SummaryRange) -> tuple[str, str, list[Any]]:
    """The two statements of a summary and their arguments: the counts by
    minute, path, source and status, and the token sums by minute."""
    where = ["i.created_at >= ?", "i.created_at < ?"]
    args: list[Any] = [
        span.since.astimezone(UTC).isoformat(),
        span.until.astimezone(UTC).isoformat(),
    ]
    if span.agent_id is not None:
        where.append("i.agent_id = ?")
        args.append(span.agent_id)
    if not span.dry_run:
        where.append("i.dry_run = 0")
    clause = " AND ".join(where)
    minute = "substr(i.created_at, 1, 16)"

    counts_sql = (
        f"SELECT {minute} AS m, COALESCE({path_sql('i.')}, 'none') AS path, i.source,"  # noqa: S608 - fixed clauses
        " i.status, COUNT(*) AS n, SUM(i.cost_pusd) AS cost"
        f" FROM invocations i WHERE {clause} GROUP BY m, path, i.source, i.status"
    )
    tokens_sql = (
        f"SELECT {minute} AS m, {_TOKEN_SUMS} FROM invocations i"  # noqa: S608 - fixed clauses
        f" JOIN provider_calls p ON p.invocation_id = i.id WHERE {clause} GROUP BY m"
    )
    return counts_sql, tokens_sql, args


def invocation_summary(conn: sqlite3.Connection, span: SummaryRange) -> dict[str, Any]:
    """Invocation counts, cost and tokens in the range, by bucket.

    Each bucket and the total count the invocations by path (``none`` for
    an invocation without a path, for example one that runs), by source and
    by status. The cost is the cost that the router recorded, as in the
    invocation list. The tokens are the sums of the provider calls.

    SQL groups the rows by UTC minute. Python puts each minute in its local
    bucket: every time zone offset is a multiple of 15 minutes.
    """
    counts_sql, tokens_sql, args = summary_statements(span)
    starts = bucket_starts(span)
    starts_utc = [s.astimezone(UTC) for s in starts]
    groups = [_empty_group() for _ in starts]
    total = _empty_group()

    def bucket_of(text: str) -> dict[str, Any]:
        at = datetime.fromisoformat(text + ":00+00:00")
        return groups[max(bisect_right(starts_utc, at) - 1, 0)]

    for row in conn.execute(counts_sql, args):
        n = int(row["n"])
        for group in (bucket_of(row["m"]), total):
            group["count"] += n
            group["cost_pusd"] += int(row["cost"] or 0)
            group["by_path"][row["path"]] += n
            by_source = group["by_source"]
            by_source[row["source"]] = by_source.get(row["source"], 0) + n
            by_status = group["by_status"]
            by_status[row["status"]] = by_status.get(row["status"], 0) + n

    for row in conn.execute(tokens_sql, args):
        for group in (bucket_of(row["m"]), total):
            for key in _ALL_TOKENS:
                group[key] += int(row[key] or 0)

    def edge(at: datetime) -> str:
        return at.astimezone(span.tz).isoformat()

    buckets = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else None
        end = span.until if end is None or end > span.until else end
        buckets.append(
            {
                "start": edge(max(start, span.since)),
                "end": edge(end),
                **_public_group(groups[index]),
            }
        )
    return {
        "since": edge(span.since),
        "until": edge(span.until),
        "bucket": span.bucket,
        "total": _public_group(total),
        "buckets": buckets,
    }


# ---------------------------------------------------------------- audit log


@dataclass(frozen=True, slots=True)
class HaActions:
    """The rule of an **HA action** (TASK-125): a call that changed HA or
    would change it. The "Other HA actions" list of the Outputs tab shows
    only these rows (``view=actions``).

    A row is an HA action when both of these are true:

    - Its tool is in ``tools``: a tool that writes to HA, apart from
      ``output.set`` (the tab shows the output values per output).
    - It is not a read. A read is a permitted call with the level ``read``,
      or an ``ha.call_service`` call with ``return_response`` that is on
      the read path or names a service in ``read_services`` (the data-only
      services, ``READ_ALLOWLIST``). A denied row keeps the level of the
      tool, so only the request tells a read attempt from a write attempt.

    The rule takes permitted rows (live, shadow and dry run) and denied
    rows. The ``decision`` filter splits them.
    """

    tools: frozenset[str]
    read_services: frozenset[str]

    def clause(self) -> tuple[str, list[Any]]:
        """The SQL condition on ``tool_audit`` and its parameters."""
        tools = sorted(self.tools)
        services = sorted(self.read_services)
        tool_marks = ", ".join("?" for _ in tools) or "NULL"
        service_marks = ", ".join("?" for _ in services) or "NULL"
        sql = (
            f"(tool IN ({tool_marks}) AND NOT ("
            "(decision = 'allowed' AND level = 'read')"
            " OR (tool = 'ha.call_service'"
            " AND json_extract(request, '$.return_response') = 1"
            " AND (level = 'read' OR json_extract(request, '$.domain') || '.'"
            f" || json_extract(request, '$.service') IN ({service_marks})))))"
        )
        return sql, [*tools, *services]


# Whether a ``dry_run`` row is a would-be write of shadow mode: the shadow
# log holds a row with its audit ID. A test invocation also gives
# ``dry_run``, without such a row.
_SHADOW_ROW = (
    "EXISTS (SELECT 1 FROM code_shadow_writes AS w"
    " WHERE w.invocation_id = tool_audit.invocation_id"
    " AND w.audit_id = tool_audit.id) AS shadow"
)


@dataclass(frozen=True, slots=True)
class AuditFilter:
    """The filters of the audit log. ``None`` means no filter."""

    agent_id: str | None = None
    decision: str | None = None
    tool: str | None = None
    before: int | None = None
    limit: int = 100
    # The "Changes to HA" view: a permitted row only if its tool is one of
    # these and its level is not ``read``. Denied rows stay. ``None`` means
    # every row. A permitted read has a row only for a call from code
    # (task-66.5), for example the read path of ``ha.call_service``.
    change_tools: frozenset[str] | None = None
    # The "Other HA actions" view (``HaActions``). Each row also gets
    # ``shadow``. It takes the place of ``change_tools``.
    ha_actions: HaActions | None = None


def list_audit(conn: sqlite3.Connection, filters: AuditFilter) -> list[dict[str, Any]]:
    """Audit rows, newest first."""
    where = ["1 = 1"]
    args: list[Any] = []
    for column, value in (
        ("agent_id", filters.agent_id),
        ("decision", filters.decision),
        ("tool", filters.tool),
    ):
        if value is not None:
            where.append(f"{column} = ?")
            args.append(value)
    if filters.before is not None:
        where.append("id < ?")
        args.append(filters.before)
    columns = "*"
    if filters.ha_actions is not None:
        clause, clause_args = filters.ha_actions.clause()
        where.append(clause)
        args.extend(clause_args)
        columns = f"*, {_SHADOW_ROW}"
    elif filters.change_tools is not None:
        tools = sorted(filters.change_tools)
        marks = ", ".join("?" for _ in tools) or "NULL"
        where.append(
            f"(decision = 'denied' OR (tool IN ({marks}) AND level != 'read'))"
        )
        args.extend(tools)
    sql = (
        f"SELECT {columns} FROM tool_audit WHERE {' AND '.join(where)}"  # noqa: S608
        " ORDER BY id DESC LIMIT ?"
    )
    args.append(filters.limit)
    rows = []
    for r in conn.execute(sql, args):
        entry = _audit(r)
        if filters.ha_actions is not None:
            entry["shadow"] = bool(r["shadow"])
        rows.append(entry)
    return rows


# ------------------------------------------------- schedules and subscriptions


def triggers(conn: sqlite3.Connection, agent_id: str | None) -> dict[str, Any]:
    """The triggers, each with its last run or event (TASK-160).

    Each item has the type (time or event), the delivery and the
    instructions from its spec. ``runs`` and ``events`` hold the newest
    rows; ``scheduler_runs`` rows of the minimum wake-up before TASK-160
    (no item) stay in ``runs``. The caller adds ``next_due_at``."""
    where, args = ("WHERE agent_id = ?", [agent_id]) if agent_id else ("", [])
    items = []
    for r in conn.execute(
        f"SELECT * FROM scheduler_items {where} ORDER BY agent_id, created_at",  # noqa: S608
        args,
    ):
        last_run = conn.execute(
            "SELECT due_at, at, status, missed_count, invocation_id, result_status,"
            " result_code FROM scheduler_runs WHERE item_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (r["id"],),
        ).fetchone()
        last_event = conn.execute(
            "SELECT event_type, entity_id, origin, received_at, outcome, detail,"
            " invocation_id FROM scheduler_events WHERE subscription_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (r["id"],),
        ).fetchone()
        spec = redact(_load(r["spec"]))
        items.append(
            {
                "id": r["id"],
                "agent_id": r["agent_id"],
                "declared_id": r["declared_id"],
                "type": spec.get("type"),
                "deliver": spec.get("deliver", "code"),
                "instructions": spec.get("instructions"),
                "spec": spec,
                "enabled": bool(r["enabled"]),
                "run_at": r["run_at"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "last_run": dict(last_run) if last_run else None,
                "last_event": dict(last_event) if last_event else None,
            }
        )
    runs = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM scheduler_runs {where} ORDER BY id DESC LIMIT 50",  # noqa: S608
            args,
        )
    ]
    events = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM scheduler_events {where} ORDER BY id DESC LIMIT 50",  # noqa: S608
            args,
        )
    ]
    return {"items": items, "runs": runs, "events": events}


# ---------------------------------------------------------------- cost


def _totals(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "calls": int(row["calls"] or 0),
        "cost_usd": _usd(row["cost"]),
        "embedding_cost_usd": _usd(row["embedding_cost"]),
        **{k: int(row[k] or 0) for k in _ALL_TOKENS},
    }


def cost(
    conn: sqlite3.Connection, since_day: str, agent_id: str | None
) -> dict[str, Any]:
    """Provider cost from ``since_day`` (local date), by agent, agent type
    (``by_kind``), day, path, call type, purpose, and day and agent together.

    The type of a call of no agent is the type that paid for it
    (TASK-231.6). It is ``None`` for a call from before this rule.

    The path is the path of the linked invocation. A call without an
    invocation has the path ``embedding`` for an embedding, else ``other``.
    An invocation that did not finish has the path ``none``.
    """
    sums = (
        "COUNT(*) AS calls, SUM(p.cost_pusd) AS cost,"
        " SUM(CASE WHEN p.call_type = 'embedding' THEN p.cost_pusd ELSE 0 END)"
        " AS embedding_cost, "
        + ", ".join(f"SUM(p.{k}) AS {k}" for k in (*_TOKENS, "reasoning_tokens"))
        + ", SUM(MAX(p.input_tokens - p.cache_read_tokens - p.cache_write_tokens, 0))"
        " AS uncached_input_tokens"
    )
    path = (
        "CASE WHEN p.invocation_id IS NULL THEN"
        " (CASE WHEN p.call_type = 'embedding' THEN 'embedding' ELSE 'other' END)"
        f" ELSE COALESCE({path_sql('i.')}, 'none') END"
    )
    kind = (
        "CASE WHEN p.agent_id IS NULL THEN p.harness ELSE"
        " (SELECT a.kind FROM agents a WHERE a.id = p.agent_id) END"
    )
    base = (
        " FROM provider_calls p LEFT JOIN invocations i ON i.id = p.invocation_id"
        " WHERE p.budget_day >= ?"
    )
    args: list[Any] = [since_day]
    if agent_id is not None:
        base += " AND p.agent_id = ?"
        args.append(agent_id)

    def group(key: str, name: str) -> list[dict[str, Any]]:
        sql = f"SELECT {key} AS k, {sums}{base} GROUP BY k ORDER BY k"
        return [{name: r["k"], **_totals(r)} for r in conn.execute(sql, args)]

    day_agent_sql = (
        f"SELECT p.budget_day AS k_day, p.agent_id AS k_agent, {sums}{base}"
        " GROUP BY k_day, k_agent ORDER BY k_day, k_agent"
    )
    by_day_agent = [
        {"day": r["k_day"], "agent_id": r["k_agent"], **_totals(r)}
        for r in conn.execute(day_agent_sql, args)
    ]

    total = conn.execute(f"SELECT {sums}{base}", args).fetchone()
    return {
        "since": since_day,
        "total": _totals(total),
        "by_agent": group("p.agent_id", "agent_id"),
        "by_kind": group(kind, "kind"),
        "by_day": group("p.budget_day", "day"),
        "by_path": group(path, "path"),
        "by_type": group("p.call_type", "call_type"),
        "by_purpose": group("p.purpose", "purpose"),
        "by_day_agent": by_day_agent,
    }


def denied_calls(
    conn: sqlite3.Connection, agent_id: str, limit: int
) -> list[dict[str, Any]]:
    """The newest denied calls of one agent."""
    return list_audit(
        conn, AuditFilter(agent_id=agent_id, decision="denied", limit=limit)
    )
