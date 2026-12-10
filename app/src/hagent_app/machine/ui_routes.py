"""The channel routes of the ports (design-machine section 5.6).
``ui.py`` holds the service.

The paths ``/ui/events``, ``/ui/thread`` and ``/ui/pins`` of the first
spec are removed (TASK-210.16): they answer ``not_supported``. The chat
goes through ``/messages`` and ``/inbox``.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.ports import PortError
from hagent_app.machine.ui import MachineUi

type ErrorResponse = Callable[..., web.Response]
type AgentOf = Callable[[web.Request], str]


class UiRoutes:
    """``/ports`` and ``/ports/<name>``; ``/ui/...`` answers
    ``not_supported``.

    ``error`` builds a hagent error response (``channel.channel_error``).
    ``agent_of`` gives the agent of the socket of a request.
    """

    def __init__(self, ui: MachineUi, error: ErrorResponse, agent_of: AgentOf) -> None:
        self._ui = ui
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/ports", self._ports)
        app.router.add_put("/ports/{name}", self._put_port)
        app.router.add_delete("/ports/{name}", self._delete_port)
        app.router.add_route("*", "/ports{tail:.*}", self._ports_other)
        app.router.add_route("*", "/ui{tail:.*}", self._removed)

    async def _ports(self, request: web.Request) -> web.Response:
        found = await self._ui.ports(self._agent_of(request))
        return json_response({"ports": found})

    async def _put_port(self, request: web.Request) -> web.Response:
        try:
            body = await request.json(loads=json.loads)
        except ValueError:
            return self._error("bad_request", "the body is not JSON")
        try:
            created, port = await self._ui.put_port(
                self._agent_of(request), request.match_info["name"], body
            )
        except PortError as err:
            status = 501 if err.code == "not_supported" else None
            return self._error(err.code, err.message, status=status)
        return json_response(port, status=201 if created else 200)

    async def _delete_port(self, request: web.Request) -> web.Response:
        found = await self._ui.delete_port(
            self._agent_of(request), request.match_info["name"]
        )
        if not found:
            return self._error("not_found", "no port with this name")
        return web.Response(status=204)

    async def _ports_other(self, request: web.Request) -> web.Response:
        return self._error(
            "bad_request", f"{request.method} {request.path} is not a ports request"
        )

    async def _removed(self, request: web.Request) -> web.Response:
        return self._error(
            "not_supported",
            f"{request.path} is removed: post to /messages and read /inbox",
        )
