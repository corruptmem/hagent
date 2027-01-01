"""The management API of the MCP Apps views of a machine agent
(design-machine section 9, TASK-210.5, TASK-317).

- ``GET /api/agents/<id>/machine/view`` gives the address of the sandbox
  proxy page of the agent, with a token for the UI origin of the request.
- ``GET /api/agents/<id>/machine/messages/<message>/view`` gives the present
  page of the view of a message, with its stored input and result.
- ``POST /api/agents/<id>/machine/messages/<message>/view-call`` sends one MCP
  request of this view (``tools/call`` or ``resources/read``) to the ``mcp``
  port of the agent. The audit log records each request.

The UI origin is the address that the browser uses for the UI: the ``Host`` of
the request, and ``https`` when ``ingress.ui_origins`` says so (``ui_scheme``).
A reverse proxy must keep the ``Host`` header.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.ingress.origin import ui_scheme
from hagent_app.machine.origins import PROXY_PATH, OriginError, valid_ui_origin
from hagent_app.machine.views import MAX_CALL, ViewError, Views
from hagent_app.redact import dumps_clean
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.machine.origins import SandboxOrigins
    from hagent_app.tools.audit import AuditLog

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine"
MESSAGE = f"{BASE}/messages/{{message_id:post-[0-9a-f]{{32}}}}"

type ViewParts = tuple[AgentReader, SandboxOrigins, Views]

# The HTTP status of each refusal. The others are 400.
_STATUS = {
    "not_found": 404,
    "forbidden": 403,
    "agent_off": 409,
    "port_gone": 409,
    "machine_off": 409,
    "page_gone": 409,
    "too_large": 413,
    "rate_limited": 429,
    "no_answer": 502,
    "busy": 503,
}


class ViewRoutes:
    """The view routes. ``parts`` gives the running parts of the machine
    harness, or ``None`` while it does not run."""

    def __init__(
        self,
        parts: Callable[[], ViewParts | None],
        audit: Callable[[], AuditLog | None],
        secrets: Callable[[], Iterable[str]],
    ) -> None:
        self._secrets = secrets
        self._parts = parts
        self._audit = audit

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(f"{BASE}/view", self._view),
            web.get(f"{MESSAGE}/view", self._open),
            web.post(f"{MESSAGE}/view-call", self._call),
        ]

    async def _agent(self, request: web.Request) -> tuple[Agent, SandboxOrigins, Views]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        reader, origins, views = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "no machine agent with this ID")
        return agent, origins, views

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

    def _json(self, data: Any) -> web.Response:
        return json_response(text=dumps_clean(data, self._secrets()))

    async def _open(self, request: web.Request) -> web.Response:
        agent, _, views = await self._agent(request)
        try:
            page = await views.open(
                agent.id, request.match_info["message_id"], enabled=agent.enabled
            )
        except ViewError as err:
            raise _error(err) from err
        return self._json(page)

    async def _call(self, request: web.Request) -> web.Response:
        agent, _, views = await self._agent(request)
        if (request.content_length or 0) > MAX_CALL + 1024:
            raise ApiError(413, "too_large", "the request is too large")
        body = await read_json(request)
        audit = self._audit()
        if audit is None:
            raise ApiError(503, "audit_unavailable", "the audit log does not run")
        method = body.get("method") if isinstance(body, dict) else None
        known = method in {"tools/call", "resources/read"}
        message_id = request.match_info["message_id"]
        call = AuditCall(
            agent.id,
            agent.version,
            None,
            f"view.{method if known else 'other'}",
            "view",
            {"message_id": message_id, "request": body},
            MACHINE_ORIGIN,
        )
        row = await audit.begin(call)
        try:
            result = await views.call(agent.id, message_id, body, enabled=agent.enabled)
        except ViewError as err:
            await audit.finish(row, "error", error=err.message)
            raise _error(err) from err
        await audit.finish(row, "ok")
        return self._json({"result": result})


def _error(err: ViewError) -> ApiError:
    return ApiError(_STATUS.get(err.code, 400), err.code, err.message)


def hostname(host: str) -> str:
    """The host of a ``Host`` header without its port."""
    if host.startswith("["):
        return host[: host.index("]") + 1]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host
