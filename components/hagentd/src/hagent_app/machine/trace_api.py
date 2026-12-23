"""The management routes of the turns and the traces of machine agents
(design-machine section 18.1, TASK-210.18).

- ``GET api/agents/{id}/machine/turns``: the turn list with filters.
- ``GET api/agents/{id}/machine/turns/{trace_id}``: one turn.
- ``GET api/inspect/traces/{trace_id}?agent_id=<id>``: the span tree.
- ``GET api/agents/{id}/machine/outside/{hour}/model_calls`` and
  ``.../ha_calls``: the records of one hour outside a turn (TASK-252).

Each query filters by the agent of the path. The ``IngressGuard`` checks
each request first. The spans hold text of the agent: the UI shows them as
text only.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app import json_text
from hagent_app.common.traces import utc_text
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine import trace_view

if TYPE_CHECKING:
    from hagent_app.chat.component import ChatComponent

REDACTED = b"[redacted]"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_QUERY = 200
# The time window of the records outside a turn.
OUTSIDE = timedelta(days=1)
# The longest search of one request. The answer then has the turns so far and
# the cursor to go on.
SEARCH_SECONDS = 2.0
# The turns of the first step of a search, and the time in seconds after which
# a step was too long.
FIRST_SCAN = 100
SLOW_STEP = 0.04
_AGENT_ID = re.compile(r"[a-f0-9]{32}")
_LIMIT = re.compile(r"[0-9]{1,3}")
_CURSOR = re.compile(r"([0-9T:.-]{10,32})Z~([0-9]{1,18})")
_TRACE = "{trace_id:[0-9a-f]{32}}"
_HOUR = "{hour:[0-9T:Z-]{20}}"
_NUMBER = re.compile(r"[0-9]{1,18}")


def _bad(message: str) -> ApiError:
    """A refused query value."""
    return ApiError(400, "invalid_query", message)


def _before(cursor: str) -> tuple[str, int]:
    """The time and the row ID of a cursor."""
    found = _CURSOR.fullmatch(cursor)
    if found is None:
        msg = "before must be a cursor"
        raise _bad(msg)
    return f"{found[1]}+00:00", int(found[2])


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
        # One trace answer at a time: each one can hold many MiB.
        self._lock = asyncio.Lock()

    def routes(self) -> list[web.RouteDef]:
        base = "/api/agents/{agent_id:[a-f0-9]{32}}/machine/turns"
        outside = "/api/agents/{agent_id:[a-f0-9]{32}}/machine/outside"
        return [
            web.get(base, self.turns),
            web.get(f"{base}/{_TRACE}", self.turn),
            web.get(f"/api/inspect/traces/{_TRACE}", self.trace),
            web.get(f"{outside}/{_HOUR}/model_calls", self.outside_models),
            web.get(f"{outside}/{_HOUR}/ha_calls", self.outside_ha),
        ]

    async def _send(self, pieces: Iterable[bytes]) -> web.Response:
        """The answer of pieces of JSON text, with each secret replaced. No
        string of the JSON is in two pieces. A trace can hold many MiB, so a
        worker thread makes the body."""
        secrets = {
            json.dumps(s, ensure_ascii=ascii_only)[1:-1].encode("utf-8", "replace")
            for s in self._secrets()
            if s
            for ascii_only in (True, False)
        }

        def clean(piece: bytes) -> bytes:
            for secret in secrets:
                piece = piece.replace(secret, REDACTED)
            return piece

        body = await asyncio.to_thread(lambda: b"".join(map(clean, pieces)))
        return json_response(body=body)

    async def _json(self, data: Any) -> web.Response:
        text = json_text.dumps(data, ensure_ascii=False, default=str)
        return await self._send([text.encode("utf-8", "replace")])

    async def _agent(self, agent_id: str) -> str:
        agent = await self._chat.agent(agent_id)
        if not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "the agent is not a machine agent")
        return agent_id

    async def _page(
        self,
        agent_id: str,
        filters: trace_view.TurnFilter,
        alive: Callable[[], bool],
    ) -> dict[str, Any]:
        """One page of turns. Each step is one short call on the database
        thread, so the other work of the app runs between two steps. The
        search stops when ``alive`` is false: nobody waits for the answer."""
        db = self._chat.db()
        loop = asyncio.get_running_loop()
        end = loop.time() + SEARCH_SECONDS
        turns: list[dict[str, Any]] = []
        scan = min(FIRST_SCAN, trace_view.SCAN_TURNS)

        def timed(
            step: trace_view.TurnFilter, conn: sqlite3.Connection
        ) -> tuple[dict[str, Any], float]:
            begin = time.perf_counter()
            return (
                trace_view.list_turns(conn, agent_id, step),
                time.perf_counter() - begin,
            )

        while True:
            step = replace(filters, limit=filters.limit - len(turns), scan=scan)
            found, took = await db.run(partial(timed, step))
            # Turns with large records take longer: the next step is smaller.
            if took > SLOW_STEP:
                scan = max(1, scan // 4)
            elif took < SLOW_STEP / 4:
                scan = min(scan * 2, trace_view.SCAN_TURNS)
            turns += found["turns"]
            cursor = found["next_cursor"]
            full = len(turns) >= filters.limit
            if cursor is None or full or loop.time() >= end or not alive():
                break
            filters = replace(filters, before=_before(cursor))
        older = None
        if cursor is None:
            older = 0
        elif filters.type is None and filters.query is None:
            at, row = _before(cursor)
            older = await db.run(
                lambda c: trace_view.count_turns(c, agent_id, filters, at, row)
            )
        return {
            "turns": turns,
            "next_cursor": cursor,
            "older": older,
            "searched_to": None if cursor is None or full else cursor.partition("~")[0],
        }

    async def turns(self, request: web.Request) -> web.Response:
        """GET: one page of the turns, newest first."""
        agent_id = await self._agent(request.match_info["agent_id"])
        kind = request.query.get("type") or None
        if kind is not None and kind not in trace_view.TURN_TYPES:
            msg = f"type must be one of {', '.join(trace_view.TURN_TYPES)}"
            raise _bad(msg)
        query = request.query.get("q", "").strip(" ") or None
        if query is not None and len(query) > MAX_QUERY:
            msg = f"q has more than {MAX_QUERY} characters"
            raise _bad(msg)
        if query is not None and any(unicodedata.category(c) == "Cc" for c in query):
            # SQLite ends a pattern at a NUL, so it would match each turn.
            msg = "q must have no control character"
            raise _bad(msg)
        raw = request.query.get("limit", str(DEFAULT_LIMIT))
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= MAX_LIMIT:
            msg = f"limit must be 1 to {MAX_LIMIT}"
            raise _bad(msg)
        before = None
        cursor = request.query.get("before")
        if cursor is not None:
            before = _before(cursor)
        filters = trace_view.TurnFilter(
            type=kind,
            query=query,
            since=_time(request, "since"),
            until=_time(request, "until"),
            before=before,
            limit=int(raw),
        )
        outside_since = max(utc_text(datetime.now(UTC) - OUTSIDE), filters.since or "")

        def alive() -> bool:
            transport = request.transport
            return transport is not None and not transport.is_closing()

        page = await self._page(agent_id, filters, alive)
        # The hours outside a turn count many rows: only the first page has
        # them.
        first = before is None
        dropped, outside = await self._chat.db().run(
            lambda c: (
                trace_view.dropped_hours(c, agent_id),
                trace_view.outside_hours(c, agent_id, outside_since, filters.until)
                if first
                else None,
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
        async with self._lock:
            found = await self._chat.db().run(
                lambda c: trace_view.read_trace(c, agent_id, trace_id)
            )
            if found is None:
                raise ApiError(404, "trace_not_found", "the agent has no such trace")
            return await self._send(trace_view.trace_pieces(found))

    async def _hour(self, request: web.Request) -> tuple[str, trace_view.Hour, int]:
        """The agent, the hour and the page size of an hour route."""
        agent_id = await self._agent(request.match_info["agent_id"])
        hour = trace_view.hour_of(request.match_info["hour"])
        if hour is None:
            msg = "the hour must have the form YYYY-MM-DDTHH:00:00Z"
            raise _bad(msg)
        raw = request.query.get("limit", str(trace_view.OUTSIDE_PAGE))
        most = trace_view.MAX_OUTSIDE_PAGE
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= most:
            msg = f"limit must be 1 to {most}"
            raise _bad(msg)
        return agent_id, hour, int(raw)

    @staticmethod
    def _number(request: web.Request, name: str) -> int:
        raw = request.query.get(name, "0")
        if not _NUMBER.fullmatch(raw):
            msg = f"{name} must be a whole number"
            raise _bad(msg)
        return int(raw)

    async def outside_models(self, request: web.Request) -> web.Response:
        """GET: one page of the model calls of an hour outside a turn."""
        agent_id, hour, limit = await self._hour(request)
        after = self._number(request, "after")
        found = await self._chat.db().run(
            lambda c: trace_view.outside_model_calls(c, agent_id, hour, after, limit)
        )
        return await self._json({"agent_id": agent_id, **found})

    async def outside_ha(self, request: web.Request) -> web.Response:
        """GET: one page of the HA call groups of an hour outside a turn."""
        agent_id, hour, limit = await self._hour(request)
        offset = self._number(request, "offset")
        found = await self._chat.db().run(
            lambda c: trace_view.outside_ha_calls(c, agent_id, hour, offset, limit)
        )
        return await self._json({"agent_id": agent_id, **found})
