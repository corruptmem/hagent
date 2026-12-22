"""The pin routes of the management API (``docs/api.md``, "Pins").

The ``IngressGuard`` middleware checks every request first, as for every
other management route. Each HA user who can open the management UI can
reply to a pin and unpin it. The routes take the HA user only from the
``X-Remote-User-Id`` header of a Supervisor (Ingress) request
(``http/users.py``). A request with no trusted user still works; the app
then records no user.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app import json_text
from hagent_app.chat.api import MAX_TEXT, REDACTED
from hagent_app.chat.model_choice import refuse_model_choice
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.http.users import SUPERVISOR_ADDRESS, USER_HEADER

if TYPE_CHECKING:
    from hagent_app.pins.component import PinsComponent

_AGENT = "{agent_id:[a-f0-9]{32}}"
_PIN = "{pin_id:[a-f0-9]{32}}"
_BASE = f"/api/agents/{_AGENT}/pins"
MAX_LIMIT = 200
DEFAULT_LIMIT = 50
_LIMIT = re.compile(r"[0-9]{1,3}")


class PinsApi:
    """The routes of the pins."""

    def __init__(self, component: PinsComponent) -> None:
        self._component = component

    def routes(self) -> list[web.RouteDef]:
        """The route table."""
        return [
            web.get("/api/pins", self.open_pins),
            web.get(_BASE, self.agent_pins),
            web.post(f"{_BASE}/{_PIN}/reply", self.reply),
            web.post(f"{_BASE}/{_PIN}/unpin", self.unpin),
        ]

    def _json(self, data: Any, status: int = 200) -> web.Response:
        """A JSON response with each secret value replaced."""
        text = json_text.dumps(data, ensure_ascii=False, default=str)
        for secret in self._component.secrets():
            text = text.replace(json.dumps(secret)[1:-1], REDACTED)
        return json_response(text=text, status=status)

    def _user(self, request: web.Request) -> str | None:
        """The HA user of the request, or ``None`` if the app cannot trust it."""
        if (
            request.remote != SUPERVISOR_ADDRESS
            and not self._component.trust_any_peer()
        ):
            return None
        value = request.headers.get(USER_HEADER, "").strip()
        return value or None

    async def open_pins(self, _request: web.Request) -> web.Response:
        """GET: the open pins of all agents, newest first."""
        return self._json({"pins": await self._component.open_pins()})

    async def agent_pins(self, request: web.Request) -> web.Response:
        """GET: the pins of one agent, newest first."""
        agent_id = request.match_info["agent_id"]
        state = request.query.get("state", "open")
        if state not in ("open", "all"):
            raise ApiError(400, "invalid_query", "state must be 'open' or 'all'")
        raw = request.query.get("limit", str(DEFAULT_LIMIT))
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= MAX_LIMIT:
            raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
        pins = await self._component.agent_pins(
            agent_id, open_only=state == "open", limit=int(raw)
        )
        return self._json({"agent_id": agent_id, "pins": pins})

    async def reply(self, request: web.Request) -> web.Response:
        """POST: a reply to a pin as a chat message (202)."""
        body = await read_json(request)
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_body", "the body must be an object")
        refuse_model_choice(body)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "invalid_body", "text must be non-empty text")
        if len(text) > MAX_TEXT:
            raise ApiError(
                400, "invalid_body", f"text has more than {MAX_TEXT} characters"
            )
        unpin = body.get("unpin", False)
        if not isinstance(unpin, bool):
            raise ApiError(400, "invalid_body", "unpin must be true or false")
        sent = await self._component.reply(
            request.match_info["agent_id"],
            request.match_info["pin_id"],
            text,
            unpin=unpin,
            user=self._user(request),
        )
        return self._json(sent, status=202)

    async def unpin(self, request: web.Request) -> web.Response:
        """POST: unpin a pin."""
        pin = await self._component.unpin_by_operator(
            request.match_info["agent_id"],
            request.match_info["pin_id"],
            self._user(request),
        )
        return self._json(pin)
