"""The management routes of change requests (design-code-first 7.3).

- ``GET api/agents/{agent_id}/requests``: the requests of a code agent,
  newest first. The query ``status`` filters by status, ``limit`` (1 to 200,
  default 50) limits the count.
- ``GET api/agents/{agent_id}/requests/{rid}``: one request with the
  preview of its change against the current definition.
- ``PUT api/agents/{agent_id}/requests/{rid}``: replace the text of a
  pending request (``{"text": ...}``).
- ``POST api/agents/{agent_id}/requests/{rid}/approve``: approve and
  apply a pending request (``{"base_version": ..., "note": ...}``).
- ``POST api/agents/{agent_id}/requests/{rid}/reject``: reject a
  pending request (``{"note": ...}``).
- ``POST api/agents/{agent_id}/requests/{rid}/revoke``: revoke an applied
  package request (``{"note": ...}``). The change runs in the background.

With the setting ``code_agents`` off, each route refuses with
``code_agents_off``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.change_requests.service import (
    MAX_LIST,
    MAX_NOTE_CHARS,
    STATUSES,
    RequestError,
)
from hagent_app.http.errors import ApiError, read_json

if TYPE_CHECKING:
    from hagent_app.change_requests.service import (
        ChangeRequestService,
        RequestDecisions,
    )

_ID = "{agent_id:[a-f0-9]{32}}"
_REQUEST = "{rid:[a-f0-9]{32}}"
LIST = f"/api/agents/{_ID}/requests"
ONE = f"/api/agents/{_ID}/requests/{_REQUEST}"
APPROVE = f"{ONE}/approve"
REJECT = f"{ONE}/reject"
REVOKE = f"{ONE}/revoke"


def _body(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    return data


def _note(body: dict[str, Any]) -> str:
    note = body.get("note", "")
    if note is None:
        return ""
    if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
        msg = f"note must be a text of at most {MAX_NOTE_CHARS} characters"
        raise ApiError(400, "invalid_body", msg)
    return note.strip()


class RequestsApi:
    """The routes. ``service`` gives the service after the app start."""

    def __init__(
        self,
        service: Callable[[], ChangeRequestService | None],
        decisions: Callable[[], RequestDecisions | None],
        code_agents: Callable[[], bool],
    ) -> None:
        self._service = service
        self._decisions = decisions
        self._code_agents = code_agents

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [
            web.get(LIST, self.list),
            web.get(ONE, self.get),
            web.put(ONE, self.edit),
            web.post(APPROVE, self.approve),
            web.post(REJECT, self.reject),
            web.post(REVOKE, self.revoke),
        ]

    async def _agent(self, request: web.Request) -> tuple[ChangeRequestService, str]:
        if not self._code_agents():
            raise ApiError(
                409,
                "code_agents_off",
                "the setting code_agents is off, so the app has no change requests",
            )
        service = self._service()
        if service is None:
            raise ApiError(503, "not_ready", "the app is starting")
        agent_id = request.match_info["agent_id"]
        found = await service.database.run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        if found.definition.kind != "code":
            raise ApiError(409, "not_code_agent", "the agent is not a code agent")
        return service, agent_id

    def _running_decisions(self) -> RequestDecisions:
        decisions = self._decisions()
        if decisions is None:
            raise ApiError(503, "not_ready", "the app is starting")
        return decisions

    @staticmethod
    async def _call(func: Callable[[], Any]) -> Any:
        try:
            return await func()
        except RequestError as err:
            raise ApiError(err.status, err.code, err.message, err.details) from err

    async def list(self, request: web.Request) -> web.Response:
        """The requests of one code agent."""
        service, agent_id = await self._agent(request)
        status = request.query.get("status") or None
        if status is not None and status not in STATUSES:
            raise ApiError(400, "invalid_query", f"unknown status {status[:40]!r}")
        try:
            limit = int(request.query.get("limit", "50"))
        except ValueError:
            limit = 0
        if not 1 <= limit <= MAX_LIST:
            raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIST}")
        rows = await service.list(agent_id, status, limit)
        return web.json_response(
            {"requests": rows, "pending": await service.pending_count(agent_id)}
        )

    async def get(self, request: web.Request) -> web.Response:
        """One request with its preview."""
        service, agent_id = await self._agent(request)
        request_id = request.match_info["rid"]
        data = await self._call(lambda: service.get(agent_id, request_id))
        return web.json_response(data)

    async def edit(self, request: web.Request) -> web.Response:
        """Replace the text of a pending request."""
        service, agent_id = await self._agent(request)
        body = _body(await read_json(request))
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "invalid_body", "text must be a text")
        request_id = request.match_info["rid"]
        data = await self._call(lambda: service.edit(agent_id, request_id, text))
        return web.json_response(data)

    async def approve(self, request: web.Request) -> web.Response:
        """Approve and apply a pending request."""
        _service, agent_id = await self._agent(request)
        body = _body(await read_json(request))
        base = body.get("base_version")
        if base is not None and (isinstance(base, bool) or not isinstance(base, int)):
            raise ApiError(400, "invalid_body", "base_version must be an integer")
        note = _note(body)
        request_id = request.match_info["rid"]
        decisions = self._running_decisions()
        data = await self._call(
            lambda: decisions.approve(
                agent_id, request_id, base_version=base, note=note
            )
        )
        # A package request goes on in the background (status applying).
        return web.json_response(
            data, status=202 if data["status"] == "applying" else 200
        )

    async def reject(self, request: web.Request) -> web.Response:
        """Reject a pending request."""
        _service, agent_id = await self._agent(request)
        body = _body(await read_json(request))
        note = _note(body)
        request_id = request.match_info["rid"]
        decisions = self._running_decisions()
        data = await self._call(
            lambda: decisions.reject(agent_id, request_id, note=note)
        )
        return web.json_response(data)

    async def revoke(self, request: web.Request) -> web.Response:
        """Revoke an applied package request (in the background)."""
        _service, agent_id = await self._agent(request)
        body = _body(await read_json(request))
        note = _note(body)
        request_id = request.match_info["rid"]
        decisions = self._running_decisions()
        data = await self._call(
            lambda: decisions.revoke(agent_id, request_id, note=note)
        )
        return web.json_response(data, status=202)
