"""The management routes of the rooms (TASK-268.2, docs/api.md "Rooms").

A person is in each room. With the login on, the person of the session is the
sender and has an own read mark. With the login off, all people are one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from functools import wraps
from typing import Any, Final

from aiohttp import web

from hagent_app import json_text
from hagent_app.common.people import person_of
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.traffic_text import forms, scrub
from hagent_app.rooms import store
from hagent_app.rooms.reactions import checked_emoji
from hagent_app.rooms.service import RoomService
from hagent_app.rooms.store import RoomError, Sender

type Handler = Callable[[RoomsApi, web.Request], Awaitable[web.Response]]

MAX_OFFSET_DIGITS: Final = 15
STATUS: Final[Mapping[str, int]] = {
    "not_found": 404,
    "agent_not_found": 404,
    "peer_sub_agent": 409,
    "conflict": 409,
    "room_full": 409,
    "unavailable": 503,
    "rate_limited": 429,
}


def _guarded(handler: Handler) -> Handler:
    @wraps(handler)
    async def run(self: RoomsApi, request: web.Request) -> web.Response:
        try:
            return await handler(self, request)
        except RoomError as err:
            status = STATUS.get(err.code, 400)
            raise ApiError(status, err.code, err.message) from err

    return run


def _person(request: web.Request) -> Sender:
    person = person_of(request)
    if person is None:
        return Sender("person", None, None)
    return Sender("person", person.id, person.name)


def _reader(request: web.Request) -> str:
    """The key of the read mark. It is one key for all when the login is off."""
    return _person(request).id or ""


class RoomsApi:
    """``/api/rooms...``."""

    def __init__(
        self, rooms: RoomService, secrets: Callable[[], Iterable[str]] = list
    ) -> None:
        self._rooms = rooms
        self._secrets = secrets

    def routes(self) -> list[web.RouteDef]:
        base = "/api/rooms"
        one = f"{base}/{{room_id}}"
        member = f"{one}/members/{{agent_id}}"
        reactions = f"{one}/messages/{{message_id}}/reactions"
        return [
            web.get(base, self._list),
            web.post(base, self._create),
            web.get(one, self._get),
            web.delete(one, self._delete),
            web.patch(one, self._change),
            web.put(member, self._add),
            web.delete(member, self._remove),
            web.patch(member, self._hears),
            web.get(f"{one}/messages", self._read),
            web.post(f"{one}/messages", self._post),
            web.put(reactions, self._react),
            web.delete(reactions, self._unreact),
            web.put(f"{one}/read", self._mark),
        ]

    async def _json(self, data: Any, status: int = 200) -> web.Response:
        """The answer with each secret that the app knows now replaced."""
        secrets = list(self._secrets())
        text = await asyncio.to_thread(
            lambda: scrub(json_text.dumps(data), forms(secrets))
        )
        return json_response(text=text, status=status)

    async def _room(self, request: web.Request, room_id: str, status: int = 200) -> Any:
        found = await self._rooms.room_for_person(room_id, _reader(request))
        return await self._json(found, status)

    @_guarded
    async def _list(self, request: web.Request) -> web.Response:
        offset = request.query.get("offset", "0")
        if (
            not offset.isascii()
            or not offset.isdecimal()
            or len(offset) > MAX_OFFSET_DIGITS
        ):
            raise RoomError("bad_request", "offset must be a non-negative integer")
        page = store.checked_page(request.query)
        found = await self._rooms.rooms_for_person(
            _reader(request), int(offset), page.limit
        )
        return await self._json(found)

    @_guarded
    async def _delete(self, request: web.Request) -> web.Response:
        await self._rooms.delete_room(request.match_info["room_id"])
        return json_response({"deleted": True})

    @_guarded
    async def _create(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "name", "agents")
        room_id = await self._rooms.create(
            _person(request),
            store.checked_name(body.get("name")),
            store.checked_agents(body.get("agents"), "agents"),
        )
        found: web.Response = await self._room(request, room_id, 201)
        return found

    @_guarded
    async def _get(self, request: web.Request) -> web.Response:
        found: web.Response = await self._room(request, request.match_info["room_id"])
        return found

    @_guarded
    async def _change(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "name", "paused")
        room_id = request.match_info["room_id"]
        name = body.get("name")
        paused = body.get("paused")
        await self._rooms.change(
            room_id,
            name=None if name is None else store.checked_name(name),
            paused=None if paused is None else store.checked_flag(paused, "paused"),
        )
        found: web.Response = await self._room(request, room_id)
        return found

    @_guarded
    async def _add(self, request: web.Request) -> web.Response:
        room_id = request.match_info["room_id"]
        await self._rooms.add_member(
            room_id, _person(request), request.match_info["agent_id"]
        )
        found: web.Response = await self._room(request, room_id)
        return found

    @_guarded
    async def _remove(self, request: web.Request) -> web.Response:
        room_id = request.match_info["room_id"]
        await self._rooms.remove_member(room_id, request.match_info["agent_id"])
        found: web.Response = await self._room(request, room_id)
        return found

    @_guarded
    async def _hears(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "hears")
        room_id = request.match_info["room_id"]
        await self._rooms.set_hears(
            room_id,
            request.match_info["agent_id"],
            store.checked_hears(body.get("hears")),
        )
        found: web.Response = await self._room(request, room_id)
        return found

    async def _reaction(self, request: web.Request, emoji: Any, *, on: bool) -> Any:
        found = await self._rooms.react(
            request.match_info["room_id"],
            store.checked_number(request.match_info["message_id"]),
            _person(request),
            checked_emoji(emoji),
            on=on,
        )
        return await self._json(found)

    @_guarded
    async def _react(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "emoji")
        found: web.Response = await self._reaction(request, body.get("emoji"), on=True)
        return found

    @_guarded
    async def _unreact(self, request: web.Request) -> web.Response:
        emoji = request.query.get("emoji")
        found: web.Response = await self._reaction(request, emoji, on=False)
        return found

    @_guarded
    async def _read(self, request: web.Request) -> web.Response:
        found = await self._rooms.history(
            request.match_info["room_id"], None, store.checked_page(request.query)
        )
        return await self._json(found)

    @_guarded
    async def _post(self, request: web.Request) -> web.Response:
        body = store.checked_fields(
            await read_json(request), "text", "mention", "mention_all"
        )
        found = await self._rooms.post(
            request.match_info["room_id"],
            _person(request),
            store.checked_text(body.get("text")),
            store.checked_agents(body.get("mention"), "mention"),
            mention_all=store.checked_flag(body.get("mention_all"), "mention_all"),
        )
        return await self._json(found, 201)

    @_guarded
    async def _mark(self, request: web.Request) -> web.Response:
        body = store.checked_fields(await read_json(request), "message_id")
        number = body.get("message_id")
        if not isinstance(number, int) or isinstance(number, bool) or number < 0:
            raise RoomError("bad_request", "message_id must be a whole number")
        room_id = request.match_info["room_id"]
        await self._rooms.mark_read(room_id, _reader(request), number)
        found: web.Response = await self._room(request, room_id)
        return found
