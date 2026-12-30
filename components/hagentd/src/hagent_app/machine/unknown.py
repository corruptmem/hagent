"""The machines that the database does not know (TASK-292.8, design-machine
section 14).

Incus keeps the machines, and the database keeps the agents. After a restore
of an older export, or with an empty database, Incus can have a machine that
no agent has. Its disk and its versions can be the only copy of the work of
an agent, so the app never deletes such a machine by itself. It stops the
machine at its start, and names it in the log and on the System health page.
A person deletes the machine or adopts it.

- ``GET /api/machine/unknown``: the machines, each with its reason.
- ``DELETE /api/machine/unknown/<name>``: delete one, with its versions.
- ``POST /api/machine/unknown/<name>/adopt``: make an agent for it, or give
  the machine of another install back to its agent.

The app never changes a machine that carries the ID of another install, also
not when an agent of the database has its name. Only the two requests of a
person do.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import aiohttp
from aiohttp import web

from hagent_app.agents.models import AgentError
from hagent_app.agents.store import parse_definition
from hagent_app.common.people import person_of
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError
from hagent_app.machine.versions import pending_reverts

if TYPE_CHECKING:
    from hagent_app.agents.service import AgentService
    from hagent_app.machine.lifecycle import Found, Machines
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# ``no_agent``: no agent of the database ever had this machine.
# ``other_installation``: the machine carries the ID of another install.
# ``other_name``: an agent has the ID of the machine, but its machine has
# another name, for example after a change of ``name_prefix`` or a copy that a
# person made with Incus.
# ``delete_failed``: a person deleted the agent, and Incus did not delete the
# machine yet. The app tries again (TASK-292.22).
type Reason = Literal["no_agent", "other_installation", "other_name", "delete_failed"]

BASE = "/api/machine/unknown"
ONE = BASE + "/{name:[A-Za-z0-9-]{1,63}}"
_FAULTS = (OSError, aiohttp.ClientError, IncusError, TimeoutError)
_AGENT_STATUS = {"name_conflict": 409, "definition_invalid": 422}
# The text of the new agent of a found machine. The machine has its own files,
# so the person writes the real task.
_INSTRUCTIONS = "Describe what the agent is for."


@dataclass(frozen=True, slots=True)
class AgentRow:
    """One agent of the database, also of a kind that no harness takes."""

    name: str
    deleted: bool


@dataclass(frozen=True, slots=True)
class Unknown:
    """One machine that no agent has. ``agent`` is the live agent with the ID
    of the machine."""

    found: Found
    reason: Reason
    agent: str | None
    writable: bool
    adoptable: bool


def agent_rows(conn: sqlite3.Connection) -> dict[str, AgentRow]:
    """Every agent of the database by ID. The row of a deleted agent stays."""
    return {
        r["id"]: AgentRow(r["name"], r["deleted_at"] is not None)
        for r in conn.execute("SELECT id, name, deleted_at FROM agents")
    }


def deleted(conn: sqlite3.Connection, agent_id: str) -> bool:
    """A person deleted this agent. An ID that the database never had gives
    false: nobody asked to delete its machine."""
    row = conn.execute(
        "SELECT deleted_at FROM agents WHERE id = ?", (agent_id,)
    ).fetchone()
    return row is not None and row["deleted_at"] is not None


class UnknownMachines:
    """Find, stop, delete and adopt the unknown machines. ``lock`` gives the
    lock of an agent."""

    def __init__(
        self, db: Database, machines: Machines, lock: Callable[[str], asyncio.Lock]
    ) -> None:
        self._db = db
        self._machines = machines
        self._lock = lock
        # The machines that the start found and that still run. ``None``: the
        # app did not look yet.
        self._left: set[str] | None = None
        # The error of each delete that failed, by the ID of the deleted agent.
        self.faults: dict[str, str] = {}

    async def listing(self) -> list[Unknown]:
        """The unknown machines now. It reads Incus first: a new agent has its
        row before its machine."""
        found = await self._machines.everything()
        rows = await self._db.run(agent_rows)
        reverts = await self._db.run(pending_reverts)
        return [u for m in found if (u := self._classify(m, rows, reverts)) is not None]

    def _classify(
        self, m: Found, rows: dict[str, AgentRow], reverts: dict[str, str]
    ) -> Unknown | None:
        row = rows.get(m.agent_id)
        own = self._machines.config.installation_id
        # A machine with no ID in the middle of the revert of another install.
        cut = not m.installation_id and reverts.get(m.agent_id, own) != own
        reason: Reason
        if m.foreign or cut:
            reason = "other_installation"
        elif row is None:
            reason = "no_agent"
        elif not m.named:
            reason = "other_name"
        elif row.deleted and m.agent_id in self.faults:
            reason = "delete_failed"
        else:
            # The machine of an agent, or of an agent that a person deleted.
            return None
        live = row is not None and not row.deleted
        writable = self._machines.writable(m.name)
        return Unknown(
            m,
            reason,
            agent=row.name if row is not None and live else None,
            writable=writable,
            # An agent that a person deleted does not come back.
            adoptable=writable and m.named and (row is None or live),
        )

    async def rest(self) -> None:
        """Stop the machines that no agent had at the app start. The first call
        names each unknown machine in the log. A later call tries the machines
        again that did not stop. A machine that a person starts later stays on."""
        if self._left is not None and not self._left:
            return
        unknown = await self.listing()
        if self._left is None:
            for u in unknown:
                _LOG.warning("%s", _log_text(u))
            self._left = {
                u.found.name for u in unknown if u.reason == "no_agent" and u.writable
            }
        for u in unknown:
            m = u.found
            if m.name not in self._left:
                continue
            if m.running:
                async with self._lock(m.agent_id or m.name):
                    try:
                        await self._machines.stop_unknown(m)
                    except (*_FAULTS, MachineError):
                        _LOG.exception("cannot stop the unknown machine %s", m.name)
                        continue
                _LOG.warning("stopped the unknown machine %s", m.name)
            self._left.discard(m.name)
        self._left &= {u.found.name for u in unknown}

    async def versions(self, name: str) -> int:
        return len(await self._machines.unknown_versions(name))

    async def _one(self, name: str) -> Unknown:
        for u in await self.listing():
            if u.found.name == name:
                return u
        raise ApiError(404, "not_found", "no unknown machine with this name")

    async def delete(self, name: str) -> None:
        """Delete the machine and its versions, for a person."""
        first = await self._one(name)
        async with self._lock(first.found.agent_id or name):
            u = await self._one(name)
            if u.found.named and u.agent is not None:
                msg = (
                    f"the agent {u.agent!r} has the ID of this machine. Adopt the"
                    " machine, or delete the agent first"
                )
                raise ApiError(409, "agent_exists", msg)
            if not u.writable:
                raise _not_writable()
            await self._machines.delete_unknown(u.found)
            self.faults.pop(u.found.agent_id, None)

    async def adopt(
        self, name: str, make: Callable[[str], Awaitable[Any]]
    ) -> tuple[str, bool]:
        """Give the machine to the agent with its ID. ``make`` creates this
        agent when the database has none. Return the agent ID and whether
        ``make`` ran."""
        first = await self._one(name)
        agent_id = first.found.agent_id
        async with self._lock(agent_id or name):
            u = await self._one(name)
            if not u.writable:
                raise _not_writable()
            if not u.adoptable:
                msg = (
                    "the name of this machine does not match its agent ID, or a"
                    " person deleted its agent. hagent cannot run this machine"
                )
                raise ApiError(409, "not_adoptable", msg)
            new = u.agent is None
            if new:
                # First the agent: when the write into Incus fails, the machine
                # stays in the list and the person can try again.
                await make(agent_id)
            await self._machines.claim(agent_id, adopt=True)
        _LOG.warning("machine %s adopted by a person", name)
        return agent_id, new


def _not_writable() -> ApiError:
    return ApiError(
        409,
        "not_writable",
        "the name of this machine does not start with the option name_prefix, so"
        " hagent cannot change it. Use Incus on the host",
    )


def _log_text(u: Unknown) -> str:
    name = u.found.name
    after = "System health lets a person delete or adopt it"
    if u.reason == "other_installation":
        return (
            f"the machine {name} belongs to another installation of hagent. The"
            f" app does not change it. {after}"
        )
    if u.reason == "other_name":
        return (
            f"the machine {name} has the ID of the agent {u.found.agent_id} but"
            f" another name. The app does not use it. {after}"
        )
    return (
        f"no agent has the machine {name}. The app keeps it off and never"
        f" deletes it. {after}"
    )


class UnknownApi:
    """The routes. ``parts`` gives ``None`` while the harness does not run.
    ``settle`` makes the machine match its agent after an adopt."""

    def __init__(
        self,
        parts: Callable[[], UnknownMachines | None],
        service: Callable[[], AgentService],
        settle: Callable[[str], None],
    ) -> None:
        self._parts = parts
        self._service = service
        self._settle = settle

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(BASE, self._list),
            web.delete(ONE, self._delete),
            web.post(f"{ONE}/adopt", self._adopt),
        ]

    def _need(self) -> UnknownMachines:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        return parts

    async def _list(self, _request: web.Request) -> web.Response:
        parts = self._parts()
        if parts is None:
            return json_response({"available": False, "machines": []})
        try:
            found = await parts.listing()
            data = [
                {
                    "name": u.found.name,
                    "reason": u.reason,
                    "agent": u.agent,
                    "state": "running" if u.found.running else "stopped",
                    "created_at": u.found.item.get("created_at"),
                    "versions": await parts.versions(u.found.name),
                    "deletable": u.writable
                    and not (u.found.named and u.agent is not None),
                    "adoptable": u.adoptable,
                    "error": parts.faults.get(u.found.agent_id)
                    if u.reason == "delete_failed"
                    else None,
                }
                for u in found
            ]
        except _FAULTS as err:
            raise _incus(err) from err
        return json_response({"available": True, "machines": data})

    async def _delete(self, request: web.Request) -> web.Response:
        try:
            await self._need().delete(request.match_info["name"])
        except (*_FAULTS, MachineError) as err:
            raise _incus(err) from err
        return json_response({"deleted": True})

    async def _adopt(self, request: web.Request) -> web.Response:
        parts = self._need()
        body = await read_json(request)
        name = body.get("name") if isinstance(body, dict) else None
        if (
            not isinstance(body, dict)
            or set(body) - {"name"}
            or not isinstance(name, str | None)
        ):
            raise ApiError(400, "invalid_body", "the body has name only")

        async def make(agent_id: str) -> None:
            if name is None or not name.strip():
                raise ApiError(400, "invalid_body", "the new agent needs a name")
            # No HA access, no web and no skill: the database does not know what
            # the old agent had.
            definition = parse_definition(
                json.dumps(
                    {
                        "kind": MACHINE.kind,
                        "name": name.strip(),
                        "instructions": _INSTRUCTIONS,
                    }
                )
            )
            await self._service().create(
                definition, person=person_of(request), adopt=agent_id
            )

        try:
            agent_id, new = await parts.adopt(request.match_info["name"], make)
        except AgentError as err:
            status = _AGENT_STATUS.get(err.code, 400)
            raise ApiError(status, err.code, err.message, err.details) from err
        except (*_FAULTS, MachineError) as err:
            raise _incus(err) from err
        self._settle(agent_id)
        agent = await self._service().get(agent_id)
        return json_response(
            {"agent_id": agent_id, "name": agent.name}, status=201 if new else 200
        )


def _incus(err: Exception) -> ApiError:
    return ApiError(502, "incus_failed", f"Incus did not do this step: {err}")
