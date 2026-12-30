"""The channel routes of the automations (design-machine section 5.17,
TASK-290).

- ``GET /automations``: the tool ``automation.list``.
- ``GET /automations/<entity_id>``: the tool ``automation.get``.
- ``POST /automations/<entity_id>/run``: the tool ``automation.run``.
- ``POST /automations``: a new automation (``automations.py``).
- ``PUT /automations/<entity_id>``: a changed automation.

The first three go through the tool executor with the origin ``machine``. So a
call of an agent without the right never reaches HA. No route deletes an
automation, and no route approves one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json
from hagent_app.machine.grants import RequestError
from hagent_app.tools.audit import MACHINE_ORIGIN
from hagent_app.tools.base import ToolContext

if TYPE_CHECKING:
    from hagent_app.machine.automations import Automations
    from hagent_app.tools.executor import ToolExecutor

# The channel code (section 4.2) of each error code of the executor. Each
# other code is ``scope_denied``.
CODES: Mapping[str, str] = {
    "invalid_arguments": "bad_request",
    "not_found": "not_found",
    "too_large": "too_large",
    "unavailable": "ha_unavailable",
    "ha_error": "upstream_error",
    "audit_failed": "upstream_error",
    "tool_error": "upstream_error",
    "check_failed": "upstream_error",
}
_ONE = "/automations/{entity_id}"


class AutomationRoutes:
    """``/automations...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        automations: Automations,
        executor: Callable[[], ToolExecutor | None],
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._automations = automations
        self._executor = executor
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/automations", self._list)
        app.router.add_post("/automations", self._post)
        app.router.add_get(_ONE, self._get)
        app.router.add_put(_ONE, self._put)
        app.router.add_post(f"{_ONE}/run", self._run)

    def _refused(self, err: RequestError) -> web.Response:
        retry = 60.0 if err.code == "rate_limited" else None
        return self._error(err.code, err.message, retry_after=retry)

    async def _call(
        self, request: web.Request, tool: str, args: Mapping[str, Any]
    ) -> web.Response:
        agent_id = self._agent_of(request)
        parts = self._automations.parts
        try:
            parts.count(agent_id)
        except RequestError as err:
            return self._refused(err)
        agent = await parts.reader.get(agent_id)
        if agent is None:
            return self._error("not_found", "the agent does not exist")
        executor = self._executor()
        if executor is None:
            return self._error("ha_unavailable", "the tools do not run yet")
        ctx = ToolContext(agent, origin=MACHINE_ORIGIN)
        result = await executor.execute(ctx, tool, args)
        if result.ok:
            return json_response(result.data)
        code = result.error_code or "scope_denied"
        message = result.error or code
        channel_code = CODES.get(code, "scope_denied")
        if channel_code == "scope_denied" and code != channel_code:
            message = f"{code}: {message}"
        return self._error(channel_code, message)

    async def _list(self, request: web.Request) -> web.Response:
        return await self._call(request, "automation.list", {})

    async def _get(self, request: web.Request) -> web.Response:
        args = {"entity_id": request.match_info["entity_id"]}
        return await self._call(request, "automation.get", args)

    async def _run(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        if (
            not isinstance(body, dict)
            or not body.keys() <= {"action", "skip_condition"}
            or not isinstance(body.get("action"), str)
            or body["action"] not in {"turn_on", "turn_off", "trigger"}
            or not isinstance(body.get("skip_condition", True), bool)
        ):
            return self._error(
                "bad_request", "the body must be an object with the field action"
            )
        args = {**body, "entity_id": request.match_info["entity_id"]}
        return await self._call(request, "automation.run", args)

    async def _submit(
        self, request: web.Request, entity_id: str | None
    ) -> web.Response:
        body = await read_json(request)
        try:
            found, new = await self._automations.submit(
                self._agent_of(request),
                entity_id,
                body,
                request.headers.get("traceparent"),
            )
        except RequestError as err:
            return self._refused(err)
        return json_response(found, status=201 if new else 200)

    async def _post(self, request: web.Request) -> web.Response:
        return await self._submit(request, None)

    async def _put(self, request: web.Request) -> web.Response:
        return await self._submit(request, request.match_info["entity_id"])
