"""The GitHub routes. ``docs/api.md`` ("GitHub connection") describes them.

No response, error text or change event holds the App ID, the client ID,
the private key, the installation ID or a token.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.github.client import GitHubError
from hagent_app.github.flow import FlowError
from hagent_app.http.errors import ApiError, json_response, read_json

if TYPE_CHECKING:
    from hagent_app.github.component import GitHubComponent

_BASE = "/api/github"
# The HTTP status of each flow error code. Each other code gives 400.
_STATUS = {
    "already_connected": 409,
    "not_connected": 409,
    "connection_changed": 409,
    "origin_required": 403,
    "foreign_return_url": 403,
}


def _flow_error(err: FlowError) -> ApiError:
    return ApiError(_STATUS.get(err.code, 400), err.code, err.message)


def _github_error(err: GitHubError) -> ApiError:
    return ApiError(502, err.code, err.message)


async def _body(request: web.Request) -> dict[str, Any]:
    body = await read_json(request) if request.can_read_body else {}
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    return body


class GitHubRoutes:
    """The routes of the GitHub connection."""

    def __init__(self, github: GitHubComponent) -> None:
        self._github = github

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(_BASE, self.show),
            web.delete(_BASE, self.disconnect),
            web.post(_BASE + "/connect", self.connect),
            web.post(_BASE + "/created", self.created),
            web.post(_BASE + "/install", self.install),
            web.post(_BASE + "/installed", self.installed),
        ]

    def _state(self) -> web.Response:
        return json_response(self._github.state())

    async def show(self, _request: web.Request) -> web.Response:
        return self._state()

    async def connect(self, request: web.Request) -> web.Response:
        body = await _body(request)
        try:
            found = self._github.connect(
                body.get("return_url"),
                request.headers.get("Origin"),
                body.get("organization"),
            )
        except FlowError as err:
            raise _flow_error(err) from None
        return json_response(found)

    async def created(self, request: web.Request) -> web.Response:
        body = await _body(request)
        try:
            found = await self._github.created(body.get("code"), body.get("state"))
        except FlowError as err:
            raise _flow_error(err) from None
        except GitHubError as err:
            raise _github_error(err) from None
        return json_response({**found, "github": self._github.state()})

    async def install(self, _request: web.Request) -> web.Response:
        try:
            found = self._github.install()
        except FlowError as err:
            raise _flow_error(err) from None
        return json_response(found)

    async def installed(self, request: web.Request) -> web.Response:
        body = await _body(request)
        try:
            await self._github.installed(body.get("installation_id"), body.get("state"))
        except FlowError as err:
            raise _flow_error(err) from None
        except GitHubError as err:
            raise _github_error(err) from None
        return self._state()

    async def disconnect(self, _request: web.Request) -> web.Response:
        await self._github.disconnect()
        return self._state()
