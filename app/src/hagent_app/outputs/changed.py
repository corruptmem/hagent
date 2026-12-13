"""The HA entities that an agent changed (TASK-245).

The /outputs panel shows the managed outputs of an agent. This module adds
the other HA writes of the agent: the entities that its service calls
changed, or would change.

Terms:

- **Change row**: a permitted row of ``tool_audit`` of the agent that is
  an **HA action** (``inspection.queries.HaActions``): a call of
  ``ha.call_service`` or ``ha.admin_change`` that is not a read.
  ``output.set`` is not in the set: the panel shows the outputs already.
  A row of status ``dry_run`` counts only when the shadow log holds its
  audit ID (a would-be write of shadow mode). A test invocation also
  gives ``dry_run``: such a row does not count.
- **Record write**: a value of the testing output of a code-agent runner
  (design-machine 20.6). The runner writes each service call of a
  repository with ``testing = true`` as one value of the output
  ``<prefix><testing_output>``, and does not send the call to HA. The app
  does not know the prefix or the output name. So it finds a record
  output by the attributes of its newest write: ``domain``, ``service``
  and ``seq``. The parser skips a value with another shape and counts it.
- **Target**: what a call acts on, as one key text:
  - an entity ID, for example ``light.kitchen``;
  - ``all`` for the target ``all``;
  - ``area:<id>``, ``device:<id>``, ``floor:<id>`` or ``label:<id>`` for
    a target that the scope check did not resolve (the admin path keeps
    the target as given);
  - ``service:<domain>.<service>`` for a call without a target;
  - ``command:<type>`` for an admin command without an ``entity_id``.

  The scope check writes the resolved entity IDs into the target of each
  call that is not on the admin path. So a target of an area becomes its
  entities here. Without a target, the ``entity_id`` of the service data
  counts.
- **Would change**: a call that reached no HA entity: a record write, or
  a change row of a shadow write.

Bounds: the list reads at most ``MAX_SCAN`` change rows and record
writes in the window, newest first. Past that bound, the response has
``truncated: true``. ``output_writes`` keeps at most 2000 rows for each
output, so the record history of an output is at most that long.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from hagent_app.outputs import history, store

# The tools of a change row: ``inspection.api.HA_ACTION_TOOLS``. The tools
# package imports this package, so this module names them literally; a
# test checks that both sets are the same. The SQL of the partial index
# ``tool_audit_ha_change`` (migration 20261213202306) names the same tools,
# and a query must name them literally so that SQLite can use the index.
CHANGE_TOOLS: frozenset[str] = frozenset({"ha.admin_change", "ha.call_service"})
# The data-only services (``tools.scope.READ_ALLOWLIST``; a test checks it).
# A call of one of them with ``return_response`` is a read
# (``inspection.queries.HaActions``).
READ_SERVICES: frozenset[str] = frozenset(
    {
        "calendar.get_events",
        "schedule.get_schedule",
        "todo.get_items",
        "weather.get_forecasts",
    }
)
_INDEXED = (
    "agent_id = ? AND tool IN ('ha.admin_change', 'ha.call_service')"
    " AND decision = 'allowed' AND level != 'read'"
)
# The read rule of ``HaActions`` for a permitted call: a response call of
# a data-only service is a read.
_NOT_READ = (
    "NOT (tool = 'ha.call_service'"
    " AND json_extract(request, '$.return_response') = 1"
    " AND json_extract(request, '$.domain') || '.'"
    " || json_extract(request, '$.service') IN ({marks}))"
)
_SHADOW = (
    "EXISTS (SELECT 1 FROM code_shadow_writes AS w"
    " WHERE w.invocation_id = tool_audit.invocation_id"
    " AND w.audit_id = tool_audit.id)"
)
_AUDIT_COLUMNS = (
    "id, created_at, finished_at, tool, request, status, error, context_id,"
    " invocation_id, origin, machine"
)

DEFAULT_DAYS = 7
MAX_DAYS = 90
MAX_SCAN = 20_000
DEFAULT_PAGE = 100
MAX_PAGE = 500
_BATCH = 200
SUMMARY_CHARS = 160
MAX_TARGET = 255
# The summary of a record write whose data the runner cut: the cut text is
# not valid JSON, and the UI shows no raw JSON.
CUT_DATA = "data too long; the runner cut it"
# The attributes that mark a record write of the runner (design-machine 20.6).
RECORD_MARKS = ("domain", "service", "seq")

type Source = Literal["audit", "testing"]
SOURCES: frozenset[str] = frozenset({"audit", "testing"})
_TARGET_KINDS = {
    "area_id": "area",
    "device_id": "device",
    "floor_id": "floor",
    "label_id": "label",
}


@dataclass(frozen=True, slots=True)
class Call:
    """One call to one or more targets, from either source."""

    id: int
    source: Source
    at: str
    service: str
    targets: tuple[str, ...]
    data: Any
    status: str
    would_change: bool
    error: str | None = None
    context_id: str | None = None
    invocation_id: str | None = None
    origin: str | None = None
    truncated: bool = False

    def public(self) -> dict[str, Any]:
        """The JSON form of one history entry."""
        return {
            "id": self.id,
            "source": self.source,
            "at": self.at,
            "service": self.service,
            "summary": data_summary(self.data),
            "status": self.status,
            "would_change": self.would_change,
            "error": self.error,
            "context_id": self.context_id,
            "invocation_id": self.invocation_id,
            "origin": self.origin,
            "targets": list(self.targets),
            "truncated": self.truncated,
        }


# ------------------------------------------------------------------ targets


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str) and v]
    return []


def call_targets(tool: str, request: Any) -> tuple[str, ...]:
    """The target keys of one call (see the module text)."""
    if not isinstance(request, Mapping):
        return ()
    if tool == "ha.admin_change":
        entities = _texts(request.get("entity_id"))
        if entities:
            return tuple(dict.fromkeys(entities))
        return (f"command:{request.get('type')}",)
    found: list[str] = []
    target = request.get("target")
    if isinstance(target, Mapping):
        found.extend(_texts(target.get("entity_id")))
        for key, kind in _TARGET_KINDS.items():
            found.extend(f"{kind}:{v}" for v in _texts(target.get(key)))
    data = request.get("data")
    if not found and isinstance(data, Mapping):
        found.extend(_texts(data.get("entity_id")))
    if not found:
        found.append(f"service:{request.get('domain')}.{request.get('service')}")
    return tuple(dict.fromkeys(found))


def target_kind(target: str) -> str:
    """``entity``, ``all``, or the prefix of the key (``area`` and so on)."""
    if target == "all":
        return "all"
    prefix, sep, _rest = target.partition(":")
    return prefix if sep else "entity"


def _service(tool: str, request: Any) -> str:
    if not isinstance(request, Mapping):
        return tool
    if tool == "ha.admin_change":
        return str(request.get("type"))
    return f"{request.get('domain')}.{request.get('service')}"


def _value_text(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None:
        return "none"
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, (list, tuple)) and all(
        isinstance(v, (int, float, str)) for v in value
    ):
        return "/".join(str(v) for v in value[:6]) + ("/…" if len(value) > 6 else "")  # noqa: PLR2004
    return "…"


def data_summary(data: Any, limit: int = SUMMARY_CHARS) -> str:
    """A short text of the service data, for example ``brightness 40,
    transition 2``. It leaves out ``entity_id``. Nested values show as
    ``…``."""
    if isinstance(data, str):
        text = data
    elif isinstance(data, Mapping):
        text = ", ".join(
            f"{k} {_value_text(v)}" for k, v in data.items() if k != "entity_id"
        )
    else:
        text = ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ------------------------------------------------------------- change rows


def _audit_call(row: sqlite3.Row) -> Call:
    request = json.loads(row["request"])
    tool = row["tool"]
    shadow = bool(row["shadow"])
    data = request.get("data") if isinstance(request, Mapping) else None
    if tool == "ha.admin_change" and isinstance(request, Mapping):
        data = {k: v for k, v in request.items() if k != "type"}
    origin = "machine" if row["machine"] else row["origin"]
    return Call(
        id=int(row["id"]),
        source="audit",
        at=row["created_at"],
        service=_service(tool, request),
        targets=call_targets(tool, request),
        data=data,
        status=row["status"],
        would_change=shadow,
        error=row["error"],
        context_id=row["context_id"],
        invocation_id=row["invocation_id"],
        origin=origin,
    )


def _audit_sql(extra: str = "") -> tuple[str, list[Any]]:
    services = sorted(READ_SERVICES)
    clause = _NOT_READ.format(marks=", ".join("?" for _ in services))
    args: list[Any] = list(services)
    sql = (
        f"SELECT {_AUDIT_COLUMNS}, {_SHADOW} AS shadow FROM tool_audit"  # noqa: S608
        f" WHERE {_INDEXED} AND {clause}"
        f" AND (status != 'dry_run' OR {_SHADOW}){extra}"
    )
    return sql, args


def audit_calls(
    conn: sqlite3.Connection, agent_id: str, since: str, limit: int = MAX_SCAN
) -> list[Call]:
    """The change rows of the agent since ``since``, newest first."""
    sql, args = _audit_sql(" AND created_at >= ? ORDER BY created_at DESC, id DESC")
    sql += " LIMIT ?"
    rows = conn.execute(sql, [agent_id, *args, since, limit])
    return [_audit_call(r) for r in rows]


# ------------------------------------------------------------ record writes


def record_keys(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    """The outputs of the agent whose newest write has the record marks."""
    keys = []
    for row in store.list_for(conn, agent_id):
        newest = history.page(conn, agent_id, row.key, limit=1)
        if newest and all(m in newest[0].attributes for m in RECORD_MARKS):
            keys.append(row.key)
    return keys


def _json_text(value: Any) -> tuple[Any, bool]:
    """The parsed JSON text, and whether it parsed."""
    if isinstance(value, Mapping):
        return value, True
    if not isinstance(value, str):
        return None, False
    try:
        return json.loads(value), True
    except ValueError:
        return None, False


def parse_record(write: history.Write) -> Call | None:
    """The call of one record write, or ``None`` for an unknown shape.

    A cut ``target`` (``truncated``) does not parse. Then the entity IDs
    come from the state: ``<domain>.<service>`` and then the IDs, joined
    with commas. A cut last ID (it ends with ``…``) is left out. A cut
    ``data`` shows as ``CUT_DATA``, never as the cut JSON text.
    """
    attrs = write.attributes
    domain, service = attrs.get("domain"), attrs.get("service")
    if not (isinstance(domain, str) and domain and isinstance(service, str)):
        return None
    if not service:
        return None
    target, target_ok = _json_text(attrs.get("target"))
    data, data_ok = _json_text(attrs.get("data"))
    if not data_ok:
        data = CUT_DATA if attrs.get("data") else None
    if not target_ok or not isinstance(target, Mapping):
        target = {}
        state = write.value if isinstance(write.value, str) else ""
        _name, _sep, ids = state.partition(" ")
        entities = [e for e in ids.split(",") if e and not e.endswith("…")]
        if entities:
            target = {"entity_id": entities}
    request = {
        "domain": domain,
        "service": service,
        "target": target,
        "data": data if isinstance(data, Mapping) else {},
    }
    at = attrs.get("at")
    invocation = attrs.get("invocation_id")
    return Call(
        id=write.id,
        source="testing",
        at=at if isinstance(at, str) and at else write.written_at,
        service=f"{domain}.{service}",
        targets=call_targets("ha.call_service", request),
        data=data,
        status="recorded",
        would_change=True,
        invocation_id=invocation if isinstance(invocation, str) else None,
        truncated=bool(attrs.get("truncated")) or not (target_ok and data_ok),
    )


def record_calls(
    conn: sqlite3.Connection, agent_id: str, since: str, limit: int = MAX_SCAN
) -> tuple[list[Call], int, bool]:
    """The record writes of the agent since ``since``, newest first; the
    count of skipped values; and whether the bound cut the list."""
    calls: list[Call] = []
    skipped = 0
    cut = False
    for key in record_keys(conn, agent_id):
        rows = conn.execute(
            "SELECT id FROM output_writes WHERE agent_id = ? AND key = ?"
            " AND written_at >= ? ORDER BY id DESC LIMIT ?",
            (agent_id, key, since, limit + 1),
        ).fetchall()
        if len(rows) > limit:
            cut = True
        ids = [int(r[0]) for r in rows[:limit]]
        if not ids:
            continue
        writes = history.page(conn, agent_id, key, before=ids[0] + 1, limit=len(ids))
        for write in writes:
            call = parse_record(write)
            if call is None:
                skipped += 1
            else:
                calls.append(call)
    calls.sort(key=lambda c: c.at, reverse=True)
    if len(calls) > limit:
        calls, cut = calls[:limit], True
    return calls, skipped, cut


# -------------------------------------------------------------------- list


def _group(calls: Iterable[Call]) -> list[dict[str, Any]]:
    """One item for each target and source, newest call first."""
    last: dict[tuple[str, str], Call] = {}
    count: dict[tuple[str, str], int] = {}
    would: dict[tuple[str, str], int] = {}
    for call in calls:
        for target in call.targets:
            key = (target, call.source)
            # The calls come newest first, so the first is the last call.
            last.setdefault(key, call)
            count[key] = count.get(key, 0) + 1
            would[key] = would.get(key, 0) + int(call.would_change)
    items = [
        {
            "target": target,
            "kind": target_kind(target),
            "entity_id": target if target_kind(target) == "entity" else None,
            "source": source,
            "last_service": call.service,
            "last_at": call.at,
            "last_status": call.status,
            "last_error": call.error,
            "would_change": call.would_change,
            "count": count[(target, source)],
            "would_change_count": would[(target, source)],
        }
        for (target, source), call in last.items()
    ]
    return sorted(items, key=lambda i: i["last_at"], reverse=True)


def changed(  # noqa: PLR0913 - the window and the page
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    now: datetime,
    days: int = DEFAULT_DAYS,
    limit: int = DEFAULT_PAGE,
    offset: int = 0,
) -> dict[str, Any]:
    """The changed targets of the agent in the window, newest first."""
    since = (now - timedelta(days=days)).isoformat()
    audit = audit_calls(conn, agent_id, since, MAX_SCAN + 1)
    cut = len(audit) > MAX_SCAN
    records, skipped, records_cut = record_calls(conn, agent_id, since)
    items = _group([*audit[:MAX_SCAN], *records])
    page = items[offset : offset + limit]
    more = offset + limit < len(items)
    return {
        "items": page,
        "total": len(items),
        "next_offset": offset + limit if more else None,
        "since": since,
        "days": days,
        "truncated": cut or records_cut,
        "skipped": skipped,
    }


# ----------------------------------------------------------------- history


def _probe(target: str) -> str:
    """The text that the stored request of a call to ``target`` holds."""
    _prefix, sep, rest = target.partition(":")
    if target.startswith("service:"):
        return rest.partition(".")[2] or rest
    return rest if sep else target


def audit_history(
    conn: sqlite3.Connection,
    agent_id: str,
    target: str,
    *,
    before: int | None = None,
    limit: int = DEFAULT_PAGE,
) -> tuple[list[Call], int | None]:
    """The change rows of the agent that name ``target``, newest first,
    below the row ID ``before``; and the ``before`` of the next page."""
    probe = _probe(target)
    sql, args = _audit_sql(" AND id < ? AND instr(request, ?) > 0")
    sql += " ORDER BY id DESC LIMIT ?"
    found: list[Call] = []
    cursor = before if before is not None else 2**62
    scanned = 0
    while len(found) <= limit and scanned < MAX_SCAN:
        rows = conn.execute(sql, [agent_id, *args, cursor, probe, _BATCH]).fetchall()
        if not rows:
            break
        for row in rows:
            scanned += 1
            cursor = int(row["id"])
            call = _audit_call(row)
            if target in call.targets:
                found.append(call)
                if len(found) > limit:
                    break
        if len(rows) < _BATCH:
            break
    if len(found) > limit:
        return found[:limit], found[limit - 1].id
    # The scan bound stops a long search: the next page goes on from there.
    return found, cursor if scanned >= MAX_SCAN else None


def record_history(
    conn: sqlite3.Connection,
    agent_id: str,
    target: str,
    *,
    before: int | None = None,
    limit: int = DEFAULT_PAGE,
) -> tuple[list[Call], int | None]:
    """The record writes of the agent that name ``target``, newest first,
    below the write ID ``before``; and the ``before`` of the next page."""
    found: list[Call] = []
    for key in record_keys(conn, agent_id):
        cursor = before
        while True:
            writes = history.page(
                conn, agent_id, key, before=cursor, limit=history.MAX_PAGE
            )
            for write in writes:
                call = parse_record(write)
                if call is not None and target in call.targets:
                    found.append(call)
            if len(writes) < history.MAX_PAGE or len(found) > limit:
                break
            cursor = writes[-1].id
    found.sort(key=lambda c: c.id, reverse=True)
    if len(found) > limit:
        return found[:limit], found[limit - 1].id
    return found, None
