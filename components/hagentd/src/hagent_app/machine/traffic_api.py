"""The management routes of the messages between two agents (TASK-268.1).

- ``GET /api/agents/<id>/machine/traffic``: the agents that it talks with.
- ``GET /api/agents/<id>/machine/traffic/<peer>``: the thread with one agent.
- ``GET /api/agents/<id>/machine/traffic/<peer>/bodies/<body>``: one raw body.

The routes only read. The channel of a machine has none of them: an agent must
not read what other agents wrote. A raw body is a string in the JSON answer, so
its content type never reaches the browser.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app import json_text
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine import traffic
from hagent_app.machine.browse_api import HEADERS
from hagent_app.machine.traffic_text import forms, scrub

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.storage import Database

_ID = "[A-Za-z0-9_-]{1,64}"
BASE = f"/api/agents/{{agent_id:{_ID}}}/machine/traffic"
DEFAULT_LIMIT = 30
MAX_LIMIT = 100
_CURSOR = re.compile(r"([0-9T:.+-]{10,40})~((?:call|inv|api):[A-Za-z0-9_-]{1,64})")


class TrafficApi:
    """The routes. ``parts`` gives the database and the agent reader, or
    ``None`` while the machine harness does not run."""

    def __init__(
        self,
        parts: Callable[[], tuple[Database, AgentReader] | None],
        secrets: Callable[[], Iterable[str]] = list,
    ) -> None:
        self._parts = parts
        self._secrets = secrets

    def routes(self) -> list[web.RouteDef]:
        peer = f"{BASE}/{{peer_id:{_ID}}}"
        return [
            web.get(BASE, self._threads),
            web.get(peer, self._thread),
            web.get(f"{peer}/bodies/{{body_id:[0-9]{{1,15}}}}", self._body),
        ]

    async def _json(self, data: Any) -> web.Response:
        """The answer with each secret that the app knows now replaced: a
        record can be older than the secret, and an invocation keeps the text
        as the sender wrote it."""
        secrets = list(self._secrets())
        text = await asyncio.to_thread(
            lambda: scrub(json_text.dumps(data), forms(secrets))
        )
        return json_response(text=text, headers=HEADERS)

    async def _agent(self, request: web.Request) -> tuple[str, Database]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        db, reader = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        return agent.id, db

    async def _threads(self, request: web.Request) -> web.Response:
        agent_id, db = await self._agent(request)
        since = _since()
        found = await db.run(lambda c: traffic.threads(c, agent_id, since))
        return await self._json({"items": found})

    async def _thread(self, request: web.Request) -> web.Response:
        agent_id, db = await self._agent(request)
        peer_id = request.match_info["peer_id"]
        text = request.query.get("limit", str(DEFAULT_LIMIT))
        if re.fullmatch("[0-9]{1,3}", text) is None or not 1 <= int(text) <= MAX_LIMIT:
            raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
        before = None
        if (cursor := request.query.get("before")) is not None:
            match = _CURSOR.fullmatch(cursor)
            if match is None:
                raise ApiError(400, "invalid_query", "before must be a cursor")
            before = traffic.Cursor(match[1], match[2])
        since = _since()
        found = await db.run(
            lambda c: traffic.thread(
                c,
                agent_id,
                peer_id,
                since=since,
                limit=int(text),
                before=before,
            )
        )
        return await self._json(found)

    async def _body(self, request: web.Request) -> web.Response:
        agent_id, db = await self._agent(request)
        peer_id = request.match_info["peer_id"]
        body_id = int(request.match_info["body_id"])
        found = await db.run(lambda c: traffic.raw_body(c, agent_id, peer_id, body_id))
        if found is None:
            raise ApiError(404, "not_found", "the two agents have no such record")
        return await self._json(found)


def _since() -> str:
    return (datetime.now(UTC) - traffic.WINDOW).isoformat()
