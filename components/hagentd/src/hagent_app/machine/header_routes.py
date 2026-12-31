"""The channel routes of the header links (design-machine section 5.7.9).
``header.py`` holds the service."""

from __future__ import annotations

from collections.abc import Callable

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json
from hagent_app.machine.header import HeaderError, HeaderLinks

type ErrorResponse = Callable[..., web.Response]
type AgentOf = Callable[[web.Request], str]


class HeaderRoutes:
    """``/header/links`` and ``/header/links/<key>``. ``error`` and
    ``agent_of`` are as in ``UiRoutes``."""

    def __init__(
        self, links: HeaderLinks, error: ErrorResponse, agent_of: AgentOf
    ) -> None:
        self._links = links
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/header/links", self._list)
        app.router.add_put("/header/links/{key}", self._put)
        app.router.add_delete("/header/links/{key}", self._delete)

    async def _list(self, request: web.Request) -> web.Response:
        found = await self._links.get(self._agent_of(request))
        return json_response({"links": found})

    async def _put(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            created, link = await self._links.put(
                self._agent_of(request), request.match_info["key"], body
            )
        except HeaderError as err:
            return self._error(err.code, err.message)
        return json_response(link, status=201 if created else 200)

    async def _delete(self, request: web.Request) -> web.Response:
        found = await self._links.delete(
            self._agent_of(request), request.match_info["key"]
        )
        if not found:
            return self._error("not_found", "no header link with this key")
        return web.Response(status=204)
