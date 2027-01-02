"""The management API of the state and the log of a machine (TASK-210.9,
TASK-210.24, TASK-210.25).

- ``GET /api/agents/<id>/machine/state``: the state, the gauges, the ports,
  and the processes.
- ``POST /api/agents/<id>/machine/state``: stop, start or restart.
- ``POST /api/agents/<id>/machine/processes/stop``: stop one command tree.
- ``GET /api/agents/<id>/machine/states``: the state records.
- ``GET /api/agents/<id>/machine/logs``: the log.
- ``GET /api/agents/<id>/machine/egress``: the web requests (TASK-210.39).
- ``PUT /api/agents/<id>/machine/ports/<name>/opt-in``: the operator turns a
  webhook port on or off (TASK-210.6).
- ``GET /api/agents/<id>/machine/header-links``: the links that the agent put
  into the header of its page (TASK-297.5).
- ``GET /api/agents/<id>/machine/limits``: the limits in Incus and the use
  (TASK-327).
- ``GET /api/agents/<id>/machine/calls``: the webhook and A2A calls
  (TASK-210.6).

Only the management API has these routes: the channel of the agent has none.
A process argument and a log line can hold a key. So no cache keeps an answer,
and no error holds text of the machine.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from aiohttp import ClientError, web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.ingress.origin import ui_scheme
from hagent_app.machine.browse import BrowseError
from hagent_app.machine.browse_api import HEADERS, STATUS, watched
from hagent_app.machine.grants import RequestError
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError
from hagent_app.machine.operations import audited
from hagent_app.machine.ports import PortError
from hagent_app.machine.states import MAX_RECORDS, Action
from hagent_app.machine.view_routes import hostname
from hagent_app.tools.audit import MACHINE_ORIGIN

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.machine.component import MachineComponent
    from hagent_app.machine.journal import MachineLogs
    from hagent_app.machine.monitor import MachineMonitor
    from hagent_app.tools.audit import AuditLog

ACTIONS = ("stop", "start", "restart")
BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine"
DEFAULT_RECORDS = 50
_MAX_ID = 2**53


@dataclass(frozen=True, slots=True)
class StatusParts:
    reader: AgentReader
    machine: MachineComponent
    monitor: MachineMonitor
    logs: MachineLogs
    audit: Callable[[], AuditLog | None] = lambda: None


class StatusApi:
    """The routes. ``parts`` gives the running parts of the machine harness,
    or ``None`` while it does not run."""

    def __init__(self, parts: Callable[[], StatusParts | None]) -> None:
        self._parts = parts

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(f"{BASE}/state", self._state),
            web.post(f"{BASE}/state", self._step),
            web.get(f"{BASE}/limits", self._limits),
            web.post(f"{BASE}/processes/stop", self._stop),
            web.get(f"{BASE}/states", self._records),
            web.get(f"{BASE}/logs", self._logs),
            web.get(f"{BASE}/egress", self._egress),
            web.put(f"{BASE}/ports/{{name}}/opt-in", self._opt_in),
            web.get(f"{BASE}/calls", self._calls),
            web.get(f"{BASE}/header-links", self._header_links),
        ]

    async def _agent(self, request: web.Request) -> tuple[Agent, StatusParts]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        agent = await parts.reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        return agent, parts

    async def _state(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        with _errors():
            found = dict(await parts.monitor.read(agent.id))
        listening = found.pop("listening")
        origin = await parts.machine.origin_port(agent.id)
        hooks = await parts.machine.hook_secrets(agent.id)
        ports = [
            {
                "name": p["name"],
                "mode": p["mode"],
                "port": p["port"],
                "title": p["title"],
                "path": p["path"],
                "state": p["state"],
                "methods": p.get("methods"),
                # True: linked peers can call the api port. None: another mode.
                "peers": p.get("peers"),
                # How a call shows the secret of a webhook port, never the secret.
                "secret": hooks.get(p["name"]) if p["mode"] == "webhook" else None,
                "url": _url(request, origin, p),
                # True: a program of the machine listens there. None: the app
                # could not read it.
                "listening": None if listening is None else p["port"] in listening,
            }
            for p in await parts.machine.open_ports(agent.id)
        ]
        status = await parts.machine.status(agent.id, found["state"])
        data = {
            **found,
            "enabled": agent.enabled,
            # The sensor shows "error": the machine is off after a crash or a
            # start that failed.
            "fault": status.value == "error" and found["state"] != "running",
            "held": status.held,
            "failed": status.failed,
            "failed_error": status.error,
            "ports": ports,
        }
        return json_response(data, headers=HEADERS)

    async def _limits(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        found = await parts.machine.limit_facts(agent.id)
        if found is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        return json_response(found, headers=HEADERS)

    async def _stop(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        try:
            body = await request.json()
        except ValueError as err:
            raise ApiError(400, "invalid_body", "the body is not JSON") from err
        if (
            not isinstance(body, dict)
            or set(body) != {"pid", "started"}
            or any(type(v) is not int or not 0 <= v < _MAX_ID for v in body.values())
        ):
            raise ApiError(400, "invalid_body", "give the command PID and start time")
        try:
            with _errors():
                async with audited(
                    parts.audit, agent, "stop_command", "machine", body, MACHINE_ORIGIN
                ):
                    await parts.monitor.stop(agent.id, body["pid"], body["started"])
        except RequestError as err:
            raise ApiError(
                409 if err.code in {"command_changed", "machine_not_running"} else 503,
                err.code,
                err.message,
            ) from err
        return json_response({"stopped": True}, headers=HEADERS)

    async def _step(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        try:
            body: Any = await request.json()
        except ValueError as err:
            raise ApiError(400, "invalid_body", "the body is not JSON") from err
        action = body.get("action") if isinstance(body, dict) else None
        if action not in ACTIONS:
            raise ApiError(400, "invalid_body", "action must be stop, start or restart")
        await parts.machine.step(agent.id, cast("Action", action))
        return json_response({"action": action}, status=202, headers=HEADERS)

    async def _records(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        limit = _number(request, "limit", DEFAULT_RECORDS, MAX_RECORDS)
        before = _number(request, "before", None, _MAX_ID)
        found = await parts.machine.state_records(
            agent.id, limit or DEFAULT_RECORDS, before
        )
        return json_response({"items": [r.to_json() for r in found]}, headers=HEADERS)

    async def _egress(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        limit = _number(request, "limit", DEFAULT_RECORDS, MAX_RECORDS)
        before = _number(request, "before", None, _MAX_ID)
        refused = request.query.get("refused")
        if refused not in {None, "true", "false"}:
            raise ApiError(400, "invalid_query", "refused must be true or false")
        found = await parts.machine.egress_records(
            agent.id,
            limit or DEFAULT_RECORDS,
            before,
            refused=None if refused is None else refused == "true",
        )
        return json_response(found, headers=HEADERS)

    async def _opt_in(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        try:
            body: Any = await request.json()
        except ValueError as err:
            raise ApiError(400, "invalid_body", "the body is not JSON") from err
        if not isinstance(body, dict) or not isinstance(body.get("open"), bool):
            raise ApiError(400, "invalid_body", "open must be true or false")
        try:
            found = await parts.machine.decide_port(
                agent.id, request.match_info["name"], body, open_port=body["open"]
            )
        except PortError as err:
            status = {"not_found": 404, "conflict": 409}.get(err.code, 400)
            raise ApiError(status, err.code, err.message) from err
        return json_response(found, headers=HEADERS)

    async def _header_links(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        links = await parts.machine.header_links(agent.id)
        origin = await parts.machine.origin_port(agent.id)
        for link in links:
            if link["port"] is None:
                continue
            if link["state"] == "active":
                port = {"mode": "ui", "name": link["port"], "path": link["path"]}
                link["url"] = _url(request, origin, port)
            if link["url"] is None:
                link["state"] = "off"
        return json_response({"links": links}, headers=HEADERS)

    async def _calls(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        kind = request.query.get("kind")
        if kind not in {None, "webhook", "a2a"}:
            raise ApiError(400, "invalid_query", "kind must be webhook or a2a")
        limit = _number(request, "limit", DEFAULT_RECORDS, MAX_RECORDS)
        before = _number(request, "before", None, _MAX_ID)
        found = await parts.machine.port_calls(
            agent.id, kind, limit or DEFAULT_RECORDS, before
        )
        return json_response({"items": found}, headers=HEADERS)

    async def _logs(self, request: web.Request) -> web.Response:
        agent, parts = await self._agent(request)
        query = request.query
        try:
            async with watched(request):
                with _errors():
                    found = await parts.logs.read(
                        agent.id,
                        query.get("level", "info"),
                        query.get("after"),
                        query.get("source"),
                    )
        except TimeoutError as err:
            raise ApiError(504, "timeout", "the browser went away") from err
        return json_response(found, headers=HEADERS)


def _url(request: web.Request, origin: int | None, port: dict[str, Any]) -> str | None:
    """The address of a ui or api port on the sandbox origin of the agent, from
    the host of the request: the address that the browser of the operator
    uses."""
    if origin is None or port["mode"] not in {"ui", "api"}:
        return None
    host = hostname(request.host)
    return f"{ui_scheme(request)}://{host}:{origin}/{port['name']}{port['path']}"


def _number(
    request: web.Request, name: str, default: int | None, largest: int
) -> int | None:
    text = request.query.get(name)
    if text is None:
        return default
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= largest:
        raise ApiError(400, "invalid_query", f"{name} must be from 1 to {largest}")
    return int(text)


@contextlib.contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except BrowseError as err:
        raise ApiError(
            STATUS.get(err.code, 502), err.code, err.message, err.details
        ) from err
    except TimeoutError as err:
        raise ApiError(504, "timeout", "Incus did not answer in time") from err
    except (IncusError, MachineError, ClientError, OSError) as err:
        raise ApiError(
            502, "incus_error", "Incus could not tell the state of the machine"
        ) from err
