"""The read queries of turns and traces (design-machine sections 13 and 18).

A **turn** is one trace ID of one agent. Its cause comes from the inbox item
of the trace, or the agent started it. Its cost, its model calls and its
times come from the records of the app (the meter, the audit log, the
messages and the inbox), never from a span.

The spans are text of the agent. The answer gives them as JSON data with
``reported: true``.

A trace can fill the size limit of its agent, and parsed JSON needs up to 30
times the memory of its text. So ``read_trace`` limits the bytes of each part
of one answer, and ``trace_pieces`` puts the stored JSON text into the answer
without a parse.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from hagent_app import json_text
from hagent_app.common.traces import utc_text
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.traces import (
    MESSAGE_PREFIX,
    SOURCE_PREFIX,
    STORED,
    time_text,
)
from hagent_app.providers.prices import from_pusd

# The spans and the records of each kind in one answer, and the bytes of its
# spans, its model messages with the sources, and the requests of its HA
# calls. A normal turn is far below them.
MAX_SPANS = 5000
MAX_RECORDS = 5000
MAX_SPAN_BYTES = 16 * 1024 * 1024
MAX_MESSAGE_BYTES = 32 * 1024 * 1024
MAX_REQUEST_BYTES = 8 * 1024 * 1024
# The depth of the span tree: a deeper span hangs on its last ancestor in
# this depth. A chain of spans must not break the JSON encoder.
MAX_DEPTH = 100
PREVIEW_CHARS = 200
# The turns that one call of ``list_turns`` reads. A call with no match then
# takes about 10 ms for turns of a normal size (design-machine section 18.9).
SCAN_TURNS = 500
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
        "inbox": None if item is None else item.inbox,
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
        "removed": item is not None and item.removed,
        "text": _preview(item),
        "ha_calls": records.ha_calls,
        "errors": records.errors + int(item is not None and _failed(item)),
        "spans": max(0, int(row["spans"])),
        "reported_errors": int(span_errors),
        "dropped": int(row["dropped"]),
    }


def _failed(item: inbox_rows.Item) -> bool:
    by_operator = item.data.get("ended_by") in ("cancel", inbox_rows.REMOVED)
    return item.state in ("failed", "expired") and not by_operator


_ERROR = (
    "((i.state IN ('failed', 'expired')"  # noqa: S608 - fixed text
    " AND COALESCE(json_extract(i.data, '$.ended_by'), '') NOT IN"
    f" ('cancel', '{inbox_rows.REMOVED}'))"
    " OR EXISTS (SELECT 1 FROM machine_spans s WHERE s.trace = t.id"
    " AND s.status = 'error')"
    " OR EXISTS (SELECT 1 FROM provider_calls p WHERE p.agent_id = t.agent_id"
    " AND p.trace_id = t.trace_id AND p.status = 'error')"
    " OR EXISTS (SELECT 1 FROM tool_audit a WHERE a.agent_id = t.agent_id"
    " AND a.trace_id = t.trace_id AND a.status IN ('error', 'denied')))"
)
_TYPES = {
    "message": "i.kind IN ('message', 'answer', 'peer', 'room', 'room_news')",
    "trigger": (
        "(i.kind IN ('trigger', 'invocation', 'event') AND i.cause != 'schedule')"
    ),
    "schedule": "i.cause = 'schedule'",
    "error": _ERROR,
}
# The parts of a turn that the search reads. The text of the operator and the
# agent, the data of a trigger, the app records, the name of the spans, and the
# status text of the spans with an error. Not the attributes of the spans: they
# can hold 256 MiB.
_SEARCHED = (
    "i.cause_text LIKE :text ESCAPE '\\'",
    "json_extract(i.data, '$.text') LIKE :text ESCAPE '\\'",
    "json_extract(i.data, '$.choice.label') LIKE :text ESCAPE '\\'",
    "json_extract(i.data, '$.trigger') LIKE :json ESCAPE '\\'",
    "json_extract(i.data, '$.data') LIKE :json ESCAPE '\\'",
    "EXISTS (SELECT 1 FROM machine_messages m JOIN code_chat_posts c"
    " ON c.id = m.id WHERE m.agent_id = t.agent_id AND m.trace_id = t.trace_id"
    " AND (c.text LIKE :text ESCAPE '\\' OR m.title LIKE :text ESCAPE '\\'))",
    # The index of the spans holds the name. A status text is for an error, so
    # the search reads only the rows of those spans: a span row is large.
    "EXISTS (SELECT 1 FROM machine_spans s INDEXED BY machine_spans_search"
    " WHERE s.trace = t.id AND s.name LIKE :text ESCAPE '\\')",
    "EXISTS (SELECT 1 FROM machine_spans s WHERE s.trace = t.id"
    " AND s.status = 'error' AND s.status_message LIKE :text ESCAPE '\\')",
    "EXISTS (SELECT 1 FROM tool_audit a WHERE a.agent_id = t.agent_id"
    " AND a.trace_id = t.trace_id AND (a.tool LIKE :text ESCAPE '\\'"
    " OR a.request LIKE :ascii ESCAPE '\\' OR a.reason LIKE :text ESCAPE '\\'"
    " OR a.error LIKE :text ESCAPE '\\'))",
    "EXISTS (SELECT 1 FROM provider_calls p WHERE p.agent_id = t.agent_id"
    " AND p.trace_id = t.trace_id AND (p.model LIKE :text ESCAPE '\\'"
    " OR p.error LIKE :text ESCAPE '\\'))",
)
_SEARCH = f"(t.trace_id = :trace OR {' OR '.join(_SEARCHED)})"


def _pattern(text: str) -> str:
    """The ``LIKE`` pattern of a text: each character stands for itself."""
    for char in "\\%_":
        text = text.replace(char, f"\\{char}")
    return f"%{text}%"


def _search_values(query: str) -> dict[str, str]:
    """The values of ``_SEARCH``. A column of JSON text holds ``"`` as
    ``\\"``, and the audit log also holds ``ö`` as ``\\u00f6``: the search
    writes the query in the same way."""
    return {
        "trace": query.lower(),
        "text": _pattern(query),
        "json": _pattern(json.dumps(query, ensure_ascii=False)[1:-1]),
        "ascii": _pattern(json.dumps(query)[1:-1]),
    }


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
    # The turns that one call reads, at most ``SCAN_TURNS``.
    scan: int | None = None


def list_turns(
    conn: sqlite3.Connection, agent_id: str, filters: TurnFilter
) -> dict[str, Any]:
    """One page of the turns of the agent, newest first. One call reads at
    most ``filters.scan`` turns: a search with few matches would hold the
    database thread for long. ``next_cursor`` is then the last turn that the
    call read, and the page is not full. A caller goes on from it."""
    scope = ["agent_id = :agent"]
    values: dict[str, Any] = {"agent": agent_id, "scan": filters.scan or SCAN_TURNS}
    if filters.since is not None:
        scope.append("first_at >= :since")
        values["since"] = filters.since
    if filters.until is not None:
        scope.append("first_at < :until")
        values["until"] = filters.until
    if filters.before is not None:
        scope.append("(first_at, id) < (:at, :row)")
        values["at"], values["row"] = filters.before
    read = (
        f"FROM machine_traces WHERE {' AND '.join(scope)}"
        " ORDER BY first_at DESC, id DESC LIMIT"
    )
    where = ["1 = 1"]
    if filters.type is not None:
        where.append(_TYPES[filters.type])
    if filters.query:
        where.append(_SEARCH)
        values |= _search_values(filters.query)
    rows = conn.execute(
        f"SELECT t.* FROM (SELECT * {read} :scan) t LEFT JOIN machine_inbox i"  # noqa: S608 - fixed clauses
        " ON i.id = t.item_id AND i.agent_id = t.agent_id"
        f" WHERE {' AND '.join(where)} ORDER BY t.first_at DESC, t.id DESC"
        " LIMIT :limit",
        values | {"limit": filters.limit + 1},
    ).fetchall()
    last: sqlite3.Row | None
    if len(rows) > filters.limit:
        rows = rows[: filters.limit]
        last = rows[-1]
    else:
        last = conn.execute(
            f"SELECT first_at, id {read} 1 OFFSET :scan - 1", values
        ).fetchone()
    records = records_of(conn, agent_id, [r["trace_id"] for r in rows])
    cursor = None
    if last is not None:
        # ``Z`` in place of ``+00:00``: a query string reads ``+`` as a space.
        at = str(last["first_at"]).removesuffix("+00:00")
        cursor = f"{at}Z~{last['id']}"
    return {
        "turns": [_turn_entry(conn, r, agent_id, records[r["trace_id"]]) for r in rows],
        "next_cursor": cursor,
    }


def count_turns(
    conn: sqlite3.Connection, agent_id: str, filters: TurnFilter, before: str, row: int
) -> int:
    """The turns before the turn ``before`` (its time) with the row ID
    ``row``, with no filter but ``since``. It reads the index only."""
    found = conn.execute(
        "SELECT COUNT(*) FROM machine_traces WHERE agent_id = ?"
        " AND first_at >= ? AND (first_at, id) < (?, ?)",
        (agent_id, filters.since or "", before, row),
    ).fetchone()
    return int(found[0])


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
    conn: sqlite3.Connection, agent_id: str, since: str, until: str | None = None
) -> list[dict[str, Any]]:
    """The app records without a trace for each hour (UTC), newest first:
    the group "outside a turn" of section 13. ``since`` and ``until`` are UTC
    text; ``until`` is exclusive."""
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
        " AND datetime(started_at) >= datetime(?)"
        " AND (? IS NULL OR datetime(started_at) < datetime(?)) GROUP BY hour",
        (agent_id, since, since, until, until),
    ):
        one = entry(row["hour"])
        one["model_calls"] = int(row["n"])
        one["cost_usd"] = float(from_pusd(int(row["cost"] or 0)))
    for row in conn.execute(
        "SELECT strftime('%Y-%m-%dT%H:00:00Z', created_at) AS hour, COUNT(*) AS n"
        " FROM tool_audit WHERE agent_id = ? AND trace_id IS NULL"
        " AND created_at >= ? AND (? IS NULL OR created_at < ?) GROUP BY hour",
        (agent_id, since, until, until),
    ):
        entry(row["hour"])["ha_calls"] = int(row["n"])
    return sorted(hours.values(), key=lambda h: h["hour"], reverse=True)


# ------------------------------------------------------- one hour outside

# The rows of one page of an hour outside a turn.
OUTSIDE_PAGE = 50
MAX_OUTSIDE_PAGE = 200
# The characters of a target of an HA call group. The agent chooses the
# request, so the target can be long: the database cuts it before the groups.
TARGET_CHARS = 200
_HOUR = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z")
# The target of an HA call: the entities or the path of its request, not the
# whole request. A history request also holds its times, so each call would
# be a group of its own. A service call adds its service.
_TARGET = (
    # Large legacy rows and approved notes need no JSON walk here.
    "CASE WHEN octet_length(request) > 4096 THEN '' WHEN NOT"
    " json_valid(request) THEN ''"
    " WHEN tool = 'ha.call_service' THEN"
    " COALESCE(json_extract(request, '$.domain'), '') || '.'"
    " || COALESCE(json_extract(request, '$.service'), '')"
    " || COALESCE(' ' || CAST(COALESCE(json_extract(request, '$.target'),"
    " json_extract(request, '$.data.entity_id')) AS TEXT), '')"
    " ELSE CAST(COALESCE(json_extract(request, '$.entity_id'),"
    " json_extract(request, '$.entity_ids'),"
    " json_extract(request, '$.statistic_ids'),"
    " json_extract(request, '$.path'), json_extract(request, '$.list'),"
    " json_extract(request, '$.subscribe'), json_extract(request, '$.type'), '')"
    " AS TEXT) END"
)


@dataclass(frozen=True, slots=True)
class Hour:
    """One UTC hour: its key and its bounds as stored text."""

    key: str
    start: str
    end: str


def hour_of(key: str) -> Hour | None:
    """The hour of a key ``YYYY-MM-DDTHH:00:00Z``, or ``None``. The bounds
    have no fraction of a second: a stored time without a fraction must not
    sort before its own second."""
    if not _HOUR.fullmatch(key):
        return None
    try:
        start = datetime.fromisoformat(key)
    except ValueError:
        return None
    end = start + timedelta(hours=1)
    return Hour(key, start.isoformat(), end.isoformat())


def _hour_calls(agent_id: str, hour: Hour) -> tuple[str, tuple[Any, ...]]:
    """The clause and the values of the untraced model calls of an hour.
    ``started_at`` is local text, so the clause reads it as a time, and
    ``budget_day`` (a local date) lets the index help."""
    return (
        "agent_id = ? AND trace_id IS NULL"
        " AND budget_day >= date(?, '-1 day') AND budget_day <= date(?, '+1 day')"
        " AND datetime(started_at) >= datetime(?)"
        " AND datetime(started_at) < datetime(?)",
        (agent_id, hour.start, hour.start, hour.start, hour.end),
    )


def outside_model_calls(
    conn: sqlite3.Connection, agent_id: str, hour: Hour, after: int, limit: int
) -> dict[str, Any]:
    """One page of the model calls without a trace in ``hour``, oldest
    first, after the row ID ``after``. The records have the form of the
    records of a trace."""
    where, args = _hour_calls(agent_id, hour)
    total = conn.execute(
        f"SELECT COUNT(*), SUM(cost_pusd) FROM provider_calls WHERE {where}",  # noqa: S608 - fixed clause
        args,
    ).fetchone()
    rows = conn.execute(
        f"SELECT * FROM provider_calls WHERE {where} AND id > ?"  # noqa: S608 - fixed clause
        " ORDER BY id LIMIT ?",
        (*args, after, limit + 1),
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "hour": hour.key,
        "model_calls": int(total[0]),
        "cost_usd": float(from_pusd(int(total[1] or 0))),
        "records": [model_call_json(r) for r in rows],
        "next_after": int(rows[-1]["id"]) if more and rows else None,
    }


def outside_ha_calls(
    conn: sqlite3.Connection, agent_id: str, hour: Hour, offset: int, limit: int
) -> dict[str, Any]:
    """One page of the HA calls without a trace in ``hour``, in groups of
    tool and target, the largest group first. The database counts the
    rows: no answer holds the rows themselves."""
    where = "agent_id = ? AND created_at >= ? AND created_at < ? AND trace_id IS NULL"
    args = (agent_id, hour.start, hour.end)
    total = conn.execute(
        f"SELECT COUNT(*) FROM tool_audit WHERE {where}",  # noqa: S608 - fixed clause
        args,
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT tool, target, COUNT(*) AS n,"  # noqa: S608 - fixed clauses
        " SUM(status IN ('error', 'denied')) AS errors, MIN(created_at) AS first,"
        " MAX(COALESCE(finished_at, created_at)) AS last FROM"
        " (SELECT tool, status, created_at, finished_at,"
        f" substr({_TARGET}, 1, {TARGET_CHARS}) AS target"
        f" FROM tool_audit WHERE {where})"
        " GROUP BY tool, target ORDER BY n DESC, tool, target LIMIT ? OFFSET ?",
        (*args, limit + 1, offset),
    ).fetchall()
    more = len(rows) > limit
    groups = [
        {
            "tool": r["tool"],
            "target": str(r["target"]),
            "count": int(r["n"]),
            "errors": int(r["errors"] or 0),
            "first_at": _utc(r["first"]),
            "last_at": _utc(r["last"]),
        }
        for r in rows[:limit]
    ]
    return {
        "hour": hour.key,
        "ha_calls": int(total),
        "groups": groups,
        "next_offset": offset + limit if more else None,
    }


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
        "removed": item is not None and item.removed,
        "text": _preview(item),
        "ha_calls": records.ha_calls,
        "errors": records.errors + int(item is not None and _failed(item)),
        "spans": 0,
        "reported_errors": 0,
        "dropped": 0,
    }


# ------------------------------------------------------------ one trace


@dataclass(slots=True)
class Node:
    """A span in the tree. ``text`` is its JSON object without the children
    and without the last bracket."""

    span_id: str
    parent: str | None
    text: bytes
    children: list[Node] = field(default_factory=list)


def _bytes(value: Any) -> bytes:
    text = json_text.dumps(value, ensure_ascii=False, default=str)
    return text.encode("utf-8", "replace")


def _node(head: dict[str, Any], data: bytes) -> Node:
    """A node of the fields ``head`` and the stored JSON object ``data``."""
    text = b"%b,%b" % (_bytes(head)[:-1], data[1:-1])
    return Node(head["span_id"], head["parent_span_id"], text)


def _span(row: sqlite3.Row) -> Node:
    return _node(
        {
            "span_id": row["span_id"],
            "parent_span_id": row["parent_span_id"],
            "name": row["name"],
            "type": row["type"],
            "kind": row["kind"],
            "start": time_text(row["start_ns"]),
            "end": time_text(row["end_ns"]),
            "status": {"code": row["status"], "message": row["status_message"]},
            "resource": row["resource"],
            "scope": row["scope"],
            "reported": True,
        },
        row["data"],
    )


def _item_span(item: inbox_rows.Item) -> Node:
    """The app span of an inbox item (section 5.11.4): from its creation to
    its end. The inbox row is its only store."""
    status = "unset"
    if item.state in inbox_rows.ENDED:
        status = "error" if _failed(item) else "ok"
    head = {
        "span_id": item.span_id,
        "parent_span_id": None,
        "name": f"hagent.inbox_item {item.id}",
        "type": "inbox_item",
        "kind": "internal",
        "start": item.created_at,
        "end": item.ended_at,
        "status": {"code": status, "message": ""},
        "resource": None,
        "scope": None,
        "reported": False,
    }
    attributes = {
        "hagent.inbox_item": item.id,
        "hagent.inbox_item.kind": item.kind,
        "hagent.inbox_item.cause": item.cause,
        "hagent.inbox_item.cause_text": item.cause_text,
        "hagent.inbox_item.state": item.state,
        "hagent.inbox_item.attempt": item.attempt,
    }
    return _node(head, _bytes({"attributes": attributes, "events": [], "links": []}))


def build_tree(spans: Sequence[Node]) -> list[Node]:
    """The spans as a tree, in their order. A span whose parent is not in
    ``spans`` is a root. The agent chooses the parent IDs, so they can make
    a circle: the first span of a circle is a root too."""
    known = {s.span_id for s in spans}
    children: dict[str, list[Node]] = {}
    starts: list[Node] = []
    for span in spans:
        if span.parent is None or span.parent not in known:
            starts.append(span)
        else:
            children.setdefault(span.parent, []).append(span)
    roots: list[Node] = []
    seen: set[str] = set()
    for start in (*starts, *spans):
        if start.span_id in seen:
            continue
        seen.add(start.span_id)
        roots.append(start)
        # Each entry: a span, the list for its children, and their depth.
        todo = [(start, start.children, 1)]
        for span, place, depth in todo:
            for child in children.get(span.span_id, ()):
                if child.span_id in seen:
                    continue
                seen.add(child.span_id)
                place.append(child)
                deeper = depth + 1 < MAX_DEPTH
                todo.append(
                    (
                        child,
                        child.children if deeper else place,
                        depth + 1 if deeper else depth,
                    )
                )
    return roots


def _spans(conn: sqlite3.Connection, trace: int) -> tuple[list[Node], list[int]]:
    """The first spans of a trace up to the limits of one answer, and their
    row IDs."""
    ids: list[int] = []
    size = 0
    for row in conn.execute(
        "SELECT id, bytes FROM machine_spans WHERE trace = ?"
        " ORDER BY start_ns, id LIMIT ?",
        (trace, MAX_SPANS),
    ):
        size += int(row["bytes"])
        if size > MAX_SPAN_BYTES:
            break
        ids.append(int(row["id"]))
    nodes = [
        _span(row)
        for row in conn.execute(
            "SELECT span_id, parent_span_id, name, type, kind, status,"
            " status_message, start_ns, end_ns, resource, scope,"
            " CAST(data AS BLOB) AS data FROM machine_spans"
            " WHERE id IN (SELECT value FROM json_each(?)) ORDER BY start_ns, id",
            (json.dumps(ids),),
        )
    ]
    return nodes, ids


def _contents(
    conn: sqlite3.Connection, spans: list[int]
) -> tuple[dict[str, bytes], list[str]]:
    """The JSON text of the model messages and the sources of ``spans`` by
    address, and the addresses past the size of one answer. The limit of the
    spans also limits their references."""
    found: dict[str, bytes] = {}
    omitted: list[str] = []
    size = 0
    for row in conn.execute(
        "SELECT id, address, bytes FROM machine_model_messages WHERE id IN"
        " (SELECT message FROM machine_span_refs WHERE span IN"
        " (SELECT value FROM json_each(?))) ORDER BY id",
        (json.dumps(spans),),
    ):
        if size + int(row["bytes"]) > MAX_MESSAGE_BYTES:
            omitted.append(row["address"])
            continue
        size += int(row["bytes"])
        found[row["address"]] = conn.execute(
            "SELECT CAST(content AS BLOB) FROM machine_model_messages WHERE id = ?",
            (row["id"],),
        ).fetchone()[0]
    return found, omitted


def _ha_calls(
    conn: sqlite3.Connection, args: tuple[str, str, int]
) -> Iterator[tuple[str, bytes]]:
    """The time and the JSON text of each HA call. The agent chooses the size
    of a request: the requests past the limit of one answer stay out."""
    size = 0
    for r in conn.execute(
        "SELECT id, span_id, created_at, finished_at, tool, decision, reason_code,"
        " reason, status, error, length(CAST(request AS BLOB)) AS size"
        " FROM tool_audit WHERE agent_id = ? AND trace_id = ? ORDER BY id LIMIT ?",
        args,
    ):
        fits = size + int(r["size"]) <= MAX_REQUEST_BYTES
        request = b"null"
        if fits:
            size += int(r["size"])
            request = conn.execute(
                "SELECT CAST(request AS BLOB) FROM tool_audit WHERE id = ?", (r["id"],)
            ).fetchone()[0]
        head = {
            "type": "ha_call",
            "id": r["id"],
            "span_id": r["span_id"],
            "at": _utc(r["created_at"]),
            "ended_at": _utc(r["finished_at"]),
            "tool": r["tool"],
            "decision": r["decision"],
            "reason_code": r["reason_code"],
            "reason": r["reason"],
            "status": r["status"],
            "error": r["error"],
            "request_omitted": not fits,
        }
        yield head["at"] or "", b'%b,"request":%b}' % (_bytes(head)[:-1], request)


def model_call_json(r: sqlite3.Row) -> dict[str, Any]:
    """The record of one model call (``provider_calls`` row)."""
    return {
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


def _records(conn: sqlite3.Connection, agent_id: str, trace_id: str) -> list[bytes]:
    """The JSON text of each app record of a trace, oldest first."""
    args = (agent_id, trace_id, MAX_RECORDS)
    out: list[dict[str, Any]] = [
        model_call_json(r)
        for r in conn.execute(
            "SELECT * FROM provider_calls WHERE agent_id = ? AND trace_id = ?"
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
    texts = [(r["at"] or "", _bytes(r)) for r in out]
    texts += _ha_calls(conn, args)
    texts.sort(key=lambda r: r[0])
    return [text for _, text in texts]


@dataclass(slots=True)
class Trace:
    """What one answer of the trace route needs from the database. The bytes
    are JSON text."""

    trace_id: str
    agent_id: str
    turn: dict[str, Any]
    spans: list[Node]
    spans_omitted: int
    contents: dict[str, bytes]
    omitted: list[str]
    records: list[bytes]


def read_trace(conn: sqlite3.Connection, agent_id: str, trace_id: str) -> Trace | None:
    """The spans of a trace, with the model messages, the sources and the
    app records, or ``None``."""
    turn = get_turn(conn, agent_id, trace_id)
    if turn is None:
        return None
    row = conn.execute(
        "SELECT id FROM machine_traces WHERE agent_id = ? AND trace_id = ?",
        (agent_id, trace_id),
    ).fetchone()
    spans: list[Node] = []
    ids: list[int] = []
    if row is not None:
        spans, ids = _spans(conn, int(row["id"]))
    contents, omitted = _contents(conn, ids)
    item = _item(conn, agent_id, trace_id)
    if item is not None and item.trace_id == trace_id:
        spans.insert(0, _item_span(item))
    return Trace(
        trace_id=trace_id,
        agent_id=agent_id,
        turn=turn,
        spans=spans,
        spans_omitted=max(0, turn["spans"] - len(ids)),
        contents=contents,
        omitted=omitted,
        records=_records(conn, agent_id, trace_id),
    )


def _tree(nodes: Iterable[Node]) -> Iterator[bytes]:
    """The JSON array of the nodes. ``MAX_DEPTH`` limits the recursion."""
    yield b"["
    for n, node in enumerate(nodes):
        yield b"," if n else b""
        yield node.text
        yield b',"children":'
        yield from _tree(node.children)
        yield b"}"
    yield b"]"


def _map(entries: Iterable[tuple[str, bytes]]) -> Iterator[bytes]:
    """The JSON object of JSON texts by address."""
    yield b"{"
    for n, (address, text) in enumerate(entries):
        yield b'%b"%b":' % (b"," if n else b"", address.encode())
        yield text
    yield b"}"


def trace_pieces(trace: Trace) -> Iterator[bytes]:
    """The answer of the trace route as pieces of JSON text. No string of
    the JSON is in two pieces, so a filter can read each piece alone."""
    turn = trace.turn
    head = {
        "trace_id": trace.trace_id,
        "agent_id": trace.agent_id,
        "turn": turn,
        "span_count": turn["spans"],
        "spans_omitted": trace.spans_omitted,
        "messages_omitted": trace.omitted,
        "dropped": turn["dropped"],
    }
    yield _bytes(head)[:-1]
    yield b',"spans":'
    yield from _tree(build_tree(trace.spans))
    sources = [e for e in trace.contents.items() if e[0].startswith(SOURCE_PREFIX)]
    messages = [e for e in trace.contents.items() if e[0].startswith(MESSAGE_PREFIX)]
    yield b',"sources":'
    yield from _map(sources)
    yield b',"messages":'
    yield from _map(messages)
    yield b',"records":['
    for n, record in enumerate(trace.records):
        yield b"," if n else b""
        yield record
    yield b"]}"
