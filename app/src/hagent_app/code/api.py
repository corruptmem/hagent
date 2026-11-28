"""The management routes of code agents.

``GET api/agents/{agent_id}/shadow/writes`` lists the would-be writes of a
code agent in shadow mode (design-code-first 16, task-66.7), newest first.
The rows exist only in hagent (``tools/shadow.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.http.errors import ApiError
from hagent_app.tools.shadow import (
    DEFAULT_LIST,
    KINDS,
    MAX_LIST,
    ShadowLog,
    ShadowQuery,
)

if TYPE_CHECKING:
    from hagent_app.storage import Database

_ID = "{agent_id:[a-f0-9]{32}}"
SHADOW_WRITES = f"/api/agents/{_ID}/shadow/writes"
_MAX_TEXT = 64


def _time(request: web.Request, name: str) -> str | None:
    """An ISO time of the query, in UTC, in the form of the stored times."""
    text = request.query.get(name)
    if text is None or text == "":
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError as err:
        raise ApiError(400, "invalid_query", f"{name} must be an ISO time") from err
    if value.tzinfo is None:
        raise ApiError(400, "invalid_query", f"{name} needs a time zone offset")
    return value.astimezone(UTC).isoformat()


def _int(request: web.Request, name: str, low: int, high: int) -> int | None:
    text = request.query.get(name)
    if text is None:
        return None
    try:
        value = int(text)
    except ValueError:
        value = low - 1
    if not low <= value <= high:
        raise ApiError(400, "invalid_query", f"{name} must be {low} to {high}")
    return value


def shadow_query(request: web.Request, agent_id: str) -> ShadowQuery:
    """The filters of the query string."""
    kind = request.query.get("kind")
    if kind is not None and kind not in KINDS:
        raise ApiError(400, "invalid_query", f"unknown kind {kind!r}")
    invocation_id = request.query.get("invocation_id") or None
    if invocation_id is not None and len(invocation_id) > _MAX_TEXT:
        raise ApiError(400, "invalid_query", "invocation_id is too long")
    limit = _int(request, "limit", 1, MAX_LIST)
    return ShadowQuery(
        agent_id=agent_id,
        since=_time(request, "since"),
        until=_time(request, "until"),
        kind=kind,
        invocation_id=invocation_id,
        before=_int(request, "before", 1, 2**63 - 1),
        limit=DEFAULT_LIST if limit is None else limit,
    )


class CodeApi:
    """The routes. ``db`` gives the database after the app start."""

    def __init__(self, db: Callable[[], Database | None]) -> None:
        self._db = db

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [web.get(SHADOW_WRITES, self.shadow_writes)]

    def _database(self) -> Database:
        db = self._db()
        if db is None:
            raise ApiError(503, "not_ready", "the app is starting")
        return db

    async def shadow_writes(self, request: web.Request) -> web.Response:
        """The would-be writes of one agent, newest first."""
        db = self._database()
        agent_id = request.match_info["agent_id"]
        query = shadow_query(request, agent_id)
        found = await db.run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        writes = await ShadowLog(db).list(query)
        return web.json_response({"writes": writes})
