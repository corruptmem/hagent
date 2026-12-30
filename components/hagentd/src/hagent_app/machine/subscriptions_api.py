"""The /subscriptions panel of a machine agent (TASK-210.28).

- ``GET /api/agents/<id>/machine/subscriptions``: the triggers of the agent.
  Each one has its spec block, its state, its last wake, the number of its
  wakes in the last 24 hours and its newest HA event with the outcome.
- ``PUT /api/agents/<id>/machine/subscriptions/<item>/enabled``: pause a
  trigger or turn it on again.
- ``PUT /api/agents/<id>/machine/subscriptions/<item>/inbox``: the inbox that
  gets the next items of a trigger (TASK-266.2).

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

Each row has its last wake and its wakes in the last 24 hours. Both cover
only that window: a row with no wake in 24 hours has no last wake. These rows
are status rows: the opt-in switch of a webhook port is on the /status panel.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from aiohttp import web

from hagent_app.common.inboxes import checked_inbox
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine import ports as port_rows
from hagent_app.machine.browse_api import HEADERS
from hagent_app.peers.rules import link_refusal, sender_refusal
from hagent_app.scheduler import store as trigger_store
from hagent_app.scheduler.component import spec_block
from hagent_app.scheduler.redact import redact
from hagent_app.scheduler.specs import inbox_of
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

    async def set_inbox(self, agent_id: str, item_id: str, inbox: str) -> None: ...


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
                "inbox": inbox_of(item.spec),
                "trigger": redact(
                    spec_block(item.id, item.declared_id, item.spec, run_at=item.run_at)
                ),
                "last_at": last_at,
                "count_24h": count,
                "last_event": _last_event(conn, item.id),
            }
        )
    return found


def peer_wakes(
    conn: sqlite3.Connection, agent_id: str, since: str
) -> dict[str, tuple[str, int]]:
    """The last message and the number of messages since ``since`` of each
    peer, by sender ID: the peer invocations, the A2A sends of a machine
    peer to the ``a2a`` port and the mentions in rooms. The count is the count of
    the hourly limit of the pair. Three grouped queries, each bound to the
    window: the index on the agent and the time limits the read to the window
    (TASK-210.44 review)."""
    found: dict[str, tuple[str, int]] = {}

    def add(sender: Any, last_at: Any, count: Any) -> None:
        if not isinstance(sender, str) or not isinstance(last_at, str):
            return
        old_at, old_count = found.get(sender, (last_at, 0))
        found[sender] = (max(old_at, last_at), old_count + int(count))

    for row in conn.execute(
        "SELECT json_extract(request, '$.caller.peer.agent_id'), MAX(created_at),"
        " COUNT(*) FROM invocations WHERE agent_id = ? AND created_at >= ?"
        " AND source = 'peer' AND NOT (status = 'cancelled' AND started_at IS NULL)"
        " GROUP BY 1",
        (agent_id, since),
    ):
        add(row[0], row[1], row[2])
    for row in conn.execute(
        "SELECT sender_id, MAX(at), COUNT(*) FROM machine_port_calls"
        " WHERE agent_id = ? AND at >= ? AND kind = 'a2a' AND counted = 1"
        " GROUP BY sender_id",
        (agent_id, since),
    ):
        add(row[0], row[1], row[2])
    for row in conn.execute(
        "SELECT sender_id, MAX(at), COUNT(*) FROM room_mentions"
        " WHERE agent_id = ? AND at >= ? AND counted = 1 GROUP BY sender_id",
        (agent_id, since),
    ):
        add(row[0], row[1], row[2])
    return found


def webhooks(
    conn: sqlite3.Connection, agent_id: str, now: datetime
) -> list[dict[str, Any]]:
    """The ``webhook`` ports of the agent with their opt-in state and their
    calls in the window. A call that the opt-in, the method, the path or the
    rate refused has no record, so it does not count. A call without the secret of
    the port has one, and it does not count either. One grouped query,
    bound to the window."""
    since = (now - WINDOW).isoformat()
    decided = port_rows.opt_ins(conn, agent_id)
    calls = {
        str(row[0]): (row[1], int(row[2]))
        for row in conn.execute(
            "SELECT port, MAX(at), COUNT(*) FROM machine_port_calls"
            " WHERE agent_id = ? AND at >= ? AND kind = 'webhook'"
            # The app refused a call with no right secret (TASK-293.17). The 404 of
            # the program itself has no code.
            " AND (status != 404 OR code IS NULL) GROUP BY port",
            (agent_id, since),
        )
    }
    found = []
    for port in port_rows.list_ports(conn, agent_id):
        if port.mode != "webhook":
            continue
        last_at, count = calls.get(port.name, (None, 0))
        found.append(
            {
                "name": port.name,
                "title": port.title,
                "methods": list(port.methods),
                "path": port.path,
                "state": port_rows.state_of(port, decided.get(port.name)),
                "last_at": last_at,
                "count_24h": count,
            }
        )
    return found


async def peers(
    db: Database, reader: AgentReader, agent: Agent, now: datetime
) -> list[dict[str, Any]]:
    """One row for each agent that ``peers.accept_from`` lists. ``last_at``
    and ``count_24h`` cover the last 24 hours only: ``last_at`` is ``null``
    when no message came in that time."""
    since = (now - WINDOW).isoformat()
    wakes = await db.run(functools.partial(peer_wakes, agent_id=agent.id, since=since))
    found = []
    for sender_id in agent.definition.peers.accept_from:
        sender = await reader.get(sender_id)
        refusal = sender_refusal(sender)
        if refusal is None and sender is not None:
            refusal = link_refusal(sender, agent)
        last_at, count = wakes.get(sender_id, (None, 0))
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


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        body: Any = await request.json()
    except ValueError as err:
        raise ApiError(400, "invalid_body", "the body is not JSON") from err
    return body if isinstance(body, dict) else {}


def _refused(err: StoreError) -> ApiError:
    if err.code in {"not_found", "not_owner"}:
        return ApiError(404, "not_found", "the agent has no trigger with this ID")
    return ApiError(409, err.code, err.message)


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
            web.put(f"{BASE}/{ITEM}/inbox", self._set_inbox),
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
        enabled = (await _body(request)).get("enabled")
        if not isinstance(enabled, bool):
            raise ApiError(400, "invalid_body", "enabled must be true or false")
        try:
            await self._switch().set_enabled(agent_id, "trigger", item_id, enabled)
        except StoreError as err:
            raise _refused(err) from err
        return json_response({"id": item_id, "enabled": enabled}, headers=HEADERS)

    async def _set_inbox(self, request: web.Request) -> web.Response:
        """PUT: ``{"inbox": "<name>"}``; ``null`` means ``default``."""
        agent, _, _ = await self._agent(request)
        item_id = request.match_info["item_id"]
        body = await _body(request)
        if "inbox" not in body:
            raise ApiError(400, "invalid_body", "inbox is missing")
        try:
            inbox = checked_inbox(body["inbox"])
        except ValueError as err:
            raise ApiError(400, "invalid_body", str(err)) from None
        try:
            await self._switch().set_inbox(agent.id, item_id, inbox)
        except StoreError as err:
            raise _refused(err) from err
        return json_response({"id": item_id, "inbox": inbox}, headers=HEADERS)
