"""The read queries of turns and traces (design-machine sections 13 and 18).

A **turn** is one trace ID of one agent. Its cause comes from the inbox item
of the trace, or the agent started it. Its cost, its model calls and its
times come from the records of the app (the meter, the audit log, the
messages and the inbox), never from a span.

The spans are text of the agent. The queries return them as JSON data with
``reported: true``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from hagent_app.common.traces import utc_text
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.traces import STORED
from hagent_app.providers.prices import from_pusd

# The spans, the records of each kind and the bytes of model messages of one
# answer. A normal turn is far below them.
MAX_SPANS = 5000
MAX_RECORDS = 5000
MAX_MESSAGE_BYTES = 32 * 1024 * 1024
# The depth of the span tree: a deeper span hangs on its last ancestor in
# this depth. A chain of spans must not break the JSON encoder.
MAX_DEPTH = 100
PREVIEW_CHARS = 200
TURN_TYPES = ("message", "trigger", "schedule", "error")


def _utc(value: str | None) -> str | None:
    """A stored time as fixed-width UTC text. The meter writes local
    times."""
    if value is None:
        return None
    try:
        return utc_text(datetime.fromisoformat(value))
    except ValueError:
        return None


@dataclass(slots=True)
class Records:
    """The sums of the app records of one trace."""

    cost_pusd: int = 0
    model_calls: int = 0
    ha_calls: int = 0
    errors: int = 0
    times: list[str] = field(default_factory=list)

    def add_times(self, *values: str | None) -> None:
        self.times += [t for v in values if (t := _utc(v)) is not None]

    @property
    def cost_usd(self) -> float:
        return float(from_pusd(self.cost_pusd))


def records_of(
    conn: sqlite3.Connection, agent_id: str, trace_ids: Iterable[str]
) -> dict[str, Records]:
    """The sums of the records of each trace of the agent."""
    ids = list(dict.fromkeys(trace_ids))
    found = {trace_id: Records() for trace_id in ids}
    if not ids:
        return found
    marks = ",".join("?" * len(ids))
    args = (agent_id, *ids)
    for row in conn.execute(
        "SELECT trace_id, COUNT(*) AS n, SUM(cost_pusd) AS cost,"  # noqa: S608 - marks
        " SUM(status = 'error') AS errors, MIN(started_at) AS first,"
        " MAX(finished_at) AS last FROM provider_calls"
        f" WHERE agent_id = ? AND trace_id IN ({marks}) GROUP BY trace_id",
        args,
    ):
        one = found[row["trace_id"]]
        one.model_calls, one.cost_pusd = int(row["n"]), int(row["cost"] or 0)
        one.errors += int(row["errors"] or 0)
        one.add_times(row["first"], row["last"])
    for row in conn.execute(
        "SELECT trace_id, COUNT(*) AS n,"  # noqa: S608 - marks
        " SUM(status IN ('error', 'denied')) AS errors, MIN(created_at) AS first,"
        " MAX(COALESCE(finished_at, created_at)) AS last FROM tool_audit"
        f" WHERE agent_id = ? AND trace_id IN ({marks}) GROUP BY trace_id",
        args,
    ):
        one = found[row["trace_id"]]
        one.ha_calls = int(row["n"])
        one.errors += int(row["errors"] or 0)
        one.add_times(row["first"], row["last"])
    for row in conn.execute(
        "SELECT trace_id, MIN(created_at) AS first, MAX(created_at) AS last"  # noqa: S608 - marks
        f" FROM machine_messages WHERE agent_id = ? AND trace_id IN ({marks})"
        " GROUP BY trace_id",
        args,
    ):
        found[row["trace_id"]].add_times(row["first"], row["last"])
    return found


def turn_json(
    trace_id: str | None, item: inbox_rows.Item | None, records: Records | None
) -> dict[str, Any]:
    """The ``turn`` of section 18.2."""
    times = [] if records is None else records.times
    return {
        "trace_id": trace_id,
        "item_id": None if item is None else item.id,
        "cause": "agent" if item is None else item.cause,
        "cause_text": "Started by the agent" if item is None else item.cause_text,
        "started_at": min(times, default=None) if item is None else item.created_at,
        "ended_at": max(times, default=None) if item is None else item.ended_at,
        "cost_usd": None if records is None else records.cost_usd,
        "model_calls": None if records is None else records.model_calls,
    }


def _item(
    conn: sqlite3.Connection, agent_id: str, trace_id: str
) -> inbox_rows.Item | None:
    """The inbox item of a trace: the trace of the item, else the link by
    the span attribute."""
    ident = inbox_rows.item_of_trace(conn, agent_id, trace_id)
    if ident is None:
        row = conn.execute(
            "SELECT item_id FROM machine_traces WHERE agent_id = ? AND trace_id = ?",
            (agent_id, trace_id),
        ).fetchone()
        if row is None or row["item_id"] is None:
            return None
        ident = inbox_rows.item_id(int(row["item_id"]))
    return inbox_rows.get_item(conn, agent_id, ident)


def _preview(item: inbox_rows.Item | None) -> str | None:
    """The text of an operator or peer message, or of an answer."""
    if item is None:
        return None
    text = item.data.get("text")
    if not isinstance(text, str) or not text:
        choice = item.data.get("choice")
        text = choice.get("label") if isinstance(choice, dict) else None
    return text[:PREVIEW_CHARS] if isinstance(text, str) else None


def _turn_entry(
    conn: sqlite3.Connection, row: sqlite3.Row, agent_id: str, records: Records
) -> dict[str, Any]:
    item = (
        None
        if row["item_id"] is None
        else inbox_rows.get_item(
            conn, agent_id, inbox_rows.item_id(int(row["item_id"]))
        )
    )
    turn = turn_json(row["trace_id"], item, records)
    if item is None and not records.times:
        # Only spans: the times at which the app got them.
        turn["started_at"], turn["ended_at"] = row["first_at"], row["last_at"]
    span_errors = conn.execute(
        "SELECT COUNT(*) FROM machine_spans WHERE trace = ? AND status = 'error'",
        (row["id"],),
    ).fetchone()[0]
    return {
        **turn,
        "kind": None if item is None else item.kind,
        "state": None if item is None else item.state,
        "text": _preview(item),
        "ha_calls": records.ha_calls,
        "errors": records.errors + int(item is not None and _failed(item)),
        "spans": max(0, int(row["spans"])),
        "reported_errors": int(span_errors),
        "dropped": int(row["dropped"]),
    }


def _failed(item: inbox_rows.Item) -> bool:
    cancelled = item.data.get("ended_by") == "cancel"
    return item.state in ("failed", "expired") and not cancelled


_ERROR = (
    "((i.state IN ('failed', 'expired')"
    " AND json_extract(i.data, '$.ended_by') IS NULL)"
    " OR EXISTS (SELECT 1 FROM machine_spans s WHERE s.trace = t.id"
    " AND s.status = 'error')"
    " OR EXISTS (SELECT 1 FROM provider_calls p WHERE p.agent_id = t.agent_id"
    " AND p.trace_id = t.trace_id AND p.status = 'error')"
    " OR EXISTS (SELECT 1 FROM tool_audit a WHERE a.agent_id = t.agent_id"
    " AND a.trace_id = t.trace_id AND a.status IN ('error', 'denied')))"
)
_TYPES = {
    "message": "i.kind IN ('message', 'answer', 'peer')",
    "trigger": "(i.kind IN ('trigger', 'invocation') AND i.cause != 'schedule')",
    "schedule": "i.cause = 'schedule'",
    "error": _ERROR,
}
_SEARCH = (
    "(t.trace_id = ? OR i.cause_text LIKE ? ESCAPE '\\'"
    " OR json_extract(i.data, '$.text') LIKE ? ESCAPE '\\'"
    " OR EXISTS (SELECT 1 FROM machine_messages m JOIN code_chat_posts c"
    " ON c.id = m.id WHERE m.agent_id = t.agent_id AND m.trace_id = t.trace_id"
    " AND (c.text LIKE ? ESCAPE '\\' OR m.title LIKE ? ESCAPE '\\'))"
    " OR EXISTS (SELECT 1 FROM machine_spans s WHERE s.trace = t.id"
    " AND s.name LIKE ? ESCAPE '\\'))"
)


@dataclass(frozen=True, slots=True)
class TurnFilter:
    """The filters of the turn list. The times are UTC text. ``before`` is
    the cursor: the time and the row ID of the last turn of a page."""

    type: str | None = None
    query: str | None = None
    since: str | None = None
    until: str | None = None
    before: tuple[str, int] | None = None
    limit: int = 50


def list_turns(
    conn: sqlite3.Connection, agent_id: str, filters: TurnFilter
) -> dict[str, Any]:
    """One page of the turns of the agent, newest first."""
    where, args = ["t.agent_id = ?"], [agent_id]
    values: list[Any] = [*args]
    if filters.since is not None:
        where.append("t.first_at >= ?")
        values.append(filters.since)
    if filters.until is not None:
        where.append("t.first_at < ?")
        values.append(filters.until)
    if filters.before is not None:
        where.append("(t.first_at, t.id) < (?, ?)")
        values += filters.before
    if filters.type is not None:
        where.append(_TYPES[filters.type])
    if filters.query:
        text = filters.query
        for char in "\\%_":
            text = text.replace(char, f"\\{char}")
        where.append(_SEARCH)
        values += [filters.query.lower(), *([f"%{text}%"] * 5)]
    rows = conn.execute(
        "SELECT t.* FROM machine_traces t LEFT JOIN machine_inbox i"  # noqa: S608 - fixed clauses
        " ON i.id = t.item_id AND i.agent_id = t.agent_id"
        f" WHERE {' AND '.join(where)} ORDER BY t.first_at DESC, t.id DESC LIMIT ?",
        (*values, filters.limit + 1),
    ).fetchall()
    more = len(rows) > filters.limit
    rows = rows[: filters.limit]
    records = records_of(conn, agent_id, [r["trace_id"] for r in rows])
    return {
        "turns": [_turn_entry(conn, r, agent_id, records[r["trace_id"]]) for r in rows],
        "next_cursor": f"{rows[-1]['first_at']}~{rows[-1]['id']}" if more else None,
    }


def dropped_hours(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """The dropped spans of the agent for each hour (UTC), newest first."""
    rows = conn.execute(
        "SELECT hour, reason, count FROM machine_span_counts WHERE agent_id = ?"
        " AND reason != ? ORDER BY hour DESC, reason LIMIT 200",
        (agent_id, STORED),
    ).fetchall()
    return [
        {"hour": f"{r['hour']}:00:00Z", "reason": r["reason"], "count": r["count"]}
        for r in rows
    ]


def outside_hours(
    conn: sqlite3.Connection, agent_id: str, since: str
) -> list[dict[str, Any]]:
    """The app records without a trace for each hour (UTC), newest first:
    the group "outside a turn" of section 13. ``since`` is UTC text."""
    hours: dict[str, dict[str, Any]] = {}

    def entry(hour: str) -> dict[str, Any]:
        return hours.setdefault(
            hour, {"hour": hour, "model_calls": 0, "cost_usd": 0.0, "ha_calls": 0}
        )

    # ``budget_day`` is a local date: one day more covers each time zone.
    for row in conn.execute(
        "SELECT strftime('%Y-%m-%dT%H:00:00Z', started_at) AS hour, COUNT(*) AS n,"
        " SUM(cost_pusd) AS cost FROM provider_calls WHERE agent_id = ?"
        " AND trace_id IS NULL AND budget_day >= date(?, '-1 day')"
        " AND datetime(started_at) >= datetime(?) GROUP BY hour",
        (agent_id, since, since),
    ):
        one = entry(row["hour"])
        one["model_calls"] = int(row["n"])
        one["cost_usd"] = float(from_pusd(int(row["cost"] or 0)))
    for row in conn.execute(
        "SELECT strftime('%Y-%m-%dT%H:00:00Z', created_at) AS hour, COUNT(*) AS n"
        " FROM tool_audit WHERE agent_id = ? AND trace_id IS NULL"
        " AND created_at >= ? GROUP BY hour",
        (agent_id, since),
    ):
        entry(row["hour"])["ha_calls"] = int(row["n"])
    return sorted(hours.values(), key=lambda h: h["hour"], reverse=True)


def get_turn(
    conn: sqlite3.Connection, agent_id: str, trace_id: str
) -> dict[str, Any] | None:
    """One turn, or ``None`` when the agent has no record or span of it."""
    row = conn.execute(
        "SELECT * FROM machine_traces WHERE agent_id = ? AND trace_id = ?",
        (agent_id, trace_id),
    ).fetchone()
    records = records_of(conn, agent_id, [trace_id])[trace_id]
    if row is not None:
        return _turn_entry(conn, row, agent_id, records)
    # The retention of the spans deleted the row; the app records stay.
    item = _item(conn, agent_id, trace_id)
    if item is None and not records.times:
        return None
    return {
        **turn_json(trace_id, item, records),
        "kind": None if item is None else item.kind,
        "state": None if item is None else item.state,
        "text": _preview(item),
        "ha_calls": records.ha_calls,
        "errors": records.errors + int(item is not None and _failed(item)),
        "spans": 0,
        "reported_errors": 0,
        "dropped": 0,
    }


# ------------------------------------------------------------ one trace


def _time(ns: int | None) -> str | None:
    if ns is None:
        return None
    seconds, rest = divmod(ns, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, UTC).replace(microsecond=rest // 1000)
    return utc_text(moment)


def _span(row: sqlite3.Row) -> dict[str, Any]:
    data = json.loads(row["data"])
    kind = data["attributes"].get("gen_ai.operation.name")
    return {
        "span_id": row["span_id"],
        "parent_span_id": row["parent_span_id"],
        "name": row["name"],
        "type": kind if isinstance(kind, str) and kind else "span",
        "kind": row["kind"],
        "start": _time(row["start_ns"]),
        "end": _time(row["end_ns"]),
        "status": {"code": row["status"], "message": data["status_message"]},
        "attributes": data["attributes"],
        "events": [
            {
                "name": e["name"],
                "at": _time(e["at_ns"]),
                "attributes": e["attributes"],
            }
            for e in data["events"]
        ],
        "links": data["links"],
        "resource": data["resource"],
        "scope": data["scope"],
        "reported": True,
        "children": [],
    }


def _item_span(item: inbox_rows.Item) -> dict[str, Any]:
    """The app span of an inbox item (section 5.11.4): from its creation to
    its end. The inbox row is its only store."""
    status = "unset"
    if item.state in inbox_rows.ENDED:
        status = "error" if _failed(item) else "ok"
    return {
        "span_id": item.span_id,
        "parent_span_id": None,
        "name": f"hagent.inbox_item {item.id}",
        "type": "inbox_item",
        "kind": "internal",
        "start": item.created_at,
        "end": item.ended_at,
        "status": {"code": status, "message": ""},
        "attributes": {
            "hagent.inbox_item": item.id,
            "hagent.inbox_item.kind": item.kind,
            "hagent.inbox_item.cause": item.cause,
            "hagent.inbox_item.cause_text": item.cause_text,
            "hagent.inbox_item.state": item.state,
            "hagent.inbox_item.attempt": item.attempt,
        },
        "events": [],
        "links": [],
        "resource": {},
        "scope": {"name": "hagent", "version": "", "attributes": {}},
        "reported": False,
        "children": [],
    }


def build_tree(spans: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The spans as a tree, in their order. A span whose parent is not in
    ``spans`` is a root. The agent chooses the parent IDs, so they can make
    a circle: the first span of a circle is a root too."""
    known = {s["span_id"] for s in spans}
    children: dict[str, list[dict[str, Any]]] = {}
    starts: list[dict[str, Any]] = []
    for span in spans:
        parent = span["parent_span_id"]
        if parent is None or parent not in known:
            starts.append(span)
        else:
            children.setdefault(parent, []).append(span)
    roots: list[dict[str, Any]] = []
    seen: set[str] = set()
    for start in (*starts, *spans):
        if start["span_id"] in seen:
            continue
        seen.add(start["span_id"])
        roots.append(start)
        # Each entry: a span, the list for its children, and their depth.
        todo = [(start, start["children"], 1)]
        for span, place, depth in todo:
            for child in children.get(span["span_id"], ()):
                if child["span_id"] in seen:
                    continue
                seen.add(child["span_id"])
                place.append(child)
                deeper = depth + 1 < MAX_DEPTH
                todo.append(
                    (
                        child,
                        child["children"] if deeper else place,
                        depth + 1 if deeper else depth,
                    )
                )
    return roots


def _model_messages(
    conn: sqlite3.Connection, trace: int
) -> tuple[dict[str, Any], list[str]]:
    """The model messages of the first ``MAX_SPANS`` spans by address, and
    the addresses past the size of one answer."""
    found: dict[str, Any] = {}
    omitted: list[str] = []
    size = 0
    for row in conn.execute(
        "SELECT m.address, m.bytes, m.id FROM machine_model_messages m WHERE m.id IN"
        " (SELECT r.message FROM machine_span_refs r WHERE r.span IN"
        " (SELECT id FROM machine_spans WHERE trace = ?"
        " ORDER BY start_ns, id LIMIT ?)) ORDER BY m.id",
        (trace, MAX_SPANS),
    ).fetchall():
        size += int(row["bytes"])
        if size > MAX_MESSAGE_BYTES:
            omitted.append(row["address"])
            continue
        text = conn.execute(
            "SELECT content FROM machine_model_messages WHERE id = ?", (row["id"],)
        ).fetchone()[0]
        found[row["address"]] = json.loads(text)
    return found, omitted


def _records(
    conn: sqlite3.Connection, agent_id: str, trace_id: str
) -> list[dict[str, Any]]:
    """The app records of a trace, oldest first."""
    args = (agent_id, trace_id, MAX_RECORDS)
    out: list[dict[str, Any]] = [
        {
            "type": "model_call",
            "id": r["id"],
            "span_id": r["span_id"],
            "at": _utc(r["started_at"]),
            "ended_at": _utc(r["finished_at"]),
            "provider": r["provider"],
            "model": r["model"],
            "status": r["status"],
            "error": r["error"],
            "input_tokens": r["input_tokens"],
            "cache_read_tokens": r["cache_read_tokens"],
            "cache_write_tokens": r["cache_write_tokens"],
            "output_tokens": r["output_tokens"],
            "cost_usd": float(from_pusd(int(r["cost_pusd"]))),
        }
        for r in conn.execute(
            "SELECT * FROM provider_calls WHERE agent_id = ? AND trace_id = ?"
            " ORDER BY id LIMIT ?",
            args,
        )
    ]
    out += [
        {
            "type": "ha_call",
            "id": r["id"],
            "span_id": r["span_id"],
            "at": _utc(r["created_at"]),
            "ended_at": _utc(r["finished_at"]),
            "tool": r["tool"],
            "request": json.loads(r["request"]),
            "decision": r["decision"],
            "reason_code": r["reason_code"],
            "reason": r["reason"],
            "status": r["status"],
            "error": r["error"],
        }
        for r in conn.execute(
            "SELECT * FROM tool_audit WHERE agent_id = ? AND trace_id = ?"
            " ORDER BY id LIMIT ?",
            args,
        )
    ]
    out += [
        {
            # The card of a harness request is a message of the app.
            "type": "message" if r["request_id"] is None else "request",
            "id": f"post-{r['id']}",
            "span_id": r["span_id"],
            "at": r["created_at"],
            "ended_at": None,
            "kind": r["kind"],
            "title": r["title"],
            "text": r["text"],
            "request_id": r["request_id"] and f"req-{r['request_id']}",
        }
        for r in conn.execute(
            "SELECT m.id, m.span_id, m.created_at, m.kind, m.title, m.request_id,"
            " substr(c.text, 1, ?) AS text FROM machine_messages m"
            " JOIN code_chat_posts c ON c.id = m.id"
            " WHERE m.agent_id = ? AND m.trace_id = ? ORDER BY m.created_at LIMIT ?",
            (PREVIEW_CHARS, *args),
        )
    ]
    out.sort(key=lambda r: r["at"] or "")
    return out


def get_trace(
    conn: sqlite3.Connection, agent_id: str, trace_id: str
) -> dict[str, Any] | None:
    """The spans of a trace as a tree, with the model messages and the app
    records, or ``None``."""
    turn = get_turn(conn, agent_id, trace_id)
    if turn is None:
        return None
    row = conn.execute(
        "SELECT id FROM machine_traces WHERE agent_id = ? AND trace_id = ?",
        (agent_id, trace_id),
    ).fetchone()
    spans: list[dict[str, Any]] = []
    messages: dict[str, Any] = {}
    omitted: list[str] = []
    if row is not None:
        spans = [
            _span(r)
            for r in conn.execute(
                "SELECT * FROM machine_spans WHERE trace = ?"
                " ORDER BY start_ns, id LIMIT ?",
                (row["id"], MAX_SPANS),
            )
        ]
        messages, omitted = _model_messages(conn, int(row["id"]))
    item = _item(conn, agent_id, trace_id)
    if item is not None and item.trace_id == trace_id:
        spans.insert(0, _item_span(item))
    return {
        "trace_id": trace_id,
        "agent_id": agent_id,
        "turn": turn,
        "spans": build_tree(spans),
        "span_count": turn["spans"],
        "messages": messages,
        "messages_omitted": omitted,
        "records": _records(conn, agent_id, trace_id),
        "dropped": turn["dropped"],
    }
