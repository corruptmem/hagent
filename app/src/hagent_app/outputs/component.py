"""The managed outputs component (task-64, ADR 2026-11-26).

It holds the kind ``output`` of the ``self`` tools, the values that
``output.set`` and rule writes store, and the management routes:

- ``GET api/agents/{id}/outputs``: the managed outputs of an agent.
- ``DELETE api/agents/{id}/outputs/{key}``: the user deletes one output.

Each change publishes the change event ``outputs`` with the agent ID. The
integration link listens to it and sends the agent snapshot again, with the
complete output list. A write with an unchanged value only records
``last_confirmed``: it publishes no event, so HA sees no state change.

Scope: every method takes the agent ID from the caller (the invocation of
the tool, or the route), never from a spec. A value write names keys only,
and the store reads the keys of that agent only. So no agent can write the
output of another agent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.http.errors import ApiError
from hagent_app.outputs import store
from hagent_app.outputs.spec import (
    KEY_PATTERN,
    OutputSpec,
    OutputValueError,
    check_value,
)
from hagent_app.outputs.store import OutputRow
from hagent_app.storage import transaction
from hagent_app.tools.stores import Guard, StateKind, StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents
    from hagent_app.storage import Database

TOPIC = "outputs"
_ID = "{agent_id:[a-f0-9]{32}}"
_KEY = "{key:" + KEY_PATTERN.strip("^$") + "}"
_BASE = f"/api/agents/{_ID}/outputs"


def _now() -> str:
    return datetime.now(UTC).isoformat()


class OutputsComponent:
    """The store of managed outputs. List it before ``tools`` users start."""

    name = "outputs"

    def __init__(self, events: ChangeEvents | None = None) -> None:
        self._events = events
        self._database: Database | None = None

    def bind(self, database: Database | None) -> None:
        """Use ``database``, or none."""
        self._database = database

    async def start(self, ctx: AppContext) -> None:
        """Bind the database."""
        self.bind(ctx.db)

    async def stop(self) -> None:
        """Release the database."""
        self._database = None

    def _db(self) -> Database:
        if self._database is None:
            raise StoreError("unavailable", "managed outputs are not available yet")
        return self._database

    def _publish(self, action: str, agent_id: str, key: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, agent_id, {"key": key})

    # --------------------------------------------- the self tools (kind output)

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        """The agent that owns the output, or ``None``."""
        if kind != "output":
            return None
        row = await self._db().run(lambda c: store.get(c, item_id))
        return None if row is None else row.agent_id

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        """The outputs of the agent, with their values."""
        rows = await self._db().run(lambda c: store.list_for(c, agent_id))
        return [r.public() for r in rows]

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Create an output, within the definition limit."""
        now = _now()

        def insert(conn: sqlite3.Connection) -> OutputRow:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                agent = find_agent(conn, agent_id)
                if agent is None:
                    raise StoreError("agent_not_found", "the agent is gone")
                if agent.parent_agent_id is not None:
                    raise StoreError(
                        "sub_agent",
                        "a sub-agent has no HA entities, so it has no managed outputs",
                    )
                if agent.definition.concurrency.mode == "parallel":
                    raise StoreError(
                        "parallel_agent",
                        "concurrency 'parallel' is only for agents with no outputs",
                    )
                limit = agent.definition.guardrails.max_outputs
                if store.count(conn, agent_id) >= limit:
                    raise StoreError(
                        "limit_reached",
                        f"the agent can have at most {limit} managed outputs",
                    )
                try:
                    return store.insert(conn, agent_id, spec, now)
                except sqlite3.IntegrityError:
                    raise StoreError(
                        "key_in_use", f"you already have an output {spec['key']!r}"
                    ) from None

        row = await self._db().run(insert)
        self._publish("created", agent_id, row.key)
        return row.public()

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Replace the spec. ``key`` and ``platform`` stay the same."""
        now = _now()

        def update(conn: sqlite3.Connection) -> OutputRow:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                current = store.get(conn, item_id)
                if current is None or current.agent_id != agent_id:
                    raise StoreError(
                        "not_owner", "the output does not belong to the agent"
                    )
                for field in ("key", "platform"):
                    if spec.get(field) != current.spec.get(field):
                        raise StoreError(
                            "fixed_field",
                            f"the {field} of an output cannot change; delete the "
                            "output and create a new one",
                        )
                new = OutputRow(
                    current.id,
                    agent_id,
                    current.key,
                    dict(spec),
                    current.value,
                    current.value_at,
                    current.last_confirmed,
                    current.context_id,
                    current.created_at,
                    now,
                )
                value, value_at, context_id = (
                    current.value,
                    current.value_at,
                    current.context_id,
                )
                try:
                    check_value(new.parsed(), current.value)
                except OutputValueError:
                    # The new spec refuses the old value: HA shows unknown.
                    value, value_at, context_id = None, now, store.new_context_id()
                store.replace_spec(
                    conn,
                    item_id,
                    spec,
                    value=value,
                    value_at=value_at,
                    context_id=context_id,
                    now=now,
                )
            got = store.get(conn, item_id)
            assert got is not None  # noqa: S101 - written above
            return got

        row = await self._db().run(update)
        self._publish("updated", agent_id, row.key)
        return row.public()

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Outputs have no on and off state."""
        raise StoreError(
            "not_supported", "an output cannot be turned off; delete it instead"
        )

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Delete an output. The integration then removes its entity."""

        def delete(conn: sqlite3.Connection) -> str:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                current = store.get(conn, item_id)
                if current is None or current.agent_id != agent_id:
                    raise StoreError(
                        "not_owner", "the output does not belong to the agent"
                    )
                store.delete(conn, item_id)
                return current.key

        key = await self._db().run(delete)
        self._publish("deleted", agent_id, key)

    # ------------------------------------------------------------- values

    async def specs(self, agent_id: str) -> dict[str, OutputRow]:
        """The outputs of the agent by key."""
        rows = await self._db().run(lambda c: store.list_for(c, agent_id))
        return {r.key: r for r in rows}

    async def output_specs(self, agent_id: str) -> dict[str, OutputSpec]:
        """The spec of each output of the agent, by key (``OutputAccess``)."""
        return {key: row.parsed() for key, row in (await self.specs(agent_id)).items()}

    async def set_values(
        self, agent_id: str, values: Mapping[str, Any], *, context_id: str
    ) -> dict[str, Any]:
        """Store the values of the agent's outputs in one transaction.

        Each value passes the check of its spec again, inside the
        transaction, so that a parallel spec change cannot slip a bad value
        through. An unchanged value only records ``last_confirmed``.
        """
        now = _now()

        def write(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
            changed: list[str] = []
            confirmed: list[str] = []
            with transaction(conn):
                rows = {r.key: r for r in store.list_for(conn, agent_id)}
                checked: list[tuple[OutputRow, Any]] = []
                for key, raw in values.items():
                    row = rows.get(key)
                    if row is None:
                        raise StoreError(
                            "unknown_output", f"you have no output {key!r}"
                        )
                    try:
                        checked.append((row, check_value(row.parsed(), raw)))
                    except OutputValueError as err:
                        raise StoreError("invalid_value", str(err)) from None
                for row, value in checked:
                    if row.value_at is not None and row.value == value:
                        store.confirm(conn, row.id, now)
                        confirmed.append(row.key)
                    else:
                        store.set_value(
                            conn, row.id, value, context_id=context_id, now=now
                        )
                        changed.append(row.key)
            return changed, confirmed

        changed, confirmed = await self._db().run(write)
        for key in changed:
            self._publish("value", agent_id, key)
        return {"changed": changed, "confirmed": confirmed, "at": now}

    async def link_outputs(self, agent_id: str) -> list[dict[str, Any]]:
        """The outputs of the agent for the agent snapshot of the link."""
        rows = await self._db().run(lambda c: store.list_for(c, agent_id))
        return [r.link() for r in rows]

    # ------------------------------------------------------------- routes

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [
            web.get(_BASE, self._list),
            web.delete(f"{_BASE}/{_KEY}", self._delete),
        ]

    async def _agent(self, request: web.Request) -> str:
        agent_id = request.match_info["agent_id"]
        found = await self._db().run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        return agent_id

    async def _list(self, request: web.Request) -> web.Response:
        try:
            agent_id = await self._agent(request)
            items = await self.list_items(agent_id, "output")
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        return web.json_response({"items": items})

    async def _delete(self, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        try:
            agent_id = await self._agent(request)
            rows = await self.specs(agent_id)
            row = rows.get(key)
            if row is None:
                raise ApiError(404, "not_found", f"the agent has no output {key!r}")
            await self.delete(agent_id, "output", row.id)
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        return web.json_response({"deleted": key})


__all__ = ["TOPIC", "OutputsComponent"]
