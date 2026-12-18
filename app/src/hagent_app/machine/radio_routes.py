"""The channel routes of the radio store (design-machine section 5.12,
TASK-254.3).

- ``GET /radio/scanners``: ``radio.list_scanners``.
- ``GET /radio/devices``: ``radio.list_devices``. The query holds the
  filters (``since``, ``identity``, ``resolved``, ``manufacturer``,
  ``scanner``, ``area``, ``limit``).
- ``GET /radio/devices/<address>``: ``radio.get_device``. An unknown
  address gives ``{"found": false, "address": ...}``, as the tool does.
  ``not_found`` means that the agent of the socket does not exist.
- ``GET /radio/history``: ``radio.get_history``. The query holds its
  arguments (``since``, ``until``, ``device``, ``scanner``, ``resolution``,
  ``bucket_minutes``, ``limit``).
- ``GET /radio/present``: ``radio.list_present``.

A query key can come once only: a repeated key is ``bad_request``.

Each route runs the tool of the same name through the tool executor with
the origin ``machine``, so the rules are the same as for the tools (design
section 8): the executor refuses each call of an agent whose definition
does not turn on the group ``radio`` before the tool reads the store. The
agent is the agent of the socket (section 3.1), with its current
definition. Each call gets an audit row, as each HA read of the channel
does. The answer is the ``data`` of the tool result: the same cut
(``truncated: true``) and the same limits.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.tools.audit import MACHINE_ORIGIN
from hagent_app.tools.base import ToolContext

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.tools.executor import ToolExecutor

# The channel code (section 4.2) of each error code of the executor. Each
# other code is ``scope_denied``.
CODES: Mapping[str, str] = {
    "invalid_arguments": "bad_request",
    "unavailable": "radio_unavailable",
    "audit_failed": "upstream_error",
    "tool_error": "upstream_error",
    "check_failed": "upstream_error",
}


@dataclass(frozen=True, slots=True)
class RadioChannel:
    """The app services of the radio routes. ``executor`` returns ``None``
    while the tools do not run."""

    reader: AgentReader
    executor: Callable[[], ToolExecutor | None]


class RadioRoutes:
    """``/radio/...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        radio: RadioChannel,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._radio = radio
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/radio/scanners", self._scanners)
        app.router.add_get("/radio/devices", self._devices)
        app.router.add_get("/radio/devices/{address}", self._device)
        app.router.add_get("/radio/history", self._history)
        app.router.add_get("/radio/present", self._present)

    async def _call(
        self, request: web.Request, tool: str, args: Mapping[str, Any]
    ) -> tuple[Any, web.Response | None]:
        agent = await self._radio.reader.get(self._agent_of(request))
        if agent is None:
            return None, self._error("not_found", "the agent does not exist")
        executor = self._radio.executor()
        if executor is None:
            return None, self._error("radio_unavailable", "the tools do not run yet")
        ctx = ToolContext(agent, origin=MACHINE_ORIGIN)
        result = await executor.execute(ctx, tool, args)
        if result.ok:
            return result.data, None
        code = result.error_code or "scope_denied"
        message = result.error or code
        channel_code = CODES.get(code, "scope_denied")
        if channel_code == "scope_denied":
            # As ``ha_api._result``: the executor code names the refusal.
            message = f"{code}: {message}"
        return None, self._error(channel_code, message)

    async def _answer(
        self, request: web.Request, tool: str, extra: Mapping[str, Any] | None = None
    ) -> web.Response:
        repeated = sorted(
            {key for key in request.query if len(request.query.getall(key)) > 1}
        )
        if repeated:
            return self._error(
                "bad_request", f"a query key can come once only: {', '.join(repeated)}"
            )
        args = {**request.query, **(extra or {})}
        data, refusal = await self._call(request, tool, args)
        return refusal if refusal is not None else json_response(data)

    async def _scanners(self, request: web.Request) -> web.Response:
        return await self._answer(request, "radio.list_scanners")

    async def _devices(self, request: web.Request) -> web.Response:
        return await self._answer(request, "radio.list_devices")

    async def _device(self, request: web.Request) -> web.Response:
        address = request.match_info["address"]
        return await self._answer(request, "radio.get_device", {"address": address})

    async def _history(self, request: web.Request) -> web.Response:
        return await self._answer(request, "radio.get_history")

    async def _present(self, request: web.Request) -> web.Response:
        return await self._answer(request, "radio.list_present")
