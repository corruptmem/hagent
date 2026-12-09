"""The channel routes of the ports and the operator chat
(design-machine sections 5.6 and 5.7). ``ui.py`` holds the services."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine import agui
from hagent_app.machine.ports import PortError
from hagent_app.machine.ui import AgentRunLimitError, MachineUi

type ErrorResponse = Callable[..., web.Response]
type AgentOf = Callable[[web.Request], str]


class UiRoutes:
    """``/ports``, ``/ports/<name>``, ``/ui/thread`` and ``/ui/events``.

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
        app.router.add_get("/ui/thread", self._thread)
        app.router.add_post("/ui/events", self._events)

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

    async def _thread(self, request: web.Request) -> web.Response:
        return json_response(await self._ui.thread(self._agent_of(request)))

    async def _events(self, request: web.Request) -> web.Response:
        """One run that the agent starts: an SSE stream or a JSON array of
        AG-UI events."""
        kind = request.content_type
        events: AsyncIterator[Any]
        if kind == "text/event-stream":
            events = agui.read_sse(agui.stream_lines(request.content))
        elif kind == "application/json":
            try:
                body = await request.json(loads=json.loads)
            except ValueError:
                return self._error("bad_request", "the body is not JSON")
            if not isinstance(body, list):
                return self._error("bad_request", "the body must be a JSON array")
            events = _items(body)
        else:
            return self._error(
                "bad_request", "send text/event-stream or a JSON array of events"
            )
        try:
            run_id = await self._ui.agent_run(self._agent_of(request), events)
        except agui.EventError as err:
            return self._error("bad_request", str(err))
        except AgentRunLimitError as err:
            return self._error("rate_limited", str(err), retry_after=60)
        return json_response({"run_id": run_id})


async def _items(items: list[Any]) -> AsyncIterator[Any]:
    for item in items:
        yield item
