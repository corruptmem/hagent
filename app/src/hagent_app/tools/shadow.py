"""The would-be writes of code agents in shadow mode (design-code-first 16).

Terms:

- **Shadow mode**: the mode ``shadow`` of the core of a code agent. The code
  runs on real invocations. Reads and LLM calls run for real. The app
  carries out no write that leaves the agent's own data.
- **Would-be write**: one write that the app did not carry out. The table
  ``code_shadow_writes`` (migration 1440) holds one row for each target:
  the time, the invocation ID, the tool, the target and the arguments.

Two paths write rows:

- the tool executor, for each write tool call of a shadow invocation
  (``ShadowLog.record``, the ``ShadowRecorder`` of ``ToolEnv.shadow``);
- the code runtime, for the outputs of a valid result
  (``ShadowLog.record_outputs``).

The rows exist only in hagent. No row reaches HA.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hagent_app import json_text
from hagent_app.tools.output_tools import output_entries

if TYPE_CHECKING:
    from hagent_app.storage import Database
    from hagent_app.tools.base import ShadowEntry, ToolContext

# The tool name of the rows for the outputs of a result.
RESULT_TOOL = "result"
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


class ShadowLog:
    """The store of would-be writes (``ShadowRecorder``)."""

    def __init__(self, db: Database) -> None:
        self._db = db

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

    async def record_outputs(
        self, agent_id: str, invocation_id: str, values: Mapping[str, Any]
    ) -> None:
        """Store the checked outputs of a valid result, one row for each key."""
        entries = output_entries(dict(values))
        await self._db.run(
            lambda conn: insert(
                conn,
                agent_id=agent_id,
                invocation_id=invocation_id,
                tool=RESULT_TOOL,
                entries=entries,
                audit_id=None,
            )
        )

    async def list(self, query: ShadowQuery) -> list[dict[str, Any]]:
        """The would-be writes that match ``query``, newest first."""
        return await self._db.run(lambda conn: list_writes(conn, query))
