"""The /subscriptions panel of a machine agent (TASK-210.28).

- ``GET /api/agents/<id>/machine/subscriptions``: the triggers of the agent.
  Each one has its spec block, its state, its last wake, the number of its
  wakes in the last 24 hours and its newest HA event with the outcome.
- ``PUT /api/agents/<id>/machine/subscriptions/<item>/enabled``: pause a
  trigger or turn it on again.

Only the management API has these routes. The channel of the machine has no
route that changes a trigger. A paused trigger is off in the scheduler: a
time trigger has no job, and an event trigger has no HA subscription. So it
gives no wake and no HA event until the operator turns it on again.

A **wake** is a run of a time trigger that went to the router, or an event
that went to the agent.

The answer also has the wake sources that need no trigger (TASK-210.44):

- ``peers``: one row for each agent in ``peers.accept_from``. ``state`` is
  ``ok`` when the link holds now, else the ``peer_*`` or ``tool_off`` code of
  the peer rules. ``delivery`` says how a message arrives: ``a2a`` (A2A
  ``SendMessage`` on the ``a2a`` port) or ``inbox`` (an inbox item).
- ``webhooks``: one row for each ``webhook`` port, with its methods, its path
  prefix and its opt-in state.

Each row has its last wake and its wakes in the last 24 hours. These rows
are status rows: the opt-in switch of a webhook port is on the /status panel.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine import ports as port_rows
from hagent_app.machine.browse_api import HEADERS
from hagent_app.peers.rules import link_refusal, sender_refusal
from hagent_app.scheduler import store as trigger_store
from hagent_app.scheduler.component import spec_block
from hagent_app.scheduler.redact import redact
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.storage import Database

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine/subscriptions"
ITEM = "{item_id:[A-Za-z0-9_-]{1,64}}"
WINDOW = timedelta(hours=24)


class TriggerSwitch(Protocol):
    """The part of the state store of the scheduler that this module uses."""

    async def set_enabled(
        self, agent_id: str, kind: Any, item_id: str, enabled: bool
    ) -> None: ...


def _wakes(
    conn: sqlite3.Connection, item_id: str, since: str
) -> tuple[str | None, int]:
    """The last wake of a trigger and the number of its wakes since ``since``."""
    run = conn.execute(
        "SELECT MAX(at), SUM(at >= ?) FROM scheduler_runs"
        " WHERE item_id = ? AND status = 'submitted'",
        (since, item_id),
    ).fetchone()
    event = conn.execute(
        "SELECT MAX(received_at), SUM(received_at >= ?) FROM scheduler_events"
        " WHERE subscription_id = ? AND outcome = 'delivered'",
        (since, item_id),
    ).fetchone()
    times = [t for t in (run[0], event[0]) if t is not None]
    return (max(times) if times else None), int(run[1] or 0) + int(event[1] or 0)


def _last_event(conn: sqlite3.Connection, item_id: str) -> dict[str, Any] | None:
    """The newest event of an event trigger with its outcome, so the panel
    can say why the agent got no wake (TASK-233)."""
    row = conn.execute(
        "SELECT event_type, entity_id, origin, received_at, outcome, detail,"
        " invocation_id FROM scheduler_events WHERE subscription_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (item_id,),
    ).fetchone()
    return None if row is None else dict(row)


def subscriptions(
    conn: sqlite3.Connection, agent_id: str, now: datetime
) -> list[dict[str, Any]]:
    """The triggers of the agent, oldest first, with their wakes."""
    since = (now - WINDOW).isoformat()
    found = []
    for item in trigger_store.list_items(conn, agent_id=agent_id):
        last_at, count = _wakes(conn, item.id, since)
        found.append(
            {
                "id": item.id,
                "enabled": item.enabled,
                "trigger": redact(
                    spec_block(item.id, item.declared_id, item.spec, run_at=item.run_at)
                ),
                "last_at": last_at,
                "count_24h": count,
                "last_event": _last_event(conn, item.id),
            }
        )
    return found


def _peer_wakes(
    conn: sqlite3.Connection, *, agent_id: str, sender_id: str, since: str
) -> tuple[str | None, int]:
    """The last message of a peer and its messages since ``since``: the peer
    invocations and the A2A sends of a machine peer to the ``a2a`` port. The
    count is the count of the hourly limit of the pair."""
    run = conn.execute(
        "SELECT MAX(created_at), SUM(created_at >= ?) FROM invocations"
        " WHERE agent_id = ? AND source = 'peer'"
        " AND NOT (status = 'cancelled' AND started_at IS NULL)"
        " AND json_extract(request, '$.caller.peer.agent_id') = ?",
        (since, agent_id, sender_id),
    ).fetchone()
    call = conn.execute(
        "SELECT MAX(at), SUM(at >= ?) FROM machine_port_calls"
        " WHERE kind = 'a2a' AND counted = 1 AND agent_id = ? AND sender_id = ?",
        (since, agent_id, sender_id),
    ).fetchone()
    times = [t for t in (run[0], call[0]) if t is not None]
    return (max(times) if times else None), int(run[1] or 0) + int(call[1] or 0)


def webhooks(
    conn: sqlite3.Connection, agent_id: str, now: datetime
) -> list[dict[str, Any]]:
    """The ``webhook`` ports of the agent with their opt-in state and their
    calls. A call that the opt-in, the method, the path or the rate refused
    has no record, so it does not count."""
    since = (now - WINDOW).isoformat()
    decided = port_rows.opt_ins(conn, agent_id)
    found = []
    for port in port_rows.list_ports(conn, agent_id):
        if port.mode != "webhook":
            continue
        last_at, count = conn.execute(
            "SELECT MAX(at), SUM(at >= ?) FROM machine_port_calls"
            " WHERE kind = 'webhook' AND agent_id = ? AND port = ?",
            (since, agent_id, port.name),
        ).fetchone()
        found.append(
            {
                "name": port.name,
                "title": port.title,
                "methods": list(port.methods),
                "path": port.path,
                "state": port_rows.state_of(port, decided.get(port.name)),
                "last_at": last_at,
                "count_24h": int(count or 0),
            }
        )
    return found


async def peers(
    db: Database, reader: AgentReader, agent: Agent, now: datetime
) -> list[dict[str, Any]]:
    """One row for each agent that ``peers.accept_from`` lists."""
    since = (now - WINDOW).isoformat()
    found = []
    for sender_id in agent.definition.peers.accept_from:
        sender = await reader.get(sender_id)
        refusal = sender_refusal(sender)
        if refusal is None and sender is not None:
            refusal = link_refusal(sender, agent)
        last_at, count = await db.run(
            functools.partial(
                _peer_wakes, agent_id=agent.id, sender_id=sender_id, since=since
            )
        )
        found.append(
            {
                "agent_id": sender_id,
                "name": None if sender is None else sender.name,
                "kind": None if sender is None else sender.definition.kind,
                "state": "ok" if refusal is None else refusal[0],
                "last_at": last_at,
                "count_24h": count,
            }
        )
    return found


class SubscriptionsApi:
    """The routes. ``parts`` gives the database and the agent reader, or
    ``None`` while the machine harness does not run. ``switch`` gives the
    state store of the scheduler, and ``next_due`` the next run of each time
    trigger of an agent."""

    def __init__(
        self,
        parts: Callable[[], tuple[Database, AgentReader] | None],
        switch: Callable[[], TriggerSwitch],
        next_due: Callable[[str], Awaitable[dict[str, str | None]]],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._parts = parts
        self._switch = switch
        self._next_due = next_due
        self._clock = clock

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(BASE, self._list),
            web.put(f"{BASE}/{ITEM}/enabled", self._set_enabled),
        ]

    async def _agent(self, request: web.Request) -> tuple[Agent, Database, AgentReader]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        db, reader = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        return agent, db, reader

    async def _list(self, request: web.Request) -> web.Response:
        agent, db, reader = await self._agent(request)
        agent_id = agent.id
        now = self._clock()
        items = await db.run(lambda c: subscriptions(c, agent_id, now))
        due = await self._next_due(agent_id)
        for item in items:
            item["next_due_at"] = due.get(item["id"]) if item["enabled"] else None
        has_a2a = await db.run(
            lambda c: port_rows.port_of(c, agent_id, "a2a") is not None
        )
        body = {
            "items": items,
            "peers": await peers(db, reader, agent, now),
            "peer_delivery": "a2a" if has_a2a else "inbox",
            "webhooks": await db.run(lambda c: webhooks(c, agent_id, now)),
        }
        return json_response(body, headers=HEADERS)

    async def _set_enabled(self, request: web.Request) -> web.Response:
        agent, _, _ = await self._agent(request)
        agent_id = agent.id
        item_id = request.match_info["item_id"]
        try:
            body: Any = await request.json()
        except ValueError as err:
            raise ApiError(400, "invalid_body", "the body is not JSON") from err
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            raise ApiError(400, "invalid_body", "enabled must be true or false")
        try:
            await self._switch().set_enabled(agent_id, "trigger", item_id, enabled)
        except StoreError as err:
            if err.code in {"not_found", "not_owner"}:
                raise ApiError(
                    404, "not_found", "the agent has no trigger with this ID"
                ) from err
            raise ApiError(409, err.code, err.message) from err
        return json_response({"id": item_id, "enabled": enabled}, headers=HEADERS)
