"""The channel routes that change a note (design-machine section 5.19, TASK-291).

- ``PUT /notes/<target>`` with ``{"text", "seen"}`` writes the note of an entity or a
  device. The target is the entity ID or the device ID.
- ``DELETE /notes/<target>?seen=`` deletes it.

``seen`` is the ``note_version`` that the agent read in the directory. It names the text
and the thing. Each call runs the tool ``notes.set`` through the executor, which refuses
an agent with no ``tools.notes`` before the tool reaches HA. The directory reads the
notes, so there is no read here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json
from hagent_app.machine.ha_api import HAFailure
from hagent_app.tools.audit import MACHINE_ORIGIN
from hagent_app.tools.base import ToolContext
from hagent_app.tools.scope import REGISTRY_CHANGING

if TYPE_CHECKING:
    from hagent_app.machine.ha_api import HAGateway, HAServices
    from hagent_app.tools.base import ToolResult

# The channel code (section 4.2) of each error code of the executor.
CODES: Mapping[str, str] = {
    "tool_off": "scope_denied",
    "invalid_arguments": "bad_request",
    "invalid_note": "bad_request",
    "not_found": "not_found",
    "conflict": "conflict",
    "request_changed": "conflict",
    "registry_unavailable": "ha_unavailable",
    REGISTRY_CHANGING: "ha_unavailable",
    "unavailable": "not_supported",
}
NO_RIGHT = (
    "you may not change notes. Ask the operator with a request of the kind notes "
    "(hagent-cli request create-notes)"
)


class NoteRoutes:
    """``/notes/...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        services: HAServices,
        gateway: HAGateway,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._s = services
        self._gateway = gateway
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_put("/notes/{target}", self._put)
        app.router.add_delete("/notes/{target}", self._delete)

    async def _put(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) != {"text", "seen"}:
            msg = "the body is a JSON object with text and seen"
            return self._error("bad_request", msg)
        if isinstance(body["text"], str) and not body["text"].strip():
            return self._error("bad_request", "the text is empty; delete the note")
        return await self._set(request, body)

    async def _delete(self, request: web.Request) -> web.Response:
        seen = request.query.get("seen")
        if seen is None or set(request.query) != {"seen"}:
            return self._error("bad_request", "the query has seen, and nothing else")
        return await self._set(request, {"text": "", "seen": seen})

    async def _set(self, request: web.Request, args: dict[str, Any]) -> web.Response:
        agent_id = self._agent_of(request)
        try:
            self._gateway.count(agent_id)
        except HAFailure as err:
            return self._error(err.code, err.message, retry_after=1.0)
        agent = await self._s.reader.get(agent_id)
        if agent is None:
            return self._error("not_found", "the agent does not exist")
        executor = self._s.executor()
        if executor is None:
            return self._error("ha_unavailable", "the tools do not run yet")
        args["target"] = request.match_info["target"]
        context = ToolContext(agent, origin=MACHINE_ORIGIN)
        result = await executor.execute(context, "notes.set", args)
        if result.ok:
            return json_response(result.data)
        return self._refusal(result)

    def _refusal(self, result: ToolResult) -> web.Response:
        code = result.error_code or "tool_error"
        message = result.error or code
        if code == "tool_off":
            message = NO_RIGHT
        away = code == "ha_error" and not self._s.ha.connected
        channel = "ha_unavailable" if away else CODES.get(code, "upstream_error")
        return self._error(channel, message)
