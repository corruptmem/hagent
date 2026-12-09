"""The channel routes of the versions and the backup exclusions
(design-machine section 5.8). ``versions.py`` holds the service.

The agent saves a version and reads the list. Only the operator reverts
or removes a version: the channel has no route for it.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.export import ExcludeError, parse_exclude
from hagent_app.machine.versions import MachineVersions, VersionError

type ErrorResponse = Callable[..., web.Response]
type AgentOf = Callable[[web.Request], str]


class VersionRoutes:
    """``/versions`` and ``/backup``."""

    def __init__(
        self, versions: MachineVersions, error: ErrorResponse, agent_of: AgentOf
    ) -> None:
        self._versions = versions
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/versions", self._list)
        app.router.add_post("/versions", self._save)
        app.router.add_route("*", "/versions{tail:.*}", self._other)
        app.router.add_get("/backup", self._get_backup)
        app.router.add_put("/backup", self._put_backup)
        app.router.add_route("*", "/backup{tail:.*}", self._other)

    async def _list(self, request: web.Request) -> web.Response:
        found = await self._versions.listing(self._agent_of(request))
        body = found.to_json()
        # The agent sees no mount state of the operator screen.
        body.pop("broken_mounted", None)
        for version in body["versions"]:
            version.pop("mounted", None)
        return json_response(body)

    async def _save(self, request: web.Request) -> web.Response:
        label = ""
        if request.can_read_body:
            try:
                body = await request.json(loads=json.loads)
            except ValueError:
                return self._error("bad_request", "the body is not JSON")
            if not isinstance(body, dict) or set(body) - {"label"}:
                return self._error("bad_request", 'the body must be {"label": "..."}')
            raw = body.get("label", "")
            if not isinstance(raw, str):
                return self._error("bad_request", "label must be a string")
            label = raw
        try:
            version = await self._versions.save(self._agent_of(request), "agent", label)
        except VersionError as err:
            retry = 3600.0 if err.code == "rate_limited" else None
            return self._error(err.code, err.message, retry_after=retry)
        body = version.to_json()
        body.pop("mounted", None)
        return json_response(body, status=201)

    async def _get_backup(self, request: web.Request) -> web.Response:
        found = await self._versions.exclude(self._agent_of(request))
        return json_response({"exclude": found})

    async def _put_backup(self, request: web.Request) -> web.Response:
        try:
            body = await request.json(loads=json.loads)
        except ValueError:
            return self._error("bad_request", "the body is not JSON")
        try:
            patterns = parse_exclude(body)
        except ExcludeError as err:
            return self._error("bad_request", str(err))
        await self._versions.put_exclude(self._agent_of(request), patterns)
        return json_response({"exclude": patterns})

    async def _other(self, request: web.Request) -> web.Response:
        return self._error(
            "not_supported",
            f"{request.method} {request.path} is not open to the agent; "
            "only the operator reverts or removes a version",
            status=405,
        )
