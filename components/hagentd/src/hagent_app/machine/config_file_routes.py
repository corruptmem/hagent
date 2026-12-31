"""The channel routes of the config files of HA (design-machine section 5.20,
TASK-300).

- ``GET /config-files``: the tool ``config_files.list``.
- ``GET /config-files/<path>``: the tool ``config_files.get``.
- ``POST /config-files/changes``: a proposal (``config_files.py``).

The first two go through the tool executor with the origin ``machine``. So a
call of an agent without the right never reaches HA. No route approves a
change, and no route reloads or restarts HA.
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
    from hagent_app.machine.config_files import ConfigFileChanges
    from hagent_app.tools.executor import ToolExecutor

# The channel code (section 4.2) of each error code of the executor. Each other
# code is ``scope_denied``.
CODES: Mapping[str, str] = {
    "invalid_arguments": "bad_request",
    "bad_request": "bad_request",
    "not_found": "not_found",
    "too_large": "too_large",
    "unavailable": "ha_unavailable",
    "ha_unavailable": "ha_unavailable",
    "upstream_error": "upstream_error",
    "audit_failed": "upstream_error",
    "tool_error": "upstream_error",
    "check_failed": "upstream_error",
}


class ConfigFileRoutes:
    """``/config-files...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        changes: ConfigFileChanges,
        executor: Callable[[], ToolExecutor | None],
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._changes = changes
        self._executor = executor
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/config-files", self._list)
        app.router.add_post("/config-files/changes", self._post)
        app.router.add_get("/config-files/{path:.+}", self._get)

    def _refused(self, err: RequestError) -> web.Response:
        retry = 60.0 if err.code == "rate_limited" else None
        return self._error(err.code, err.message, retry_after=retry)

    async def _call(
        self, request: web.Request, tool: str, args: Mapping[str, Any]
    ) -> web.Response:
        agent_id = self._agent_of(request)
        parts = self._changes.parts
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
        return await self._call(request, "config_files.list", {})

    async def _get(self, request: web.Request) -> web.Response:
        args = {"path": request.match_info["path"]}
        return await self._call(request, "config_files.get", args)

    async def _post(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            found, new = await self._changes.submit(
                self._agent_of(request), body, request.headers.get("traceparent")
            )
        except RequestError as err:
            return self._refused(err)
        return json_response(found, status=201 if new else 200)
