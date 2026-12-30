"""A fake HA WebSocket server for tests.

Tests must not need a live HA instance. ``FakeHA`` speaks the parts of the HA
WebSocket API that the app uses:

- authentication (``auth_required``, ``auth``, ``auth_ok`` or
  ``auth_invalid``);
- ``get_states``;
- ``subscribe_events`` and ``unsubscribe_events``. Like real HA, the fake
  refuses a subscription to ``state_reported``: HA Core needs an event
  filter for that event, and the WebSocket API has none;
- ``call_service``. A call to ``turn_on``, ``turn_off`` or ``toggle``
  changes the target entities. Like real HA (task-2), the fake sends the
  ``state_changed`` events before the call result, and both carry the same
  context;
- ``auth/current_user``, from ``FakeHA.user``;
- the registry lists (``config/<kind>_registry/list`` for entity,
  device, area, floor and label), ``config/entity_registry/get`` and
  ``get_services``, from ``FakeHA.registry`` and ``FakeHA.services``.
  ``FakeHA.registry_changed`` sends ``<kind>_registry_updated`` with the
  ID of the entry, as HA does. ``FakeHA.registry_updated`` sends it with no
  ID, so the app must doubt each entry;
- ``history/history_during_period`` and
  ``recorder/statistics_during_period``. They return an entry for each
  entity in ``states``, so that a test can see a reply that names more
  entities than the request;
- a time window for the answers of ``history/history_during_period``,
  ``recorder/statistics_during_period`` and ``logbook/get_events``, also
  from a handler, as HA selects the rows (``_in_window``). The app reads
  these in pages (``ha.paging``);
- other commands, through ``FakeHA.handlers``;
- the login of a person (OAuth 2, as HA Core 2026.11 does it):
  ``GET /auth/authorize``, ``POST /auth/token`` and ``POST /auth/revoke``. The
  fake checks the client ID, the redirect URI and the PKCE verifier. The page
  signs in ``FakeHA.person`` at once. ``FakeHA.tokens`` holds the live refresh
  tokens. An access token opens a WebSocket connection of its user;
- the automations (TASK-290): ``/api/config/automation/config/<id>`` from
  ``FakeHA.automations``, ``validate_config`` (a part with the text ``bad`` is
  not valid), ``automation/config`` and ``trace/list``. ``FakeHA.config_calls``
  records each REST call.

``FakeHA.commands`` records every command that a client sends after
authentication. A scope test can assert that an out-of-scope call never
appears there.

``FakeHA.restart`` simulates an HA restart: the fake closes every
connection and refuses new ones until ``FakeHA.up`` runs.

Use the ``fake_ha`` fixture from ``conftest.py``, or start one yourself::

    async with FakeHA() as ha:
        client = HAClient(ha.url, ha.token)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import inspect
import itertools
import json
import re
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from typing import Any, Self
from urllib.parse import urlencode, urlsplit

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

type Message = dict[str, Any]
type Handler = Callable[["FakeHA", Message], Any]

TOKEN = "test-token"
APP_USER_ID = "f" * 32


def now_iso() -> str:
    """The current time in the HA ISO format."""
    return datetime.now(UTC).isoformat()


def make_context() -> dict[str, Any]:
    """A new HA context with a random ID."""
    return {"id": uuid.uuid4().hex.upper()[:26], "parent_id": None, "user_id": None}


class _Conn:
    def __init__(self, ws: web.WebSocketResponse, user: Message) -> None:
        self.ws = ws
        self.user = user
        self.subs: dict[int, str | None] = {}


class FakeHA:
    """A fake HA Core WebSocket endpoint."""

    def __init__(self, token: str = TOKEN, ha_version: str = "2026.11.0") -> None:
        self.token = token
        self.ha_version = ha_version
        # HA's configured time zone, for get_config (the rule templates).
        self.time_zone = "UTC"
        self.states: dict[str, Message] = {}
        self.commands: list[Message] = []
        self.handlers: dict[str, Handler] = {}
        self.registry: dict[str, list[Message]] = {
            kind: [] for kind in ("entity", "device", "area", "floor", "label")
        }
        self.services: dict[str, dict[str, Message]] = {}
        # The HA user of the client token, for ``auth/current_user``.
        self.user: Message = {"id": APP_USER_ID, "name": "hagent", "is_admin": True}
        # The person who signs in at ``/auth/authorize``.
        self.person: Message = {"id": "a" * 32, "name": "Person A", "is_admin": False}
        # The code entries: (client ID, PKCE challenge, user) by code.
        self.codes: dict[str, tuple[str, str | None, Message]] = {}
        # The user of each live refresh token, and of its access token.
        self.tokens: dict[str, Message] = {}
        self.token_requests: list[Message] = []
        # The items of ``automations.yaml`` by ID, and each REST call:
        # (method, ID, body). ``config_answer`` can answer in place of the
        # fake, before or after the change.
        self.automations: dict[str, Message] = {}
        self.config_calls: list[tuple[str, str, Any]] = []
        self.config_answer: Callable[[str, str], web.Response | None] | None = None
        self.config_lost = False
        # The content of each loaded automation by entity ID, and its traces.
        self.loaded: dict[str, Message] = {}
        self.traces: dict[str, list[Message]] = {}
        self.connections_accepted = 0
        self._conns: list[_Conn] = []
        self._down = False
        self._event_ids = itertools.count(1)
        app = web.Application()
        app.router.add_get("/api/websocket", self._handle)
        app.router.add_get("/auth/authorize", self._authorize)
        app.router.add_post("/auth/token", self._token)
        app.router.add_post("/auth/revoke", self._revoke)
        app.router.add_route("*", "/api/config/automation/config/{id}", self._config)
        self._server = TestServer(app)

    @property
    def url(self) -> str:
        """The WebSocket URL of the fake."""
        return str(self._server.make_url("/api/websocket")).replace("http", "ws", 1)

    @property
    def connection_count(self) -> int:
        """The number of open client connections."""
        return len(self._conns)

    async def start(self) -> None:
        """Start the server on a free local port."""
        await self._server.start_server()

    async def close(self) -> None:
        """Close every connection and stop the server."""
        await self.drop()
        await self._server.close()

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # Control from tests

    def set_state(
        self,
        entity_id: str,
        state: str,
        attributes: Mapping[str, Any] | None = None,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> asyncio.Task[None]:
        """Set a state and send ``state_changed`` to subscribers.

        Like real HA, the fake sends no ``state_changed`` event when the
        state and the attributes do not change. It then moves only
        ``last_reported``. Return the send task. Await it to be sure that the
        events are sent.
        """
        old = self.states.get(entity_id)
        stamp = now_iso()
        if (
            old is not None
            and old["state"] == state
            and old["attributes"] == dict(attributes or {})
        ):
            old["last_reported"] = stamp
            return asyncio.create_task(asyncio.sleep(0))
        changed = old is None or old["state"] != state
        new: Message = {
            "entity_id": entity_id,
            "state": state,
            "attributes": dict(attributes or {}),
            "last_changed": stamp if changed or old is None else old["last_changed"],
            "last_updated": stamp,
            "last_reported": stamp,
            "context": dict(context or make_context()),
        }
        self.states[entity_id] = new
        return self._emit_state_changed(entity_id, old, new)

    def remove_state(self, entity_id: str) -> asyncio.Task[None]:
        """Remove an entity and send ``state_changed`` with no new state."""
        old = self.states.pop(entity_id, None)
        return self._emit_state_changed(entity_id, old, None)

    def fire_event(
        self,
        event_type: str,
        data: Mapping[str, Any],
        *,
        context: Mapping[str, Any] | None = None,
    ) -> asyncio.Task[None]:
        """Send any event to the subscribers of its type.

        ``context`` sets fields of the event context, for example
        ``{"user_id": ...}``. The default context has no user.
        """
        event = {
            "event_type": event_type,
            "data": dict(data),
            "origin": "LOCAL",
            "time_fired": now_iso(),
            "context": {**make_context(), **dict(context or {})},
        }
        return asyncio.create_task(self._broadcast(event))

    async def drop(self) -> None:
        """Close every client connection."""
        conns, self._conns = self._conns, []
        for conn in conns:
            with contextlib.suppress(Exception):
                await conn.ws.close()

    async def restart(self) -> None:
        """Close every connection and refuse new ones until ``up``."""
        self._down = True
        await self.drop()

    def up(self) -> None:
        """Accept connections again after ``restart``."""
        self._down = False

    def registry_updated(self, kind: str) -> asyncio.Task[None]:
        """Send ``<kind>_registry_updated`` with no entry ID, as HA does for
        a new order of the areas or the floors."""
        return self.fire_event(f"{kind}_registry_updated", {"action": "reorder"})

    def registry_changed(
        self, kind: str, entry_id: str, action: str = "update", **data: Any
    ) -> asyncio.Task[None]:
        """Send ``<kind>_registry_updated`` for one entry, as HA Core
        2026.11 does. The event does not say the new values."""
        if action == "update":
            changes = {"entity_id": data["old_entity_id"]} if data else {}
            data = {"changes": changes, **data}
        return self.fire_event(
            f"{kind}_registry_updated",
            {"action": action, f"{kind}_id": entry_id, **data},
        )

    def entry(self, kind: str, entry_id: str) -> Message:
        """The registry entry, to change it in a test."""
        key = {"device": "id"}.get(kind, f"{kind}_id")
        return next(e for e in self.registry[kind] if e[key] == entry_id)

    def ha_commands(self) -> list[Message]:
        """The commands that act on HA or read HA data.

        This leaves out the commands that the registry loader, the state
        cache and the subscriptions send.
        """
        background = {"get_states", "get_services", "subscribe_events"}
        background |= {f"config/{k}_registry/list" for k in self.registry}
        return [c for c in self.commands if c.get("type") not in background]

    def commands_of(self, kind: str) -> list[Message]:
        """The recorded commands of one type."""
        return [c for c in self.commands if c.get("type") == kind]

    # Server side

    def _emit_state_changed(
        self, entity_id: str, old: Message | None, new: Message | None
    ) -> asyncio.Task[None]:
        context = (new or old or {}).get("context") or make_context()
        event = {
            "event_type": "state_changed",
            "data": {"entity_id": entity_id, "old_state": old, "new_state": new},
            "origin": "LOCAL",
            "time_fired": now_iso(),
            "context": context,
        }
        return asyncio.create_task(self._broadcast(event))

    async def _broadcast(self, event: Message) -> None:
        for conn in list(self._conns):
            for sub_id, event_type in list(conn.subs.items()):
                if event_type in (None, event["event_type"]):
                    with contextlib.suppress(ConnectionError, RuntimeError):
                        await conn.ws.send_json(
                            {"id": sub_id, "type": "event", "event": event}
                        )

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        if self._down:
            raise web.HTTPServiceUnavailable
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required", "ha_version": self.ha_version})
        auth = await ws.receive_json()
        token = auth.get("access_token")
        user = self.user
        if isinstance(token, str) and token.removeprefix("access-") in self.tokens:
            user = self.tokens[token.removeprefix("access-")]
            token = self.token
        if auth.get("type") != "auth" or token != self.token:
            await ws.send_json({"type": "auth_invalid", "message": "Invalid access"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok", "ha_version": self.ha_version})
        self.connections_accepted += 1
        conn = _Conn(ws, user)
        self._conns.append(conn)
        tasks: list[asyncio.Task[None]] = []
        try:
            async for frame in ws:
                if frame.type is WSMsgType.TEXT:
                    msg = frame.json()
                    if inspect.iscoroutinefunction(self.handlers.get(msg.get("type"))):
                        # As HA does: an async command does not hold back
                        # the commands after it.
                        tasks.append(asyncio.create_task(self._command(conn, msg)))
                    else:
                        await self._command(conn, msg)
        finally:
            for task in tasks:
                task.cancel()
            if conn in self._conns:
                self._conns.remove(conn)
        return ws

    # The login of a person

    def new_code(self, client_id: str, code_challenge: str | None) -> str:
        """A login code for ``FakeHA.person``."""
        code = uuid.uuid4().hex
        self.codes[code] = (client_id, code_challenge, self.person)
        return code

    async def _authorize(self, request: web.Request) -> web.StreamResponse:
        if self._down:
            raise web.HTTPServiceUnavailable
        query = request.query
        client, back = urlsplit(query["client_id"]), urlsplit(query["redirect_uri"])
        if (client.scheme, client.netloc) != (back.scheme, back.netloc):
            raise web.HTTPForbidden(text="invalid redirect URI")
        if query.get("code_challenge_method", "S256") != "S256":
            raise web.HTTPBadRequest(text="only S256 is supported")
        code = self.new_code(query["client_id"], query.get("code_challenge"))
        answer = urlencode({"code": code, "state": query.get("state", "")})
        raise web.HTTPFound(f"{query['redirect_uri']}?{answer}")

    async def _token(self, request: web.Request) -> web.StreamResponse:
        if self._down:
            raise web.HTTPServiceUnavailable
        form = {k: str(v) for k, v in (await request.post()).items()}
        self.token_requests.append(form)
        client_id, wanted, user = self.codes.pop(
            form.get("code", ""), ("", None, self.person)
        )
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        proof = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        if (
            form.get("grant_type") != "authorization_code"
            or not client_id
            or form.get("client_id") != client_id
            or (wanted is None) != ("code_verifier" not in form)
            or (wanted is not None and proof != wanted)
        ):
            return web.json_response({"error": "invalid_request"}, status=400)
        if user.get("is_active") is False:
            return web.json_response({"error": "access_denied"}, status=403)
        token = uuid.uuid4().hex
        self.tokens[token] = user
        return web.json_response(
            {
                "access_token": f"access-{token}",
                "refresh_token": token,
                "token_type": "Bearer",
                "expires_in": 1800,
            }
        )

    async def _revoke(self, request: web.Request) -> web.StreamResponse:
        self.tokens.pop(str((await request.post()).get("token")), None)
        return web.Response()

    # The automations

    def add_automation(
        self, entity_id: str, ident: str | None, config: Message, *, file: bool = True
    ) -> asyncio.Task[None]:
        """An automation that HA loaded. Without ``file``, it is not in
        ``automations.yaml``, as an automation of a package."""
        item = config if ident is None else {"id": ident, **config}
        if file and ident is not None:
            self.automations[ident] = item
        self.loaded[entity_id] = item
        attributes = {"friendly_name": config.get("alias"), "last_triggered": None}
        if ident is not None:
            attributes["id"] = ident
        return self.set_state(entity_id, "on", attributes)

    async def _config(self, request: web.Request) -> web.StreamResponse:
        if self._down:
            raise web.HTTPServiceUnavailable
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            raise web.HTTPUnauthorized
        method, ident = request.method, request.match_info["id"]
        body = await request.json() if method == "POST" else None
        self.config_calls.append((method, ident, body))
        if self.config_answer is not None:
            found = self.config_answer(method, ident)
            if found is not None:
                return found
        if method == "GET":
            if ident not in self.automations:
                return web.json_response({"message": "Resource not found"}, status=404)
            return web.json_response(self.automations[ident])
        await self._write_config(method, ident, body)
        if self.config_lost:
            # HA made the change, but its answer does not come.
            return web.json_response({"message": "lost"}, status=502)
        return web.json_response({"result": "ok"})

    async def _write_config(self, method: str, ident: str, body: Any) -> None:
        entity_id = next(
            (e for e, s in self.states.items() if s["attributes"].get("id") == ident),
            None,
        )
        if method == "DELETE":
            if self.automations.pop(ident, None) is None:
                raise web.HTTPBadRequest(text='{"message": "Resource not found"}')
            if entity_id is not None:
                self.loaded.pop(entity_id, None)
                await self.remove_state(entity_id)
            return
        if body.get("mode") not in (None, "single", "restart", "queued", "parallel"):
            raise web.HTTPBadRequest(
                text='{"message": "Message malformed: value must be one of the modes"}'
            )
        # As HA does: an ID in the body wins over the ID of the URL.
        self.automations[ident] = {"id": ident, **body}
        if entity_id is None:
            entity_id = "automation." + re.sub(
                r"[^a-z0-9]+", "_", body["alias"].lower()
            )
        await self.add_automation(entity_id, ident, body)

    def _validate(self, msg: Message) -> Message:
        found: Message = {}
        for part in ("triggers", "conditions", "actions"):
            if part in msg:
                bad = "bad" in json.dumps(msg[part])
                error = f"not valid: {json.dumps(msg[part])}" if bad else None
                found[part] = {"valid": not bad, "error": error}
        return found

    def _loaded(self, msg: Message) -> Message:
        if msg["entity_id"] not in self.loaded:
            raise FakeCommandError("not_found", "Entity not found")
        return {"config": self.loaded[msg["entity_id"]]}

    async def _command(self, conn: _Conn, msg: Message) -> None:
        self.commands.append(msg)
        msg_id = msg.get("id")
        kind = msg.get("type")
        try:
            if kind in self.handlers:
                result = self.handlers[kind](self, msg)
                if asyncio.iscoroutine(result):
                    result = await result
            elif kind == "auth/current_user":
                result = conn.user
            elif kind == "get_states":
                result = list(self.states.values())
            elif isinstance(kind, str) and kind in self._data_commands():
                result = self._data_commands()[kind](msg)
            elif kind == "subscribe_events":
                _subscribe(conn, msg)
                result = None
            elif kind == "unsubscribe_events":
                if conn.subs.pop(msg.get("subscription"), "missing") == "missing":  # type: ignore[arg-type]
                    await self._error(
                        conn, msg_id, "not_found", "Subscription not found."
                    )
                    return
                result = None
            elif kind == "call_service":
                result = await self._call_service(msg)
            else:
                await self._error(conn, msg_id, "unknown_command", "Unknown command.")
                return
        except FakeCommandError as err:
            await self._error(conn, msg_id, err.code, err.message)
            return
        result = _in_window(msg, result)
        await conn.ws.send_json(
            {"id": msg_id, "type": "result", "success": True, "result": result}
        )

    def _data_commands(self) -> dict[str, Callable[[Message], Any]]:
        commands: dict[str, Callable[[Message], Any]] = {}
        for kind in self.registry:
            commands[f"config/{kind}_registry/list"] = partial(
                self._registry_list, kind
            )
        commands["config/entity_registry/get"] = self._entity_entry
        commands["get_services"] = lambda _m: self.services
        commands["validate_config"] = self._validate
        commands["automation/config"] = self._loaded
        commands["trace/list"] = lambda m: self.traces.get(m["item_id"], [])
        commands["get_config"] = lambda _m: {
            "time_zone": self.time_zone,
            "version": self.ha_version,
        }
        commands["history/history_during_period"] = lambda _m: {
            e: [{"s": s["state"]}] for e, s in self.states.items()
        }
        commands["recorder/statistics_during_period"] = lambda _m: {
            e: [{"mean": 1.0}] for e in self.states
        }
        return commands

    def _registry_list(self, kind: str, _msg: Message) -> list[Message]:
        return list(self.registry[kind])

    def _entity_entry(self, msg: Message) -> Message:
        for entry in self.registry["entity"]:
            if entry.get("entity_id") == msg.get("entity_id"):
                return entry
        raise FakeCommandError("not_found", "Entity not found")

    async def _call_service(self, msg: Message) -> Message:
        context = make_context()
        service = msg.get("service")
        target = msg.get("target") or {}
        data = msg.get("service_data") or {}
        ids = target.get("entity_id", data.get("entity_id", []))
        ids = [ids] if isinstance(ids, str) else list(ids)
        tasks = []
        for entity_id in ids:
            old = self.states.get(entity_id)
            if old is None:
                continue
            if service == "turn_on":
                value = "on"
            elif service == "turn_off":
                value = "off"
            elif service == "toggle":
                value = "off" if old["state"] == "on" else "on"
            else:
                continue
            tasks.append(
                self.set_state(entity_id, value, old["attributes"], context=context)
            )
        # Real HA sends the state_changed events before the result.
        for task in tasks:
            await task
        result: Message = {"context": context}
        if msg.get("return_response"):
            result["response"] = {}
        return result

    async def _error(self, conn: _Conn, msg_id: Any, code: str, message: str) -> None:
        await conn.ws.send_json(
            {
                "id": msg_id,
                "type": "result",
                "success": False,
                "error": {"code": code, "message": message},
            }
        )


def _seconds(value: Any) -> float | None:
    """A time of a request or a row in seconds: ISO text, seconds or ms."""
    if isinstance(value, str):
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return stamp.timestamp()
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value / 1000 if value > 10_000_000_000 else float(value)
    return None


def _in_window(msg: Message, result: Any) -> Any:
    """The rows of the time window of the request, as HA selects them.

    - History: a row with ``lu`` in ``start < lu < end``. A row with no
      ``lu`` or an earlier ``lu`` is a state at the start time. The answer
      holds the last of those only with ``include_start_time_state``.
    - Logbook: a row with ``when`` in ``start < when < end``. A row with no
      ``when`` is in each window.
    - Statistics: a row with ``start`` in ``start <= start < end``. A row
      with no ``start`` is in each window.
    """
    kind = msg.get("type")
    low = _seconds(msg.get("start_time"))
    high = _seconds(msg.get("end_time")) or float("inf")
    if low is None:
        return result
    if kind == "history/history_during_period" and isinstance(result, dict):
        out = {}
        for entity_id, rows in result.items():
            before = [r for r in rows if (_seconds(r.get("lu")) or 0.0) <= low]
            kept = [r for r in rows if low < (_seconds(r.get("lu")) or 0.0) < high]
            if before and msg.get("include_start_time_state", True):
                kept.insert(0, before[-1])
            if kept:
                out[entity_id] = kept
        return out
    if kind == "logbook/get_events" and isinstance(result, list):
        return [
            r
            for r in result
            if (when := _seconds(r.get("when"))) is None or low < when < high
        ]
    if kind == "recorder/statistics_during_period" and isinstance(result, dict):
        out = {}
        for key, rows in result.items():
            kept = [
                r
                for r in rows
                if (start := _seconds(r.get("start"))) is None or low <= start < high
            ]
            if kept:
                out[key] = kept
        return out
    return result


def _subscribe(conn: _Conn, msg: Message) -> None:
    """Add a subscription. Refuse ``state_reported``, like HA Core."""
    if msg.get("event_type") == "state_reported":
        raise FakeCommandError(
            "home_assistant_error", "Event filter is required for event state_reported"
        )
    conn.subs[msg.get("id")] = msg.get("event_type")  # type: ignore[index]


class FakeCommandError(Exception):
    """Raise it in a handler to send an error result."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
