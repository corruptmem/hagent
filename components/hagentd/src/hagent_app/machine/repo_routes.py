"""The channel routes of the machine repositories (design-machine section
21, TASK-241.7). ``repos.py`` holds the service.

The machine registers, reads and removes its own repositories, and asks for
a sync. No route sets or shows a remote: only the operator sets it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json
from hagent_app.machine.repos import RepoError

if TYPE_CHECKING:
    from hagent_app.machine.repos import MachineRepos

_ONE = "/self/repos/{name}"


class RepoRoutes:
    """``/self/repos...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        repos: MachineRepos,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._repos = repos
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/self/repos", self._list)
        app.router.add_get(_ONE, self._get)
        app.router.add_put(_ONE, self._put)
        app.router.add_delete(_ONE, self._delete)
        app.router.add_post(_ONE + "/sync", self._sync)

    def _refused(self, err: RepoError) -> web.Response:
        return self._error(err.code, err.message)

    async def _list(self, request: web.Request) -> web.Response:
        found = await self._repos.channel_list(self._agent_of(request))
        return json_response({"repos": found})

    async def _get(self, request: web.Request) -> web.Response:
        try:
            found = await self._repos.channel_get(
                self._agent_of(request), request.match_info["name"]
            )
        except RepoError as err:
            return self._refused(err)
        return json_response(found)

    async def _put(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            found, new = await self._repos.register(
                self._agent_of(request), request.match_info["name"], body
            )
        except RepoError as err:
            return self._refused(err)
        return json_response(found, status=201 if new else 200)

    async def _delete(self, request: web.Request) -> web.Response:
        try:
            await self._repos.unregister(
                self._agent_of(request), request.match_info["name"]
            )
        except RepoError as err:
            return self._refused(err)
        return web.Response(status=204)

    async def _sync(self, request: web.Request) -> web.Response:
        try:
            found = await self._repos.ask_sync(
                self._agent_of(request), request.match_info["name"]
            )
        except RepoError as err:
            return self._refused(err)
        return json_response(found, status=202)
