"""The chat routes of the management API (``docs/api.md``, "Chat").

The ``IngressGuard`` middleware checks every request first, as for every
other management route. The chat routes take no approver: the chat answers
an approval request through ``POST api/approvals/{id}/answer``, which
takes the HA user only from the Ingress header.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.chat import queries
from hagent_app.http.errors import ApiError, read_json

if TYPE_CHECKING:
    from hagent_app.chat.component import ChatComponent

_ID = "{agent_id:[a-f0-9]{32}}"
_CONVERSATION = "{conversation_id:[a-f0-9]{32}}"
_EPOCH = "{epoch:[0-9]{1,9}}"
_BASE = f"/api/agents/{_ID}/chat"
MAX_TEXT = 8000
MAX_LIMIT = 100
REDACTED = "[redacted]"
_LIMIT = re.compile(r"[0-9]{1,3}")


class ChatApi:
    """The routes of the chat screen."""

    def __init__(self, component: ChatComponent) -> None:
        self._component = component

    def routes(self) -> list[web.RouteDef]:
        """The route table."""
        return [
            web.get(f"{_BASE}/conversations", self.conversations),
            web.post(f"{_BASE}/conversations", self.create),
            web.get(f"{_BASE}/conversations/{_CONVERSATION}", self.conversation),
            web.post(f"{_BASE}/conversations/{_CONVERSATION}/messages", self.send),
            web.post(f"{_BASE}/review", self.review),
            web.post(f"{_BASE}/compact", self.compact),
            web.get(f"{_BASE}/epochs/{_EPOCH}", self.epoch),
        ]

    def _json(self, data: Any, status: int = 200) -> web.Response:
        """A JSON response with each secret value replaced."""
        text = json.dumps(data, ensure_ascii=False, default=str)
        for secret in self._component.secrets():
            text = text.replace(json.dumps(secret)[1:-1], REDACTED)
        return web.json_response(text=text, status=status)

    async def conversations(self, request: web.Request) -> web.Response:
        """GET: the recent conversations of the agent, newest first."""
        agent_id = request.match_info["agent_id"]
        await self._component.agent(agent_id)
        raw = request.query.get("limit", "20")
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= MAX_LIMIT:
            raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
        limit = int(raw)

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return queries.list_conversations(conn, agent_id, limit)

        found = await self._component.db().run(run)
        return self._json({"conversations": found})

    async def create(self, request: web.Request) -> web.Response:
        """POST: a new conversation ID. The agent must be on."""
        agent_id = request.match_info["agent_id"]
        conversation_id = await self._component.new_conversation(agent_id)
        return self._json({"id": conversation_id, "messages": []}, status=201)

    async def conversation(self, request: web.Request) -> web.Response:
        """GET: the messages of one conversation, oldest first."""
        agent_id = request.match_info["agent_id"]
        conversation_id = request.match_info["conversation_id"]
        agent = await self._component.agent(agent_id)

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return queries.conversation_messages(conn, agent_id, conversation_id)

        messages = await self._component.db().run(run)
        return self._json(
            {
                "id": conversation_id,
                "agent_id": agent_id,
                "agent_enabled": agent.enabled,
                "messages": messages,
            }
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
        invocation_id = await self._component.send(
            request.match_info["agent_id"],
            request.match_info["conversation_id"],
            text,
        )
        return self._json(
            {
                "invocation_id": invocation_id,
                "conversation_id": request.match_info["conversation_id"],
            },
            status=202,
        )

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
