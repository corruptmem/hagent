"""The channel routes of the directory (design-machine section 5.16, TASK-289).

``directory.Directory`` holds the rules. Each agent has these routes, also one with
no HA access. The routes only read.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.directory import DEFAULT_LIMIT, MAX_LIMIT, MAX_QUERY, Search
from hagent_app.machine.ha_api import HAFailure

if TYPE_CHECKING:
    from hagent_app.machine.directory import Directory

_PAGE = frozenset({"q", "limit", "offset"})
_MAX_OFFSET = 1_000_000


def _number(request: web.Request, name: str, default: int, low: int, high: int) -> int:
    text = request.query.get(name)
    if text is None:
        return default
    if not (text.isascii() and text.isdigit()) or not low <= int(text[:9]) <= high:
        raise HAFailure("bad_request", f"{name} is a number from {low} to {high}")
    return int(text[:9])


def parse_search(request: web.Request, *filters: str) -> Search:
    """The query of a list. Raise ``HAFailure`` for a wrong or unknown key: a typing
    error must not look like an empty answer."""
    query = request.query
    allowed = _PAGE | set(filters)
    for key in query:
        if key not in allowed:
            known = ", ".join(sorted(allowed))
            raise HAFailure("bad_request", f"unknown query key {key!r}; use {known}")
        if len(query.getall(key)) > 1:
            raise HAFailure("bad_request", f"the query key {key} can come once only")
        if len(query[key]) > MAX_QUERY:
            msg = f"{key} has more than {MAX_QUERY} characters"
            raise HAFailure("bad_request", msg)
    return Search(
        words=tuple(query.get("q", "").casefold().split()),
        limit=_number(request, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT),
        offset=_number(request, "offset", 0, 0, _MAX_OFFSET),
        **{name: query.get(name, "").strip() for name in filters},
    )


class DirectoryRoutes:
    """``/directory/...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        directory: Directory,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._directory = directory
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        r, d = app.router, self._directory
        r.add_get(
            "/directory/entities", self._list(d.entities, "domain", "area", "device")
        )
        r.add_get("/directory/entities/{entity_id}", self._one(d.entity, "entity_id"))
        r.add_get("/directory/devices", self._list(d.devices, "area", "integration"))
        r.add_get("/directory/devices/{device_id}", self._one(d.device, "device_id"))
        r.add_get("/directory/integrations", self._list(d.integrations))

    def _list(
        self, read: Callable[[str, Search], Awaitable[Any]], *filters: str
    ) -> Callable[[web.Request], Awaitable[web.Response]]:
        return self._handler(
            lambda request: read(
                self._agent_of(request), parse_search(request, *filters)
            )
        )

    def _one(
        self, read: Callable[[str, str], Awaitable[Any]], key: str
    ) -> Callable[[web.Request], Awaitable[web.Response]]:
        return self._handler(
            lambda request: read(self._agent_of(request), request.match_info[key])
        )

    def _handler(
        self, work: Callable[[web.Request], Awaitable[Any]]
    ) -> Callable[[web.Request], Awaitable[web.Response]]:
        async def run(request: web.Request) -> web.Response:
            try:
                return json_response(await work(request))
            except HAFailure as err:
                wait = 1.0 if err.code == "rate_limited" else None
                return self._error(err.code, err.message, retry_after=wait)

        return run
