"""The management routes of the connected programs (TASK-274.2).

- ``GET api/programs``: each connected program, and if programs can connect.
- ``POST api/programs/tokens``: make a token. Only this answer holds its value.
- ``PATCH api/programs/{id}``: change the agents and the permissions.
- ``DELETE api/programs/{id}``: end the access.
- ``GET api/programs/proposals``: the changes that the programs proposed.

Each person has the rights of the operator, so each person sees and ends each
program.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Final, NoReturn

from aiohttp import web

from hagent_app.common.people import person_of
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.login.sessions import DAY
from hagent_app.outside.access import PERMISSIONS, Access, Accesses, TooManyError
from hagent_app.outside.oauth import AgentNames

BASE: Final = "/api/programs"
MAX_NAME: Final = 100
MAX_DAYS: Final = 3650
_GONE: Final = "no connected program with this ID"
_NO_STORE: Final = {"Cache-Control": "no-store"}


class ProgramsApi:
    def __init__(
        self,
        accesses: Callable[[], Accesses],
        agents: AgentNames,
        on: Callable[[], bool],
        proposals: Callable[[], Awaitable[list[dict[str, Any]]]],
    ) -> None:
        self._proposals = proposals
        self._accesses = accesses
        self._agents = agents
        self._on = on

    def routes(self) -> list[web.RouteDef]:
        one = BASE + "/{program_id:[0-9a-f]{32}}"
        return [
            web.get(BASE, self._list),
            web.get(BASE + "/proposals", self._proposed),
            web.post(BASE + "/tokens", self._make),
            web.patch(one, self._change),
            web.delete(one, self._end),
        ]

    async def _list(self, _request: web.Request) -> web.Response:
        if not self._on():
            return json_response({"available": False, "programs": []})
        return json_response(
            {
                "available": True,
                "programs": [_program(a) for a in self._accesses().all()],
            },
            headers=_NO_STORE,
        )

    async def _proposed(self, _request: web.Request) -> web.Response:
        found = await self._proposals() if self._on() else []
        return json_response({"proposals": found}, headers=_NO_STORE)

    async def _make(self, request: web.Request) -> web.Response:
        accesses = self._accesses()
        person = person_of(request)
        if person is None:
            raise ApiError(409, "login_off", "programs connect only with the login on")
        body = _body(
            await read_json(request), {"name", "agents", "permissions", "days"}
        )
        name = body.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME:
            _refuse(f"name must have 1 to {MAX_NAME} characters")
        if "days" not in body:
            _refuse("days is necessary; null means no end")
        days = body["days"]
        if days is not None and (
            not isinstance(days, int)
            or isinstance(days, bool)
            or not 1 <= days <= MAX_DAYS
        ):
            _refuse(f"days must be a whole number from 1 to {MAX_DAYS}, or null")
        agents, permissions = await self._rights(body)
        try:
            access, value = await accesses.make_token(
                person,
                name,
                agents=agents,
                permissions=permissions,
                expires_at=None if days is None else accesses.now() + days * DAY,
            )
        except TooManyError as err:
            raise ApiError(409, "too_many", str(err)) from None
        return json_response(
            {"program": _program(access), "token": value},
            status=201,
            headers=_NO_STORE,
        )

    async def _change(self, request: web.Request) -> web.Response:
        body = _body(await read_json(request), {"agents", "permissions"})
        agents, permissions = await self._rights(body)
        access = await self._accesses().change(
            request.match_info["program_id"], agents, permissions
        )
        if access is None:
            raise ApiError(404, "not_found", _GONE)
        return json_response({"program": _program(access)}, headers=_NO_STORE)

    async def _end(self, request: web.Request) -> web.Response:
        if not await self._accesses().end([request.match_info["program_id"]]):
            raise ApiError(404, "not_found", _GONE)
        return json_response({})

    async def _rights(self, body: dict[str, Any]) -> tuple[set[str], set[str]]:
        agents = _texts(body.get("agents"), "agents")
        permissions = _texts(body.get("permissions"), "permissions")
        if not agents <= {ident for ident, _name in await self._agents()}:
            raise ApiError(404, "agent_not_found", "no agent with this ID")
        if not permissions <= set(PERMISSIONS):
            _refuse(f"permissions takes: {', '.join(PERMISSIONS)}")
        return agents, permissions


def _program(access: Access) -> dict[str, Any]:
    return {
        "id": access.id,
        "kind": access.kind,
        "name": access.program,
        "client_id": access.client_id,
        "user_id": access.person.id,
        "user_name": access.person.name,
        "agents": sorted(access.agents),
        "permissions": [p for p in PERMISSIONS if p in access.permissions],
        "created_at": _time(access.created_at),
        "expires_at": _time(access.expires_at),
        "used_at": _time(access.used_at),
    }


def _time(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds")


def _body(body: Any, fields: set[str]) -> dict[str, Any]:
    if not isinstance(body, dict) or not set(body) <= fields:
        _refuse(f"the body takes: {', '.join(sorted(fields))}")
    return body


def _texts(value: Any, name: str) -> set[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) for v in value)
    ):
        _refuse(f"{name} must be a list with at least one text")
    return set(value)


def _refuse(message: str) -> NoReturn:
    raise ApiError(400, "bad_request", message)
