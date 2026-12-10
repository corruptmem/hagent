"""The channel routes of the harness requests (design-machine section
5.10). ``requests.py`` holds the service.

The agent makes, reads and withdraws its own requests. The channel has no
route that decides one: only the management API does. No route calls HA.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.grants import RequestError
from hagent_app.machine.requests import Requests

_ONE = "/requests/{id:req-[0-9a-f]{32}}"


class RequestRoutes:
    """``/requests...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        requests: Requests,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._requests = requests
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_post("/requests", self._post)
        app.router.add_get("/requests", self._list)
        app.router.add_get(_ONE, self._get)
        app.router.add_delete(_ONE, self._withdraw)

    def _refused(self, err: RequestError) -> web.Response:
        retry = 60.0 if err.code == "rate_limited" else None
        return self._error(err.code, err.message, retry_after=retry)

    async def _post(self, request: web.Request) -> web.Response:
        try:
            body = await request.json(loads=json.loads)
        except ValueError:
            return self._error("bad_request", "the body is not JSON")
        try:
            found, new = await self._requests.create(
                self._agent_of(request), body, request.headers.get("traceparent")
            )
        except RequestError as err:
            return self._refused(err)
        return json_response(found, status=201 if new else 200)

    async def _list(self, request: web.Request) -> web.Response:
        state = request.query.get("state", "open")
        if state not in ("open", "all"):
            return self._error("bad_request", "state must be open or all")
        found = await self._requests.listed(
            self._agent_of(request), open_only=state == "open"
        )
        return json_response({"requests": found})

    async def _get(self, request: web.Request) -> web.Response:
        try:
            found = await self._requests.get(
                self._agent_of(request), request.match_info["id"]
            )
        except RequestError as err:
            return self._refused(err)
        return json_response(found)

    async def _withdraw(self, request: web.Request) -> web.Response:
        try:
            found = await self._requests.withdraw(
                self._agent_of(request), request.match_info["id"]
            )
        except RequestError as err:
            return self._refused(err)
        return json_response(found)
