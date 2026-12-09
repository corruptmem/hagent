"""The would-be writes of code agents in shadow mode (design-code-first 16).

Terms:

- **Shadow mode**: the mode ``shadow`` of the core of a code agent. The code
  runs on real invocations. Reads and LLM calls run for real. The app
  carries out no write that leaves the agent's own data.
- **Would-be write**: one write that the app did not carry out. The table
  ``code_shadow_writes`` (migration 1440) holds one row for each target:
  the time, the invocation ID, the tool, the target and the arguments.

The tool executor writes the rows, for each recorded write tool call of a
shadow invocation (``ShadowLog.record``, the ``ShadowRecorder`` of
``ToolEnv.shadow``). The managed outputs of the agent are its own entities:
a shadow agent sets them for real (TASK-150). The rows of kind ``output``
before TASK-150 stay in the table and in the output history.

The rows exist only in hagent. No row reaches HA.
"""

from __future__ import annotations

import builtins
import json
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from hagent_app import json_text
from hagent_app.outputs import history
from hagent_app.tools.shadow_overlay import (
    DEFAULT_MAX_AGE,
    MAX_ROWS,
    SHADOW_TOOL,
    OverlaySource,
    WouldBeWrite,
    is_relative,
    resolve,
    resolved_of,
    resolved_value,
)

if TYPE_CHECKING:
    from hagent_app.storage import Database
    from hagent_app.tools.base import ShadowEntry, StateView, ToolContext

# The most characters of the arguments of one row. A larger call keeps its
# size only, so that a loop of large calls cannot fill the database.
MAX_ARGUMENT_CHARS = 64 * 1024
KINDS = ("ha_write", "output", "peer_message", "write")
MAX_LIST = 1000
DEFAULT_LIST = 200

_COLUMNS = (
    "id, agent_id, invocation_id, created_at, kind, tool, target, entities,"
    " arguments, value, audit_id"
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _arguments(arguments: Mapping[str, Any]) -> str:
    text = json_text.dumps(dict(arguments), ensure_ascii=False, sort_keys=True)
    if len(text) > MAX_ARGUMENT_CHARS:
        return json_text.dumps({"cut": True, "chars": len(text)})
    return text


def insert(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    *,
    agent_id: str,
    invocation_id: str,
    tool: str,
    entries: Sequence[ShadowEntry],
    audit_id: int | None,
    created_at: str | None = None,
) -> None:
    """Store one row for each entry, all with the same time."""
    at = created_at or _now()
    conn.executemany(
        "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
        " kind, tool, target, entities, arguments, value, audit_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                agent_id,
                invocation_id,
                at,
                e.kind,
                tool,
                e.target,
                json.dumps(sorted(e.entities)),
                _arguments(e.arguments),
                None if e.value is None else json_text.dumps(e.value),
                audit_id,
            )
            for e in entries
        ],
    )
    # The would-be writes of outputs also go to the write history of the
    # outputs (TASK-111), the source of the Outputs tab.
    history.record(
        conn,
        agent_id=agent_id,
        writes=[
            (e.target, e.value, True, _output_attributes(e.arguments))
            for e in entries
            if e.kind == "output" and e.target is not None
        ],
        invocation_id=invocation_id,
        written_at=at,
        shadow=True,
    )


def _output_attributes(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The attributes of a would-be output write (TASK-152), or none."""
    found = arguments.get("attributes")
    return dict(found) if isinstance(found, Mapping) else {}


def last_outputs(
    conn: sqlite3.Connection,
    agent_id: str,
    keys: Collection[str],
    now: datetime,
    max_age: timedelta = DEFAULT_MAX_AGE,
) -> dict[str, tuple[Any, dict[str, Any]]]:
    """The newest would-be value of each output key in ``keys`` (TASK-146),
    with its attributes (TASK-152).

    Only rows of the current shadow period and of the last ``max_age``
    count, as for the overlay. ``output.set`` uses it to tell a change from
    a confirmation, as a live write does.
    """
    since = shadow_since(conn, agent_id)
    wanted = sorted(set(keys))
    if since is None or not wanted:
        return {}
    cutoff = max(since, now - max_age)
    coarse = (cutoff - timedelta(seconds=1)).isoformat()
    rows = conn.execute(
        "SELECT created_at, target, value, arguments FROM code_shadow_writes"
        " WHERE agent_id = ? AND kind = 'output' AND created_at >= ?"
        " AND target IN (SELECT value FROM json_each(?))"
        " ORDER BY id DESC LIMIT ?",
        (agent_id, coarse, json.dumps(wanted), MAX_ROWS),
    ).fetchall()
    found: dict[str, tuple[Any, dict[str, Any]]] = {}
    for created_at, target, value, arguments in rows:
        at = _time(created_at)
        if at is None or at < cutoff or target in found:
            continue
        try:
            parsed = None if value is None else json.loads(value)
            args = json.loads(arguments) if arguments else {}
        except ValueError:
            continue
        attributes = _output_attributes(args) if isinstance(args, dict) else {}
        found[target] = (parsed, attributes)
    return found


@dataclass(frozen=True, slots=True)
class ShadowQuery:
    """The filters of a list of would-be writes. Each is optional."""

    agent_id: str
    since: str | None = None
    until: str | None = None
    kind: str | None = None
    invocation_id: str | None = None
    before: int | None = None
    limit: int = DEFAULT_LIST


def _row(row: sqlite3.Row | tuple[Any, ...]) -> dict[str, Any]:
    (
        ident,
        agent_id,
        invocation_id,
        at,
        kind,
        tool,
        target,
        ents,
        args,
        value,
        audit,
    ) = tuple(row)
    return {
        "id": ident,
        "agent_id": agent_id,
        "invocation_id": invocation_id,
        "created_at": at,
        "kind": kind,
        "tool": tool,
        "target": target,
        "entities": json.loads(ents),
        "arguments": json.loads(args),
        "value": None if value is None else json.loads(value),
        "audit_id": audit,
    }


def list_writes(conn: sqlite3.Connection, query: ShadowQuery) -> list[dict[str, Any]]:
    """The would-be writes of one agent, newest first."""
    where = ["agent_id = ?"]
    params: list[Any] = [query.agent_id]
    if query.since is not None:
        where.append("created_at >= ?")
        params.append(query.since)
    if query.until is not None:
        where.append("created_at < ?")
        params.append(query.until)
    if query.kind is not None:
        where.append("kind = ?")
        params.append(query.kind)
    if query.invocation_id is not None:
        where.append("invocation_id = ?")
        params.append(query.invocation_id)
    if query.before is not None:
        where.append("id < ?")
        params.append(query.before)
    params.append(query.limit)
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM code_shadow_writes WHERE "  # noqa: S608 - fixed SQL
        + " AND ".join(where)
        + " ORDER BY id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_row(r) for r in rows]


def _time(text: str) -> datetime | None:
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def shadow_since(conn: sqlite3.Connection, agent_id: str) -> datetime | None:
    """The start of the current shadow period of the agent, or ``None``.

    The period starts at the oldest version of the newest unbroken run of
    versions with ``mode = "shadow"``. ``None``: the current version is not
    in shadow mode, so a change to live ends the overlay at once.
    """
    rows = conn.execute(
        "SELECT definition, created_at FROM agent_versions WHERE agent_id = ?"
        " ORDER BY version DESC",
        (agent_id,),
    )
    since: str | None = None
    for definition, created_at in rows:
        try:
            mode = json.loads(definition).get("mode", "live")
        except ValueError, AttributeError:
            break
        if mode != "shadow":
            break
        since = created_at
    return None if since is None else _time(since)


def _write(
    at: datetime, target: Any, ents: str, args: str, value: str | None = None
) -> WouldBeWrite | None:
    try:
        entities = json.loads(ents)
        arguments = json.loads(args)
        stored = None if value is None else json.loads(value)
    except ValueError:
        return None
    return _write_of(at, target, entities, arguments, stored)


def _write_of(
    at: datetime, target: Any, entities: Any, arguments: Any, stored: Any = None
) -> WouldBeWrite | None:
    if not isinstance(entities, list) or not isinstance(arguments, dict):
        return None
    domain, service = arguments.get("domain"), arguments.get("service")
    name = f"{domain}.{service}" if domain and service else target
    if not isinstance(name, str):
        return None
    data = arguments.get("data")
    return WouldBeWrite(
        at=at,
        service=name,
        entities=tuple(e for e in entities if isinstance(e, str)),
        data=data if isinstance(data, dict) else {},
        complete=arguments.get("cut") is not True,
        resolved=resolved_of(stored),
    )


def overlay_writes(
    conn: sqlite3.Connection,
    agent_id: str,
    entity_ids: Collection[str],
    now: datetime,
    max_age: timedelta = DEFAULT_MAX_AGE,
) -> list[WouldBeWrite]:
    """The would-be service calls of the shadow overlay, oldest first.

    Only rows of the current shadow period and of the last ``max_age``
    count, and only rows that name one of ``entity_ids``.
    """
    since = shadow_since(conn, agent_id)
    if since is None:
        return []
    cutoff = max(since, now - max_age)
    # The text compare is a coarse filter only: the parsed time decides.
    coarse = (cutoff - timedelta(seconds=1)).isoformat()
    wanted = set(entity_ids)
    if not wanted:
        return []
    # The entity filter is in SQL, before the row limit, so that the writes
    # of other entities cannot push an older write of a wanted entity out.
    # The IDs go in as one JSON array: no limit on the number of parameters.
    rows = conn.execute(
        "SELECT created_at, target, entities, arguments, value"
        " FROM code_shadow_writes"
        " WHERE agent_id = ? AND kind = 'ha_write' AND tool = ? AND created_at >= ?"
        " AND EXISTS (SELECT 1 FROM json_each(entities) AS e"
        " WHERE e.value IN (SELECT value FROM json_each(?)))"
        " ORDER BY id DESC LIMIT ?",
        (agent_id, SHADOW_TOOL, coarse, json.dumps(sorted(wanted)), MAX_ROWS),
    ).fetchall()
    found: list[WouldBeWrite] = []
    for created_at, target, ents, args, value in reversed(rows):
        at = _time(created_at)
        if at is None or at < cutoff:
            continue
        write = _write(at, target, ents, args, value)
        if write is not None and wanted.intersection(write.entities):
            found.append(write)
    return found


async def resolve_entries(  # noqa: PLR0913 - the parts of one record
    ctx: ToolContext,
    source: OverlaySource | None,
    states: StateView,
    *,
    tool: str,
    entries: Sequence[ShadowEntry],
    now: datetime,
) -> list[ShadowEntry]:
    """Store the resolved effect with each would-be write of a relative
    service (``shadow_overlay.RELATIVE_SERVICES``).

    The effect comes from the overlay and live view of this moment, so a
    later real HA change does not move it. The agent ID comes from the
    context. Other entries stay the same.
    """
    if tool != SHADOW_TOOL or source is None:
        return list(entries)
    found: list[ShadowEntry] = []
    for entry in entries:
        # The same form as the stored row: a cut call has no data.
        arguments = json.loads(_arguments(entry.arguments))
        write = _write_of(now, entry.target, sorted(entry.entities), arguments)
        if (
            entry.kind != "ha_write"
            or entry.value is not None
            or write is None
            or not write.complete
            or not is_relative(write.service, write.entities)
        ):
            found.append(entry)
            continue
        earlier = await source.would_be_writes(ctx.agent.id, write.entities, now)
        effects = resolve(states, earlier, write)
        found.append(replace(entry, value=resolved_value(effects)))
    return found


class ShadowLog:
    """The store of would-be writes (``ShadowRecorder``) and the source of
    the shadow overlay (``OverlaySource``)."""

    def __init__(self, db: Database, *, max_age: timedelta = DEFAULT_MAX_AGE) -> None:
        self._db = db
        self._max_age = max_age

    async def would_be_writes(
        self, agent_id: str, entity_ids: Collection[str], now: datetime
    ) -> builtins.list[WouldBeWrite]:
        """The would-be service calls of the overlay (``overlay_writes``)."""
        ids = frozenset(entity_ids)
        return await self._db.run(
            lambda conn: overlay_writes(conn, agent_id, ids, now, self._max_age)
        )

    async def last_outputs(
        self, agent_id: str, keys: Collection[str], now: datetime
    ) -> dict[str, tuple[Any, dict[str, Any]]]:
        """The newest would-be output values (``last_outputs``)."""
        wanted = frozenset(keys)
        return await self._db.run(
            lambda conn: last_outputs(conn, agent_id, wanted, now, self._max_age)
        )

    async def record(
        self,
        ctx: ToolContext,
        tool: str,
        entries: Sequence[ShadowEntry],
        audit_id: int | None,
    ) -> None:
        """Store the would-be writes of one tool call. The agent ID and the
        invocation ID come from the context, never from the arguments."""
        if ctx.invocation_id is None:
            msg = "a shadow write needs an invocation ID"
            raise ValueError(msg)
        invocation_id = ctx.invocation_id
        agent_id = ctx.agent.id
        await self._db.run(
            lambda conn: insert(
                conn,
                agent_id=agent_id,
                invocation_id=invocation_id,
                tool=tool,
                entries=entries,
                audit_id=audit_id,
            )
        )

    # The method `list` shadows the builtin in the annotations of the class
    # body, so they name `builtins.list`.
    async def list(self, query: ShadowQuery) -> builtins.list[dict[str, Any]]:
        """The would-be writes that match ``query``, newest first."""
        return await self._db.run(lambda conn: list_writes(conn, query))
