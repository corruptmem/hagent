"""The channel routes of a planned shutdown (TASK-288, design-machine section
5.15). ``maintenance/service.py`` holds the service.

- ``GET /shutdown``: the planned shutdown, or the state ``none``.
- ``POST /shutdown/ready``: the agent finished its preparation for the shutdown
  ``shutdown_id``. Optional.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json


class ShutdownError(Exception):
    """A refused call, with a code of section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ShutdownPort(Protocol):
    """The planned shutdown as an agent sees it (``Maintenance``)."""

    async def for_agent(self, agent_id: str) -> dict[str, Any]:
        """The planned shutdown and what the agent said about it."""
        ...

    async def ready(self, agent_id: str, shutdown_id: Any, note: Any) -> dict[str, Any]:
        """The agent is ready for this shutdown. Raise ``ShutdownError``."""
        ...


class ShutdownRoutes:
    """``/shutdown...`` of the channel."""

    def __init__(
        self,
        shutdown: ShutdownPort,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._shutdown = shutdown
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/shutdown", self._get)
        app.router.add_post("/shutdown/ready", self._ready)

    async def _get(self, request: web.Request) -> web.Response:
        return json_response(await self._shutdown.for_agent(self._agent_of(request)))

    async def _ready(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) - {"shutdown_id", "note"}:
            return self._error("bad_request", "the body is {shutdown_id, note}")
        try:
            found = await self._shutdown.ready(
                self._agent_of(request), body.get("shutdown_id"), body.get("note")
            )
        except ShutdownError as err:
            return self._error(err.code, err.message)
        return json_response(found)
