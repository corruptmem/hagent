"""The management routes of code agents.

``GET api/agents/{agent_id}/shadow/writes`` lists the would-be writes of a
code agent in shadow mode (design-code-first 16, task-66.7), newest first.
The rows exist only in hagent (``tools/shadow.py``).

``GET api/agents/{agent_id}/wakes`` shows the wake state of a code agent
(TASK-66.8.1): the pending wake, the fix attempts of each blocked
fingerprint and of the 100 newest other ones, and the 20 newest turns
without their wakes. ``GET api/agents/{agent_id}/wakes/turns/{turn_id}``
shows one turn with its wake. ``POST api/agents/{agent_id}/wakes/unblock`` clears the
block of one fingerprint (design-code-first 12).

``POST api/agents/{agent_id}/conversation/new`` starts a new conversation
(TASK-88): the next turn sends no earlier message.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.harness.kinds import CODE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.tools.shadow import (
    DEFAULT_LIST,
    KINDS,
    MAX_LIST,
    ShadowLog,
    ShadowQuery,
)

if TYPE_CHECKING:
    from hagent_app.code.waker import Waker
    from hagent_app.storage import Database

_ID = "{agent_id:[a-f0-9]{32}}"
SHADOW_WRITES = f"/api/agents/{_ID}/shadow/writes"
WAKES = f"/api/agents/{_ID}/wakes"
UNBLOCK = f"/api/agents/{_ID}/wakes/unblock"
TURN = f"/api/agents/{_ID}/wakes/turns/{{turn_id:[0-9]{{1,18}}}}"
NEW_CONVERSATION = f"/api/agents/{_ID}/conversation/new"
STOP_TURN = f"/api/agents/{_ID}/conversation/stop"
_MAX_TEXT = 64
_MAX_FINGERPRINT = 1000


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

    def __init__(
        self,
        db: Callable[[], Database | None],
        waker: Callable[[], Waker | None] = lambda: None,
    ) -> None:
        self._db = db
        self._waker = waker

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [
            web.get(SHADOW_WRITES, self.shadow_writes),
            web.get(WAKES, self.wakes),
            web.get(TURN, self.turn),
            web.post(UNBLOCK, self.unblock),
            web.post(NEW_CONVERSATION, self.new_conversation),
            web.post(STOP_TURN, self.stop_turn),
        ]

    async def _code_agent(self, request: web.Request) -> str:
        db = self._database()
        agent_id = request.match_info["agent_id"]
        found = await db.run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        if not CODE.owns(found.definition):
            raise ApiError(409, "not_code_agent", "the agent is not a code agent")
        return agent_id

    def _wake_service(self) -> Waker:
        waker = self._waker()
        if waker is None:
            raise ApiError(503, "not_ready", "the app is starting")
        return waker

    async def wakes(self, request: web.Request) -> web.Response:
        """The wake state of one code agent."""
        agent_id = await self._code_agent(request)
        data = await self._wake_service().state(agent_id)
        return json_response(data)

    async def turn(self, request: web.Request) -> web.Response:
        """One turn of one code agent, with its wake."""
        agent_id = await self._code_agent(request)
        turn_id = int(request.match_info["turn_id"])
        data = await self._wake_service().turn(agent_id, turn_id)
        if data is None:
            raise ApiError(404, "turn_not_found", f"no turn with ID {turn_id}")
        return json_response(data)

    async def unblock(self, request: web.Request) -> web.Response:
        """Clear the block of one fingerprint."""
        agent_id = await self._code_agent(request)
        body = await read_json(request)
        fingerprint = body.get("fingerprint") if isinstance(body, dict) else None
        if (
            not isinstance(fingerprint, str)
            or not fingerprint
            or len(fingerprint) > _MAX_FINGERPRINT
        ):
            raise ApiError(400, "invalid_body", "fingerprint must be a text")
        if not await self._wake_service().unblock(agent_id, fingerprint):
            raise ApiError(404, "not_blocked", "the fingerprint is not blocked")
        return json_response({"fingerprint": fingerprint, "blocked": False})

    async def new_conversation(self, request: web.Request) -> web.Response:
        """Start a new conversation of one code agent."""
        agent_id = await self._code_agent(request)
        after = await self._wake_service().new_conversation(agent_id)
        if after is None:
            raise ApiError(
                409,
                "turn_running",
                "a turn or a cache compaction runs: wait for its end",
            )
        return json_response({"agent_id": agent_id, "after_turn": after})

    async def stop_turn(self, request: web.Request) -> web.Response:
        """Stop the running turn of one code agent (TASK-161)."""
        agent_id = await self._code_agent(request)
        reason = await self._wake_service().stop_by_operator(agent_id)
        body: dict[str, Any] = {"agent_id": agent_id, "stopped": reason is None}
        if reason is not None:
            body["reason"] = reason
        return json_response(body)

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
        return json_response({"writes": writes})
