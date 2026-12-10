"""The management routes of the turns and the traces of machine agents
(design-machine section 18.1, TASK-210.18).

- ``GET api/agents/{id}/machine/turns``: the turn list with filters.
- ``GET api/agents/{id}/machine/turns/{trace_id}``: one turn.
- ``GET api/inspect/traces/{trace_id}?agent_id=<id>``: the span tree.

Each query filters by the agent of the path. The ``IngressGuard`` checks
each request first. The spans hold text of the agent: the UI shows them as
text only.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app import json_text
from hagent_app.common.traces import utc_text
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine import trace_view

if TYPE_CHECKING:
    from hagent_app.chat.component import ChatComponent

REDACTED = "[redacted]"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_QUERY = 200
# The time window of the records outside a turn.
OUTSIDE = timedelta(days=1)
_AGENT_ID = re.compile(r"[a-f0-9]{32}")
_LIMIT = re.compile(r"[0-9]{1,3}")
_CURSOR = re.compile(r"([0-9T:.+-]{10,40})~([0-9]{1,18})")
_TRACE = "{trace_id:[0-9a-f]{32}}"


def _bad(message: str) -> ApiError:
    """A refused query value."""
    return ApiError(400, "invalid_query", message)


def _time(request: web.Request, name: str) -> str | None:
    raw = request.query.get(name)
    if not raw:
        return None
    try:
        found = datetime.fromisoformat(raw)
        if found.tzinfo is not None:
            return utc_text(found)
    except ValueError, OverflowError:
        pass
    msg = f"{name} must be an ISO time with a time zone"
    raise _bad(msg)


class MachineTraceApi:
    """The routes. ``chat`` gives the agents and the database."""

    def __init__(
        self, chat: ChatComponent, *, secrets: Callable[[], list[str]] = list
    ) -> None:
        self._chat = chat
        self._secrets = secrets

    def routes(self) -> list[web.RouteDef]:
        base = "/api/agents/{agent_id:[a-f0-9]{32}}/machine/turns"
        return [
            web.get(base, self.turns),
            web.get(f"{base}/{_TRACE}", self.turn),
            web.get(f"/api/inspect/traces/{_TRACE}", self.trace),
        ]

    async def _json(self, data: Any) -> web.Response:
        """The answer with each secret replaced. A trace can hold 32 MiB of
        model messages, so a worker thread makes the text."""
        secrets = [s for s in self._secrets() if s]

        def run() -> str:
            text = json_text.dumps(data, ensure_ascii=False, default=str)
            for secret in secrets:
                text = text.replace(json.dumps(secret)[1:-1], REDACTED)
            return text

        return json_response(text=await asyncio.to_thread(run))

    async def _agent(self, agent_id: str) -> str:
        agent = await self._chat.agent(agent_id)
        if not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "the agent is not a machine agent")
        return agent_id

    async def turns(self, request: web.Request) -> web.Response:
        """GET: one page of the turns, newest first."""
        agent_id = await self._agent(request.match_info["agent_id"])
        kind = request.query.get("type") or None
        if kind is not None and kind not in trace_view.TURN_TYPES:
            msg = f"type must be one of {', '.join(trace_view.TURN_TYPES)}"
            raise _bad(msg)
        query = request.query.get("q", "").strip() or None
        if query is not None and len(query) > MAX_QUERY:
            msg = f"q has more than {MAX_QUERY} characters"
            raise _bad(msg)
        raw = request.query.get("limit", str(DEFAULT_LIMIT))
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= MAX_LIMIT:
            msg = f"limit must be 1 to {MAX_LIMIT}"
            raise _bad(msg)
        before = None
        cursor = request.query.get("before")
        if cursor is not None:
            found = _CURSOR.fullmatch(cursor)
            if found is None:
                msg = "before must be a cursor"
                raise _bad(msg)
            before = (found[1], int(found[2]))
        filters = trace_view.TurnFilter(
            type=kind,
            query=query,
            since=_time(request, "since"),
            until=_time(request, "until"),
            before=before,
            limit=int(raw),
        )
        outside_since = utc_text(datetime.now(UTC) - OUTSIDE)
        page, dropped, outside = await self._chat.db().run(
            lambda c: (
                trace_view.list_turns(c, agent_id, filters),
                trace_view.dropped_hours(c, agent_id),
                trace_view.outside_hours(c, agent_id, outside_since),
            )
        )
        return await self._json(
            {
                "agent_id": agent_id,
                **page,
                "dropped_spans": dropped,
                "outside": outside,
            }
        )

    async def turn(self, request: web.Request) -> web.Response:
        """GET: one turn."""
        agent_id = await self._agent(request.match_info["agent_id"])
        trace_id = request.match_info["trace_id"]
        found = await self._chat.db().run(
            lambda c: trace_view.get_turn(c, agent_id, trace_id)
        )
        if found is None:
            raise ApiError(404, "trace_not_found", "the agent has no such trace")
        return await self._json(found)

    async def trace(self, request: web.Request) -> web.Response:
        """GET: the span tree of one trace with its app records."""
        raw = request.query.get("agent_id", "")
        if not _AGENT_ID.fullmatch(raw):
            msg = "agent_id must be 32 hex characters"
            raise _bad(msg)
        agent_id = await self._agent(raw)
        trace_id = request.match_info["trace_id"]
        found = await self._chat.db().run(
            lambda c: trace_view.get_trace(c, agent_id, trace_id)
        )
        if found is None:
            raise ApiError(404, "trace_not_found", "the agent has no such trace")
        return await self._json(found)
