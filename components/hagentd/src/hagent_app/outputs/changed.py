"""The HA entities that an agent changed (TASK-245).

The /outputs panel shows the managed outputs of an agent. This module adds
the other HA writes of the agent: the entities that its service calls
changed, or would change.

Terms:

- **Change row**: a permitted row of ``tool_audit`` of the agent that is
  an **HA action** (``inspection.queries.HaActions``): a call of
  ``ha.call_service`` or ``ha.admin_change`` that is not a read.
  ``output.set`` is not in the set: the panel shows the outputs already.
  A row of status ``dry_run`` does not count: only the removed code and
  pipeline harnesses wrote such rows.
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
- **Would change**: a call that reached no HA entity: a record write.

Bounds: the list reads at most ``MAX_SCAN`` change rows and
``MAX_SCAN`` record writes across all outputs in the window, newest
first. Past that bound, the response has ``truncated: true``.
``output_writes`` keeps at most 2000 rows for each output, so the record
history of an output is at most that long. The history reads at most
``MAX_SCAN`` change rows for one page, in the order of the partial index.
A target over ``MAX_TARGET`` characters is left out and counts as
skipped: the history route refuses such a target.

Secrets: each summary and error text passes ``scheduler.redact``. The
summary leaves out each data key that names a secret (``SECRET_PARTS``),
for example ``code`` of ``lock.unlock``.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal

from hagent_app.outputs import history, store
from hagent_app.storage import Database

# The tools of a change row: ``inspection.api.HA_ACTION_TOOLS``. The tools
# package imports this package, so this module names them literally; a
# test checks that both sets are the same. The SQL of the partial index
# ``tool_audit_ha_change`` (migration 20261213202306) names the same tools,
# and a query must name them literally so that SQLite can use the index.
CHANGE_TOOLS: frozenset[str] = frozenset({"ha.admin_change", "ha.call_service"})
# The data-only services (``agents.definition.READ_ALLOWLIST``; a test checks it).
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
_AUDIT_COLUMNS = (
    "id, created_at, finished_at, tool, request, status, error, context_id,"
    " invocation_id, origin, machine"
)

DEFAULT_DAYS = 7
MAX_DAYS = 90
MAX_SCAN = 20_000
DEFAULT_PAGE = 100
MAX_PAGE = 500
SUMMARY_CHARS = 160
MAX_TARGET = 255
# The summary of a record write whose data the runner cut: the cut text is
# not valid JSON, and the UI shows no raw JSON.
CUT_DATA = "data too long; the runner cut it"
# The attributes that mark a record write of the runner (design-machine 20.6).
RECORD_MARKS = ("domain", "service", "seq")
# A data key with one of these parts (split at each character that is not a
# letter or a digit) names a secret. The summary leaves it out.
SECRET_PARTS: frozenset[str] = frozenset(
    {
        "apikey",
        "auth",
        "code",
        "credential",
        "credentials",
        "key",
        "passcode",
        "passphrase",
        "passwd",
        "password",
        "pin",
        "secret",
        "token",
    }
)
_KEY_PARTS = re.compile(r"[^a-z0-9]+")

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
    # Targets over MAX_TARGET characters and IDs omitted from the audit sample.
    dropped: int = 0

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
            "error": _error_text(self.error),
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


def bounded_targets(targets: tuple[str, ...]) -> tuple[tuple[str, ...], int]:
    """The targets of at most ``MAX_TARGET`` characters, and the count of
    the longer ones. The history route refuses a longer target."""
    kept = tuple(t for t in targets if len(t) <= MAX_TARGET)
    return kept, len(targets) - len(kept)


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


def secret_key(key: Any) -> bool:
    """True when a data key names a secret, for example ``code``,
    ``pin``, ``access_token`` or ``password``."""
    parts = _KEY_PARTS.split(str(key).lower())
    return any(p in SECRET_PARTS for p in parts)


def data_summary(data: Any, limit: int = SUMMARY_CHARS) -> str:
    """A short text of the service data, for example ``brightness 40,
    transition 2``. It leaves out ``entity_id`` and each key that names a
    secret (``secret_key``). Nested values show as ``…``. The text passes
    ``redact``."""
    if isinstance(data, str):
        text = data
    elif isinstance(data, Mapping):
        text = ", ".join(
            f"{k} {_value_text(v)}"
            for k, v in data.items()
            if k != "entity_id" and not secret_key(k)
        )
    else:
        text = ""
    text = redact_text(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def redact_text(text: str) -> str:
    """``scheduler.redact.redact_text``. The scheduler package imports the
    tools package, and the tools package imports this package. So the
    import waits for the first call."""
    from hagent_app.scheduler.redact import redact_text as run  # noqa: PLC0415

    return run(text)


def _error_text(error: str | None) -> str | None:
    return None if error is None else redact_text(error)


# ------------------------------------------------------------- change rows


def _audit_call(row: sqlite3.Row) -> Call:
    request = json.loads(row["request"])
    tool = row["tool"]
    data = request.get("data") if isinstance(request, Mapping) else None
    if tool == "ha.admin_change" and isinstance(request, Mapping):
        data = {k: v for k, v in request.items() if k != "type"}
    origin = "machine" if row["machine"] else row["origin"]
    targets, dropped = bounded_targets(call_targets(tool, request))
    omitted = 0
    if isinstance(request, dict) and "sha256" in request and "request_bytes" in request:
        total = request.get("target_count")
        if isinstance(total, int):
            omitted = max(0, total - len(targets) - dropped)
    return Call(
        id=int(row["id"]),
        source="audit",
        at=row["created_at"],
        service=_service(tool, request),
        targets=targets,
        dropped=dropped + omitted,
        truncated=omitted > 0,
        data=data,
        status=row["status"],
        would_change=False,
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
        f"SELECT {_AUDIT_COLUMNS} FROM tool_audit"  # noqa: S608
        f" WHERE {_INDEXED} AND {clause}"
        f" AND status != 'dry_run'{extra}"
    )
    return sql, args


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


def _utc(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(UTC)
    except ValueError, OverflowError:
        return None


def record_time(at: Any, written_at: str) -> str:
    """The time of a record write: the attribute ``at`` when it is an ISO
    time that is not after ``written_at``, else ``written_at``. The time
    is in UTC, so that it sorts as text with the times of change rows."""
    written = _utc(written_at)
    moment = _utc(at) if isinstance(at, str) else None
    if moment is None or (written is not None and moment > written):
        moment = written
    return written_at if moment is None else moment.isoformat()


def parse_record(write: history.Write) -> Call | None:
    """The call of one record write, or ``None`` for an unknown shape.

    A cut ``target`` (``truncated``) does not parse. Then the entity IDs
    come from the state: ``<domain>.<service>`` and then the IDs, joined
    with commas. A cut last ID (it ends with ``…``) is left out. A cut
    ``data`` shows as ``CUT_DATA``, never as the cut JSON text. The time
    comes from ``record_time``: the machine writes ``at``, so a text that
    is not a time never reaches the UI.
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
    invocation = attrs.get("invocation_id")
    targets, dropped = bounded_targets(call_targets("ha.call_service", request))
    return Call(
        id=write.id,
        source="testing",
        at=record_time(attrs.get("at"), write.written_at),
        service=f"{domain}.{service}",
        targets=targets,
        dropped=dropped,
        data=data,
        status="recorded",
        would_change=True,
        invocation_id=invocation if isinstance(invocation, str) else None,
        truncated=bool(attrs.get("truncated")) or not (target_ok and data_ok),
    )


def _record_writes(
    conn: sqlite3.Connection, agent_id: str, key: str, before: int | None
) -> Iterable[history.Write]:
    """The writes of one output, newest first, below the ID ``before``, in
    pages of ``history.MAX_PAGE``."""
    cursor = before
    while True:
        writes = history.page(
            conn, agent_id, key, before=cursor, limit=history.MAX_PAGE
        )
        yield from writes
        if len(writes) < history.MAX_PAGE:
            return
        cursor = writes[-1].id


_BATCH = 128


async def record_calls(
    db: Database, agent_id: str, since: str
) -> tuple[list[Call], int, bool]:
    """Read all record outputs with one budget, newest write first."""
    keys = set(await db.run(lambda c: record_keys(c, agent_id)))
    calls: list[Call] = []
    skipped = read = 0
    before = 2**63 - 1
    while keys:
        writes = await db.run(
            partial(history.agent_page, agent_id=agent_id, before=before, limit=_BATCH)
        )
        for write in writes:
            if write.written_at < since:
                return calls, skipped, False
            if write.key not in keys:
                continue
            if read == MAX_SCAN:
                return calls, skipped, True
            read += 1
            call = parse_record(write)
            if call is None:
                skipped += 1
            elif call.at >= since:
                calls.append(call)
        if len(writes) < _BATCH:
            break
        before = writes[-1].id
    return calls, skipped, False


# -------------------------------------------------------------------- list


def _group(calls: Iterable[Call]) -> list[dict[str, Any]]:
    """One item for each target and source, newest call first."""
    calls = sorted(calls, key=lambda c: c.at, reverse=True)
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
            **(
                {"last_target_count": len(call.targets) + call.dropped}
                if call.source == "audit" and call.truncated
                else {}
            ),
            "last_at": call.at,
            "last_status": call.status,
            "last_error": _error_text(call.error),
            "would_change": call.would_change,
            "count": count[(target, source)],
            "would_change_count": would[(target, source)],
        }
        for (target, source), call in last.items()
    ]
    return sorted(items, key=lambda i: i["last_at"], reverse=True)


async def changed(  # noqa: PLR0913 - the window and the page
    db: Database,
    agent_id: str,
    *,
    now: datetime,
    days: int = DEFAULT_DAYS,
    limit: int = DEFAULT_PAGE,
    offset: int = 0,
) -> dict[str, Any]:
    """The changed targets of the agent in the window, newest first."""
    since = (now - timedelta(days=days)).isoformat()

    def fetch(conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return conn.execute(sql, values).fetchall()

    audit: list[Call] = []
    while len(audit) <= MAX_SCAN:
        extra = " AND created_at >= ?"
        cursor: list[Any] = []
        if audit:
            extra += " AND (created_at, id) < (?, ?)"
            cursor = [audit[-1].at, audit[-1].id]
        sql, args = _audit_sql(extra + " ORDER BY created_at DESC, id DESC LIMIT ?")
        values = [
            agent_id,
            *args,
            since,
            *cursor,
            min(_BATCH, MAX_SCAN + 1 - len(audit)),
        ]
        rows = await db.run(fetch)
        audit.extend(_audit_call(r) for r in rows)
        if len(rows) < _BATCH:
            break
    cut = len(audit) > MAX_SCAN
    records, skipped, records_cut = await record_calls(db, agent_id, since)
    kept = [*audit[:MAX_SCAN], *records]
    items = await asyncio.to_thread(_group, kept)
    skipped += sum(c.dropped for c in kept)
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
    """The JSON string that the stored request of a call to ``target``
    holds, with its quotes. The audit log writes the request with
    ``json.dumps`` (ASCII escapes), so the probe uses the same form. The
    quotes stop a match of a longer ID: ``"light.l3"`` is not in
    ``"light.l30"``."""
    _prefix, sep, rest = target.partition(":")
    if target.startswith("service:"):
        rest = rest.partition(".")[2] or rest
    return json.dumps(rest if sep else target)


def _history_sql(cursor: bool) -> str:
    """One statement that reads the change rows of the agent in the order
    of the partial index ``tool_audit_ha_change`` (``created_at``, then the
    row ID), at most ``?`` rows. ``hit`` is 1 for a row that counts and
    whose request holds the probe. So the work of one page has a bound,
    and SQLite sorts nothing."""
    services = ", ".join("?" for _ in READ_SERVICES)
    clause = _NOT_READ.format(marks=services)
    where = _INDEXED
    if cursor:
        where += " AND (created_at, id) < (?, ?)"
    return (
        f"SELECT {_AUDIT_COLUMNS},"  # noqa: S608
        f" ({clause} AND status != 'dry_run'"
        " AND instr(request, ?) > 0) AS hit"
        f" FROM tool_audit WHERE {where}"
        " ORDER BY created_at DESC, id DESC LIMIT ?"
    )


def audit_history(
    conn: sqlite3.Connection,
    agent_id: str,
    target: str,
    *,
    before: int | None = None,
    limit: int = DEFAULT_PAGE,
) -> tuple[list[Call], int | None]:
    """The change rows of the agent that name ``target``, newest first,
    below the row ``before``; and the ``before`` of the next page.

    The order is the order of the index: ``created_at``, then the row ID.
    ``before`` is a row ID; its ``created_at`` gives the cursor. The
    function reads at most ``MAX_SCAN`` rows for one page. When it stops
    at that bound, the next page goes on from the last row that it read.
    """
    args: list[Any] = [*sorted(READ_SERVICES), _probe(target), agent_id]
    if before is not None:
        row = conn.execute(
            "SELECT created_at FROM tool_audit WHERE id = ? AND agent_id = ?",
            (before, agent_id),
        ).fetchone()
        if row is None:
            return [], None
        args += [row[0], before]
    rows = conn.execute(_history_sql(before is not None), [*args, MAX_SCAN])
    found: list[Call] = []
    read = 0
    last: int | None = None
    for row in rows:
        read += 1
        last = int(row["id"])
        if not row["hit"]:
            continue
        call = _audit_call(row)
        if target in call.targets:
            found.append(call)
            if len(found) > limit:
                return found[:limit], found[limit - 1].id
    # The scan bound stops a long search: the next page goes on from there.
    return found, last if read >= MAX_SCAN else None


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
        # Each output gives its newest ``limit + 1`` matches below
        # ``before``. So the newest ``limit`` of all outputs are complete,
        # and no call above ``next_before`` is lost.
        mine = 0
        for write in _record_writes(conn, agent_id, key, before):
            call = parse_record(write)
            if call is not None and target in call.targets:
                found.append(call)
                mine += 1
                if mine > limit:
                    break
    found.sort(key=lambda c: c.id, reverse=True)
    if len(found) > limit:
        return found[:limit], found[limit - 1].id
    return found, None
