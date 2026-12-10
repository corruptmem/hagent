"""The chat routes of the management API (``docs/api.md``, "Chat").

The ``IngressGuard`` middleware checks every request first, as for every
other management route.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app import json_text
from hagent_app.chat import model_choice, queries
from hagent_app.harness.descriptor import Feature, has
from hagent_app.http.errors import ApiError, json_response, read_json

if TYPE_CHECKING:
    from hagent_app.chat.component import ChatComponent

_ID = "{agent_id:[a-f0-9]{32}}"
_EPOCH = "{epoch:[0-9]{1,9}}"
_BASE = f"/api/agents/{_ID}/chat"
MAX_TEXT = 8000
MAX_LIMIT = 100
DEFAULT_LIMIT = 30
REDACTED = "[redacted]"
_LIMIT = re.compile(r"[0-9]{1,3}")
_CURSOR = re.compile(r"[0-9]{1,18}")


class ChatApi:
    """The routes of the chat screen."""

    def __init__(self, component: ChatComponent) -> None:
        self._component = component

    def routes(self) -> list[web.RouteDef]:
        """The route table."""
        return [
            web.get(f"{_BASE}/timeline", self.timeline),
            web.post(f"{_BASE}/messages", self.send),
            web.post(f"{_BASE}/review", self.review),
            web.post(f"{_BASE}/compact", self.compact),
            web.get(f"{_BASE}/epochs/{_EPOCH}", self.epoch),
        ]

    def _json(self, data: Any, status: int = 200) -> web.Response:
        """A JSON response with each secret value replaced."""
        text = json_text.dumps(data, ensure_ascii=False, default=str)
        for secret in self._component.secrets():
            text = text.replace(json.dumps(secret)[1:-1], REDACTED)
        return json_response(text=text, status=status)

    async def timeline(self, request: web.Request) -> web.Response:
        """GET: one page of the timeline of the agent, newest first."""
        agent_id = request.match_info["agent_id"]
        agent = await self._component.agent(agent_id)
        raw = request.query.get("limit", str(DEFAULT_LIMIT))
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= MAX_LIMIT:
            raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
        limit = int(raw)
        cursor = request.query.get("before")
        if cursor is not None and not _CURSOR.fullmatch(cursor):
            raise ApiError(400, "invalid_query", "before must be a cursor")
        before = None if cursor is None else int(cursor)

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            return queries.timeline(conn, agent_id, before, limit)

        try:
            page = await self._component.db().run(run)
        except queries.CursorError as err:
            raise ApiError(400, "invalid_query", str(err)) from err
        if has(agent.definition, Feature.CONVERSATION):
            await self._code_states(agent_id, page["entries"])
        return self._json(
            {"agent_id": agent_id, "agent_enabled": agent.enabled, **page}
        )

    async def send(self, request: web.Request) -> web.Response:
        """POST: one message. The turn runs in the background (202)."""
        body = await read_json(request)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "invalid_body", "text must be non-empty text")
        if len(text) > MAX_TEXT:
            raise ApiError(
                400, "invalid_body", f"text has more than {MAX_TEXT} characters"
            )
        choice = model_choice.parse(body) if isinstance(body, dict) else None
        # The fields of a message to a machine agent (TASK-210.16). Another
        # kind ignores them.
        machine = {
            k: body[k]
            for k in ("in_reply_to", "options", "attachments")
            if isinstance(body, dict) and body.get(k) is not None
        }
        sent = await self._component.send(
            request.match_info["agent_id"], text, choice=choice, machine=machine
        )
        return self._json(sent, status=202)

    async def _code_states(self, agent_id: str, entries: list[dict[str, Any]]) -> None:
        """Mark each running chat message of a code agent that waits for
        its conversation turn as ``pending``, with the reason (TASK-68).
        While a spent daily budget blocks it, ``code_turn.budget`` names
        that budget (TASK-199)."""
        budgets: dict[bool, dict[str, Any] | None] = {}
        for entry in entries:
            if entry.get("source") != queries.CHAT_SOURCE:
                continue
            if entry.get("status") != "running":
                continue
            found = self._component.pending(entry["invocation_id"])
            if found is None:
                continue
            entry["code_turn"] = found
            if found.get("state") == "pending":
                entry["status"] = "pending"
                budget = await self._component.blocking_budget(
                    agent_id, entry["invocation_id"], budgets
                )
                if budget is not None:
                    entry["code_turn"] = {**found, "budget": budget}

    async def review(self, request: web.Request) -> web.Response:
        """POST: a review invocation now (202)."""
        invocation_id = await self._component.review(request.match_info["agent_id"])
        return self._json({"invocation_id": invocation_id}, status=202)

    async def compact(self, request: web.Request) -> web.Response:
        """POST: a new history epoch now. Waits for the summary model."""
        change = await self._component.compact(request.match_info["agent_id"])
        return self._json(change)

    async def epoch(self, request: web.Request) -> web.Response:
        """GET: one epoch and the invocation whose trace shows it."""
        found = await self._component.epoch(
            request.match_info["agent_id"], int(request.match_info["epoch"])
        )
        return self._json(found)
