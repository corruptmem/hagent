"""The management API of the MCP Apps views of a machine agent
(design-machine section 9, TASK-210.5).

- ``GET /api/agents/<id>/machine/view`` gives the address of the sandbox
  proxy page of the agent, with a token for the UI origin of the request.
- ``POST /api/agents/<id>/machine/mcp`` sends one MCP request of a view
  (``tools/call`` or ``resources/read``) to the ``mcp`` port of the agent.
  The audit log records each request.

The UI origin is the address that the browser uses for the UI: the ``Host`` of
the request, and ``https`` when ``ingress.ui_origins`` says so (``ui_scheme``).
A reverse proxy must keep the ``Host`` header.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.ingress.origin import ui_scheme
from hagent_app.machine.endpoint import EndpointBusyError, EndpointError
from hagent_app.machine.origins import PROXY_PATH, OriginError, valid_ui_origin
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.endpoint import Endpoints
    from hagent_app.machine.origins import SandboxOrigins
    from hagent_app.tools.audit import AuditLog

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine"
VIEW_METHODS = frozenset({"tools/call", "resources/read"})
MAX_BODY = 1024 * 1024


class ViewRoutes:
    """The view routes. ``parts`` gives the running parts of the machine
    harness, or ``None`` while it does not run."""

    def __init__(
        self,
        parts: Callable[[], tuple[AgentReader, SandboxOrigins, Endpoints] | None],
        audit: Callable[[], AuditLog | None],
    ) -> None:
        self._parts = parts
        self._audit = audit

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(f"{BASE}/view", self._view),
            web.post(f"{BASE}/mcp", self._mcp),
        ]

    async def _agent(
        self, request: web.Request
    ) -> tuple[Any, SandboxOrigins, Endpoints]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        reader, origins, endpoints = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "no machine agent with this ID")
        return agent, origins, endpoints

    async def _view(self, request: web.Request) -> web.Response:
        agent, origins, _ = await self._agent(request)
        scheme = ui_scheme(request)
        ui_origin = f"{scheme}://{request.host}"
        if not valid_ui_origin(ui_origin):
            raise ApiError(400, "bad_request", "the Host header is not valid")
        try:
            port = await origins.port(agent.id)
        except OriginError as err:
            raise ApiError(503, "origin_unavailable", str(err)) from err
        token = origins.tokens.make(agent.id, ui_origin)
        origin = f"{scheme}://{hostname(request.host)}:{port}"
        return json_response(
            {
                "agent_id": agent.id,
                "origin": origin,
                "proxy_url": f"{origin}{PROXY_PATH}?t={quote(token)}",
            }
        )

    async def _mcp(self, request: web.Request) -> web.Response:
        agent, _, endpoints = await self._agent(request)
        if request.content_length is not None and request.content_length > MAX_BODY:
            raise ApiError(413, "too_large", "the request is too large")
        body = await read_json(request)
        method, params = _request(body)
        audit = self._audit()
        if audit is None:
            raise ApiError(503, "audit_unavailable", "the audit log does not run")
        call = AuditCall(
            agent.id,
            agent.version,
            None,
            f"view.{method}",
            "view",
            {"method": method, "params": params},
            MACHINE_ORIGIN,
        )
        row = await audit.begin(call)
        try:
            result = await endpoints.mcp(agent.id, method, params)
        except EndpointBusyError as err:
            await audit.finish(row, "error", error=str(err))
            raise ApiError(503, "machine_busy", str(err)) from err
        except EndpointError as err:
            await audit.finish(row, "error", error=str(err))
            raise ApiError(502, "agent_error", str(err)) from err
        await audit.finish(row, "ok")
        return json_response({"result": result})


def _request(body: Any) -> tuple[str, Mapping[str, Any]]:
    if not isinstance(body, Mapping):
        raise ApiError(400, "bad_request", "the body must be a JSON object")
    method = body.get("method")
    if method not in VIEW_METHODS:
        methods = ", ".join(sorted(VIEW_METHODS))
        raise ApiError(400, "bad_request", f"method must be one of: {methods}")
    params = body.get("params") or {}
    if not isinstance(params, Mapping):
        raise ApiError(400, "bad_request", "params must be a JSON object")
    return str(method), params


def hostname(host: str) -> str:
    """The host of a ``Host`` header without its port."""
    if host.startswith("["):
        return host[: host.index("]") + 1]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host
