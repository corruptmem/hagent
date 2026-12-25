"""The room routes of the channel (TASK-268.2, design-machine section 5.7.10).

- ``GET /rooms`` and ``POST /rooms``: the rooms of the agent, and a new room.
- ``GET /rooms/<id>``: one room with its members.
- ``POST /rooms/<id>/members``: add a peer.
- ``POST /rooms/<id>/leave``: leave the room.
- ``GET /rooms/<id>/messages`` and ``POST /rooms/<id>/messages``.

The agent is the agent of the socket, never a value of the request. For an agent
outside the room, each route answers as for a room that does not exist.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from functools import wraps
from typing import Any, Final

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json
from hagent_app.rooms import store
from hagent_app.rooms.service import RoomService
from hagent_app.rooms.store import RoomError, Sender

type ErrorResponse = Callable[..., web.Response]
type AgentOf = Callable[[web.Request], str]
type Handler = Callable[[RoomRoutes, web.Request], Awaitable[web.Response]]

# The status of each code that the channel does not know.
STATUS: Final[Mapping[str, int]] = {
    "peer_not_allowed": 403,
    "peer_not_accepted": 403,
    "peer_sub_agent": 403,
    "mention_all_not_allowed": 403,
    "peer_not_found": 404,
    "peer_off": 409,
    "room_full": 409,
    "unavailable": 503,
}


def _guarded(handler: Handler) -> Handler:
    @wraps(handler)
    async def run(self: RoomRoutes, request: web.Request) -> web.Response:
        try:
            return await handler(self, request)
        except RoomError as err:
            retry = 60.0 if err.code == "rate_limited" else None
            return self.error(
                err.code, err.message, status=STATUS.get(err.code), retry_after=retry
            )

    return run


class RoomRoutes:
    """``/rooms...`` of the channel."""

    def __init__(
        self, rooms: RoomService, error: ErrorResponse, agent_of: AgentOf
    ) -> None:
        self._rooms = rooms
        self.error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        r = app.router
        r.add_get("/rooms", self._list)
        r.add_post("/rooms", self._create)
        r.add_get("/rooms/{id}", self._get)
        r.add_post("/rooms/{id}/members", self._invite)
        r.add_post("/rooms/{id}/leave", self._leave)
        r.add_get("/rooms/{id}/messages", self._read)
        r.add_post("/rooms/{id}/messages", self._post)

    def _me(self, request: web.Request) -> Sender:
        # The store reads the current name of the agent.
        return Sender("agent", self._agent_of(request), None)

    async def _room(self, request: web.Request, room_id: str, status: int) -> Any:
        found = await self._rooms.room_for_agent(room_id, self._agent_of(request))
        return json_response(found, status=status)

    @_guarded
    async def _list(self, request: web.Request) -> web.Response:
        found = await self._rooms.rooms_of_agent(self._agent_of(request))
        return json_response({"rooms": found})

    @_guarded
    async def _create(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "name", "agents")
        room_id = await self._rooms.create(
            self._me(request),
            store.checked_name(body.get("name")),
            store.checked_agents(body.get("agents"), "agents"),
        )
        found: web.Response = await self._room(request, room_id, 201)
        return found

    @_guarded
    async def _get(self, request: web.Request) -> web.Response:
        found: web.Response = await self._room(request, request.match_info["id"], 200)
        return found

    @_guarded
    async def _invite(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "agent_id")
        agents = store.checked_agents([body.get("agent_id")], "agent_id")
        room_id = request.match_info["id"]
        await self._rooms.add_member(room_id, self._me(request), agents[0])
        found: web.Response = await self._room(request, room_id, 200)
        return found

    @_guarded
    async def _leave(self, request: web.Request) -> web.Response:
        room_id = request.match_info["id"]
        await self._rooms.remove_member(room_id, self._agent_of(request))
        return json_response({"id": room_id, "left": True})

    @_guarded
    async def _read(self, request: web.Request) -> web.Response:
        found = await self._rooms.history(
            request.match_info["id"],
            self._agent_of(request),
            store.checked_page(request.query),
        )
        return json_response(found)

    @_guarded
    async def _post(self, request: web.Request) -> web.Response:
        body = store.checked_fields(
            await read_json(request), "text", "mention", "mention_all"
        )
        found = await self._rooms.post(
            request.match_info["id"],
            self._me(request),
            store.checked_text(body.get("text")),
            store.checked_agents(body.get("mention"), "mention"),
            mention_all=store.checked_flag(body.get("mention_all"), "mention_all"),
        )
        return json_response(found, status=201)
