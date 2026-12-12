"""The HTTP and WebSocket forms of the HA subset (design-machine 5.2).

The rules live in ``ha_api.HAGateway``. This module turns requests into
gateway calls and gateway results into HA replies:

- REST errors have the HA body ``{"message": "<text>", "code": "<code>"}``
  (``HomeAssistantView.json_message`` of HA Core 2026.10 has the optional
  ``code`` field) and the header ``Hagent-Error``.
- WebSocket errors are result messages with ``success: false`` and the HA
  code of design-machine section 4.2.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from aiohttp import WSMsgType, web

from hagent_app import json_text
from hagent_app.ha.client import HAError, HATooLargeError
from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import (
    BODIES,
    HOLD,
    MAX_COMMAND_BYTES,
    Bodies,
    BodyError,
    Hold,
    read_body,
)
from hagent_app.machine.ha_api import (
    HAFailure,
    HAGateway,
    compressed,
    gather_quietly,
    split_target,
    state_data,
)
from hagent_app.tools.store_tools import UNFILTERED_EVENT_TYPES

if TYPE_CHECKING:
    from hagent_app.ha.client import HAClient, Subscription

_LOG = logging.getLogger(__name__)

# The HTTP status of each gateway code on the REST paths (section 4.2).
REST_STATUS: Mapping[str, int] = {
    "bad_request": 400,
    "not_found": 404,
    "not_supported": 404,
    "scope_denied": 403,
    "rate_limited": 429,
    "too_large": 413,
    "ha_unavailable": 503,
    "upstream_error": 500,
}
# The HA WebSocket error code of each gateway code (section 4.2).
WS_CODES: Mapping[str, str] = {
    "bad_request": "invalid_format",
    "not_found": "not_found",
    "not_supported": "unknown_command",
    "scope_denied": "unauthorized",
    "rate_limited": "home_assistant_error",
    "too_large": "invalid_format",
    "ha_unavailable": "home_assistant_error",
    "upstream_error": "home_assistant_error",
}
# Runaway limit of design-machine section 6.
MAX_SUBSCRIPTIONS = 200
# The open WebSocket connections of one agent. aiohttp holds at most one
# message of each connection before the app reads it, and gives no count of its
# bytes. So each connection holds the size of one message in the share of the
# agent and in the count of all agents.
MAX_WEBSOCKETS = 16
# The commands of one message between two pauses: other requests run then.
COMMANDS_PER_PAUSE = 100
# The events that wait for the machine on one connection. A slow reader
# past this loses its subscriptions: each gets a result message with
# success false (section 4.2).
MAX_QUEUED = 2000
# The statistics reads of one connection that run at the same time. A paged
# read can send up to 256 HA commands (``paging.MAX_PAGES``). So each read
# runs in a task of its own, and the other commands of the connection do not
# wait for it: HA also answers by ``id``, in any order. Each read can hold
# ``paging.INLINE_TOTAL`` bytes, so the count stays small.
MAX_STATISTICS_READS = 2
STATISTICS = "recorder/statistics_during_period"
# The start of a history or logbook read with no time, the same as HA.
DEFAULT_PERIOD = timedelta(days=1)
_NO_RETRY = frozenset({"scope_denied", "not_supported", "too_large"})
_SERVER_ERROR = 500

type AgentOf = Callable[[web.Request], str]


def rest_error(code: str, message: str) -> web.Response:
    """An HA REST error (module docstring)."""
    status = REST_STATUS.get(code, 400)
    response = json_response(
        {"message": f"{code}: {message}", "code": code}, status=status
    )
    response.headers["Hagent-Error"] = code
    if code in _NO_RETRY or status >= _SERVER_ERROR:
        response.headers["x-should-retry"] = "false"
    if code == "rate_limited":
        response.headers["retry-after"] = "1"
        response.headers["retry-after-ms"] = "1000"
    return response


def _start(request: web.Request) -> str:
    """The start time of the path, else one day ago (as HA does)."""
    start = request.match_info.get("time")
    if start is not None:
        return start
    return (datetime.now(UTC) - DEFAULT_PERIOD).isoformat()


def _flag(request: web.Request, name: str, default: bool = False) -> bool:
    if name not in request.query:
        return default
    return request.query[name].lower() not in {"0", "false", "no"}


def _ids(request: web.Request) -> list[str] | None:
    raw = request.query.get("filter_entity_id") or request.query.get("entity")
    if not raw:
        return None
    return [e.strip().lower() for e in raw.split(",") if e.strip()]


class HARoutes:
    """The ``/ha/api/...`` routes of one channel."""

    def __init__(self, gateway: HAGateway, ha: HAClient, agent_of: AgentOf) -> None:
        self._gateway = gateway
        self._ha = ha
        self._agent_of = agent_of
        self._websockets = 0

    def add(self, app: web.Application) -> None:
        r = app.router
        r.add_get("/ha/api/websocket", self._websocket)
        r.add_get("/ha/api/", self._root)
        r.add_get("/ha/api", self._root)
        r.add_get("/ha/api/config", self._config)
        r.add_get("/ha/api/states", self._states)
        r.add_get("/ha/api/states/{entity_id}", self._state)
        r.add_get("/ha/api/services", self._services)
        r.add_post("/ha/api/services/{domain}/{service}", self._call)
        r.add_get("/ha/api/history/period", self._history)
        r.add_get("/ha/api/history/period/{time}", self._history)
        r.add_get("/ha/api/logbook", self._logbook)
        r.add_get("/ha/api/logbook/{time}", self._logbook)
        r.add_route("*", "/ha/{tail:.*}", self._other)

    # ------------------------------------------------------------- REST

    async def _run(
        self, request: web.Request, work: Callable[[str], Awaitable[Any]]
    ) -> web.Response:
        agent_id = self._agent_of(request)
        try:
            self._gateway.count(agent_id)
            return json_response(await work(agent_id))
        except HAFailure as err:
            return rest_error(err.code, err.message)

    async def _root(self, request: web.Request) -> web.Response:
        del request
        return json_response({"message": "API running."})

    async def _config(self, request: web.Request) -> web.Response:
        return await self._run(request, lambda _a: self._gateway.config())

    async def _states(self, request: web.Request) -> web.Response:
        return await self._run(request, self._gateway.states)

    async def _state(self, request: web.Request) -> web.Response:
        entity_id = request.match_info["entity_id"]
        return await self._run(request, lambda a: self._gateway.state(a, entity_id))

    async def _services(self, request: web.Request) -> web.Response:
        async def work(agent_id: str) -> Any:
            found = await self._gateway.services(agent_id)
            return [{"domain": d, "services": s} for d, s in sorted(found.items())]

        return await self._run(request, work)

    async def _call(self, request: web.Request) -> web.Response:
        domain = request.match_info["domain"]
        service = request.match_info["service"]
        wanted = "return_response" in request.query
        hold = request[HOLD]
        try:
            raw = await read_body(request, hold, MAX_COMMAND_BYTES)
            body = await hold.parse(raw) if raw else {}
        except BodyError as err:
            return rest_error(err.code, err.message)
        if not isinstance(body, dict):
            return rest_error("bad_request", "Data should be a JSON object.")

        async def work(agent_id: str) -> Any:
            data, target = split_target(body)
            result = await self._gateway.call_service(
                agent_id, domain, service, data, target, return_response=wanted
            )
            # The channel does not follow the state changes of the call.
            if wanted:
                return {"changed_states": [], "service_response": result["response"]}
            return []

        return await self._run(request, work)

    async def _history(self, request: web.Request) -> web.Response:
        start = _start(request)
        end = request.query.get("end_time")
        flags = {
            "minimal_response": _flag(request, "minimal_response"),
            "no_attributes": _flag(request, "no_attributes"),
            "significant_changes_only": _flag(
                request, "significant_changes_only", default=True
            ),
        }
        ids = _ids(request)
        return await self._run(
            request, lambda a: self._gateway.history(a, start, end, ids, flags)
        )

    async def _logbook(self, request: web.Request) -> web.Response:
        start = _start(request)
        end = request.query.get("end_time")
        ids = _ids(request)
        return await self._run(
            request, lambda a: self._gateway.logbook(a, start, end, ids)
        )

    async def _other(self, request: web.Request) -> web.Response:
        return rest_error("not_supported", f"{request.path} is not in the HA subset")

    # -------------------------------------------------------- WebSocket

    async def _websocket(self, request: web.Request) -> web.StreamResponse:
        agent_id = self._agent_of(request)
        if self._websockets >= MAX_WEBSOCKETS:
            msg = f"more than {MAX_WEBSOCKETS} WebSocket connections"
            return rest_error("rate_limited", msg)
        self._websockets += 1
        bodies = request.app[BODIES]
        try:
            with Bodies(bodies.share).hold(reserve=True) as reserve:
                reserve.resize(MAX_COMMAND_BYTES)
                return await self._serve(request, agent_id, bodies)
        except BodyError as err:
            return rest_error(err.code, err.message)
        finally:
            self._websockets -= 1

    async def _serve(
        self, request: web.Request, agent_id: str, bodies: Bodies
    ) -> web.WebSocketResponse:
        # ``decode_text=False``: a text message stays bytes until the
        # count of its values.
        ws = web.WebSocketResponse(
            autoping=True,
            heartbeat=None,
            max_msg_size=MAX_COMMAND_BYTES,
            decode_text=False,
        )
        await ws.prepare(request)
        session = _Session(self._gateway, self._ha, agent_id, ws, bodies)
        try:
            await session.run()
        finally:
            await session.close()
        return ws


class _Session:
    """One HA WebSocket connection of a machine."""

    def __init__(
        self,
        gateway: HAGateway,
        ha: HAClient,
        agent_id: str,
        ws: web.WebSocketResponse,
        bodies: Bodies,
    ) -> None:
        self._bodies = bodies
        self._gateway = gateway
        self._ha = ha
        self._agent_id = agent_id
        self._ws = ws
        self._subs: dict[int, Subscription] = {}
        self._queue: asyncio.Queue[tuple[int, str, dict[str, Any]]] = asyncio.Queue(
            MAX_QUEUED
        )
        self._sender: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        # The entity filter of each ``subscribe_entities`` (None: each).
        self._wanted: dict[int, set[str] | None] = {}
        # The tasks that tell the machine about a refused subscription.
        self._refusals: set[asyncio.Task[None]] = set()
        # The task that ends the subscriptions after a queue overflow.
        self._overflow: asyncio.Task[None] | None = None
        # The statistics reads that run (MAX_STATISTICS_READS).
        self._reads: set[asyncio.Task[None]] = set()

    async def send(self, message: Mapping[str, Any]) -> None:
        async with self._send_lock:
            await self._send_unlocked(message)

    async def _send_unlocked(self, message: Mapping[str, Any]) -> None:
        await self._ws.send_str(json_text.dumps(message))

    async def run(self) -> None:
        version = await self._gateway.ha_version()
        await self.send({"type": "auth_required", "ha_version": version})
        first = await self._ws.receive()
        if first.type != WSMsgType.TEXT:
            return
        with self._bodies.hold() as hold:
            try:
                auth = await hold.parse(first.data)
            except BodyError:
                auth = None
        del first
        if not isinstance(auth, dict) or auth.get("type") != "auth":
            await self.send({"type": "auth_invalid", "message": "auth expected"})
            return
        # The channel ignores the token: the socket names the agent.
        await self.send({"type": "auth_ok", "ha_version": version})
        self._sender = asyncio.create_task(self._send_events())
        async for msg in self._ws:
            if msg.type != WSMsgType.TEXT:
                break
            raw = msg.data
            del msg  # an idle connection must not keep its last message
            with self._bodies.hold() as hold:
                await self._message(hold, raw)
            del raw

    async def _message(self, hold: Hold, raw: bytes) -> None:
        """Run the commands of one message."""
        try:
            hold.resize(len(raw))
            data = await hold.parse(raw)
        except BodyError as err:
            # The ID of the command is not known, as in HA for a message
            # with no ID.
            await self._error(None, err.code, err.message)
            return
        for index, item in enumerate(data if isinstance(data, list) else [data]):
            if index % COMMANDS_PER_PAUSE == COMMANDS_PER_PAUSE - 1:
                await asyncio.sleep(0)
            if isinstance(item, dict):
                await self._handle(item)

    async def close(self) -> None:
        for sub in list(self._subs.values()):
            with contextlib.suppress(Exception):
                await sub.unsubscribe()
        self._subs.clear()
        await gather_quietly(*self._reads)
        if self._overflow is not None:
            await gather_quietly(self._overflow)
        await gather_quietly(*self._refusals)
        if self._sender is not None:
            await gather_quietly(self._sender)
        with contextlib.suppress(Exception):
            await self._ws.close()

    async def _result(self, msg_id: Any, result: Any = None) -> None:
        await self.send(
            {"id": msg_id, "type": "result", "success": True, "result": result}
        )

    async def _error(self, msg_id: Any, code: str, message: str) -> None:
        await self.send(_error_result(msg_id, code, message))

    async def _handle(self, message: dict[str, Any]) -> None:
        msg_id = message.get("id")
        kind = message.get("type")
        if not isinstance(kind, str):
            # HA answers invalid_format for a message with no text type.
            await self._error(msg_id, "bad_request", "type must be a text")
            return
        if kind == "ping":
            await self.send({"id": msg_id, "type": "pong"})
            return
        if kind == "supported_features":
            await self._result(msg_id)
            return
        gateway = self._gateway
        agent_id = self._agent_id
        try:
            gateway.count(agent_id)
            reads: dict[str, Callable[[], Awaitable[Any]]] = {
                "get_config": gateway.config,
                "get_states": lambda: gateway.states(agent_id),
                "get_services": lambda: gateway.services(agent_id),
            }
            read = reads.get(kind)
            if read is not None:
                await self._result(msg_id, await read())
            elif kind == STATISTICS:
                self._start_read(msg_id, gateway.statistics(agent_id, message))
            elif kind == "call_service":
                await self._call_service(msg_id, message)
            elif kind == "subscribe_events":
                await self._subscribe(msg_id, message.get("event_type"), entities=False)
            elif kind == "subscribe_entities":
                await self._subscribe(msg_id, None, entities=True, message=message)
            elif kind == "unsubscribe_events":
                await self._unsubscribe(msg_id, message.get("subscription"))
            elif kind in {
                "config/entity_registry/list",
                "config/device_registry/list",
                "config/area_registry/list",
            }:
                which = str(kind).split("/")[1].removesuffix("_registry")
                await self._result(msg_id, await gateway.registry_list(agent_id, which))
            else:
                await self._error(msg_id, "not_supported", f"Unknown command: {kind}")
        except HAFailure as err:
            await self._error(msg_id, err.code, err.message)

    def _start_read(self, msg_id: Any, read: Coroutine[Any, Any, Any]) -> None:
        """Run a long read in a task of its own (MAX_STATISTICS_READS)."""
        if len(self._reads) >= MAX_STATISTICS_READS:
            read.close()
            msg = (
                f"more than {MAX_STATISTICS_READS} statistics reads at the same"
                " time on one connection"
            )
            raise HAFailure("rate_limited", msg)
        task = asyncio.create_task(self._run_read(msg_id, read))
        self._reads.add(task)
        task.add_done_callback(self._reads.discard)

    async def _run_read(self, msg_id: Any, read: Coroutine[Any, Any, Any]) -> None:
        reply: dict[str, Any]
        try:
            reply = {
                "id": msg_id,
                "type": "result",
                "success": True,
                "result": await read,
            }
        except HAFailure as err:
            reply = _error_result(msg_id, err.code, err.message)
        except Exception:
            _LOG.exception("machine HA: a read of agent %s failed", self._agent_id)
            reply = _error_result(msg_id, "upstream_error", "the read failed")
        # The connection can be closed now: the machine went away.
        with contextlib.suppress(Exception):
            await self.send(reply)

    async def _call_service(self, msg_id: Any, message: Mapping[str, Any]) -> None:
        data = message.get("service_data")
        target = message.get("target")
        domain = message.get("domain")
        service = message.get("service")
        if not isinstance(domain, str) or not isinstance(service, str):
            raise HAFailure("bad_request", "call_service needs a domain and a service")
        result = await self._gateway.call_service(
            self._agent_id,
            domain,
            service,
            data if isinstance(data, Mapping) else None,
            target if isinstance(target, Mapping) else None,
            return_response=bool(message.get("return_response")),
        )
        reply: dict[str, Any] = {
            "context": {"id": result["context_id"], "parent_id": None, "user_id": None}
        }
        if message.get("return_response"):
            reply["response"] = result["response"]
        await self._result(msg_id, reply)

    async def _subscribe(
        self,
        msg_id: Any,
        event_type: Any,
        *,
        entities: bool,
        message: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(msg_id, int):
            raise HAFailure("bad_request", "a subscription needs an integer id")
        if event_type is not None and not isinstance(event_type, str):
            raise HAFailure("bad_request", "event_type must be a text")
        if event_type in UNFILTERED_EVENT_TYPES:
            msg = f"HA refuses a subscription to {event_type} events with no filter"
            raise HAFailure("bad_request", msg)
        if len(self._subs) >= MAX_SUBSCRIPTIONS:
            msg = f"more than {MAX_SUBSCRIPTIONS} subscriptions on one connection"
            raise HAFailure("rate_limited", msg)
        what = "subscribe_entities" if entities else "subscribe_events"
        await self._gateway.subscribe_check(self._agent_id, what)
        wanted: set[str] | None = None
        if entities and message is not None:
            ids = message.get("entity_ids")
            if isinstance(ids, list):
                wanted = {e for e in ids if isinstance(e, str)}
        kind = "entities" if entities else "events"

        def handler(event: dict[str, Any]) -> None:
            try:
                self._queue.put_nowait((msg_id, kind, event))
            except asyncio.QueueFull:
                self._overflowed()

        def refused(sub: Subscription, err: HAError) -> None:
            # The result of the subscribe has the lock first, if it waits.
            task = asyncio.create_task(self._end_refused(msg_id, sub, err))
            self._refusals.add(task)
            task.add_done_callback(self._refusals.discard)

        try:
            sub = await self._ha.subscribe_events(
                handler,
                "state_changed" if entities else (event_type or None),
                on_refused=refused,
            )
        except HATooLargeError as err:
            raise HAFailure("too_large", str(err)) from None
        except (HAError, TimeoutError) as err:
            raise HAFailure("ha_unavailable", f"HA failed: {err}") from None
        # The lock keeps each event of the subscription after its result
        # (and after the first state list of subscribe_entities), as HA does.
        async with self._send_lock:
            self._subs[msg_id] = sub
            if entities:
                self._wanted[msg_id] = wanted
            await self._send_unlocked(
                {"id": msg_id, "type": "result", "success": True, "result": None}
            )
            if entities:
                visible = await self._gateway.visible(
                    self._agent_id,
                    (s.entity_id for s in self._gateway.current_states()),
                )
                if wanted is not None:
                    visible &= wanted
                added = {
                    s.entity_id: compressed(state_data(s))
                    for s in self._gateway.current_states()
                    if s.entity_id in visible
                }
                await self._send_unlocked(
                    {"id": msg_id, "type": "event", "event": {"a": added}}
                )

    async def _end_refused(self, msg_id: int, sub: Subscription, err: HAError) -> None:
        """HA refused a subscription after a connect: the machine gets an
        error result for its ID (section 4.2)."""
        async with self._send_lock:
            if self._subs.get(msg_id) is not sub:
                return
            del self._subs[msg_id]
            self._wanted.pop(msg_id, None)
            text = f"HA refused the subscription: {err}"[:300]
            with contextlib.suppress(Exception):
                await self._send_unlocked(_error_result(msg_id, "upstream_error", text))

    def _overflowed(self) -> None:
        """The event queue is full: end each subscription once (section 4.2)."""
        if self._overflow is not None and not self._overflow.done():
            return
        _LOG.warning(
            "machine HA events: the reader of agent %s is too slow;"
            " the channel ends its %d subscriptions",
            self._agent_id,
            len(self._subs),
        )
        self._overflow = asyncio.create_task(self._end_subscriptions())

    async def _end_subscriptions(self) -> None:
        subs = dict(self._subs)
        self._subs.clear()
        self._wanted.clear()
        for sub in subs.values():
            with contextlib.suppress(Exception):
                await sub.unsubscribe()
        # Drop the queued events of the ended subscriptions.
        while not self._queue.empty():
            self._queue.get_nowait()
        message = f"the reader is too slow: more than {MAX_QUEUED} events wait"
        for msg_id in subs:
            with contextlib.suppress(Exception):
                await self.send(_error_result(msg_id, "rate_limited", message))

    async def _unsubscribe(self, msg_id: Any, subscription: Any) -> None:
        sub = (
            self._subs.pop(subscription, None)
            if isinstance(subscription, int)
            else None
        )
        if sub is None:
            raise HAFailure("not_found", "Subscription not found.")
        self._wanted.pop(subscription, None)
        await sub.unsubscribe()
        await self._result(msg_id)

    async def _send_events(self) -> None:
        while True:
            msg_id, kind, event = await self._queue.get()
            if msg_id not in self._subs:
                continue
            if not await self._gateway.passes(self._agent_id, event):
                continue
            if msg_id not in self._subs:
                continue  # the subscription ended during the scope check
            if kind == "events":
                await self.send({"id": msg_id, "type": "event", "event": event})
                continue
            data = event.get("data") or {}
            entity_id = data.get("entity_id")
            wanted = self._wanted.get(msg_id)
            if not isinstance(entity_id, str) or (
                wanted is not None and entity_id not in wanted
            ):
                continue
            new = data.get("new_state")
            change: dict[str, Any] = (
                {"a": {entity_id: compressed(new)}}
                if isinstance(new, Mapping)
                else {"r": [entity_id]}
            )
            await self.send({"id": msg_id, "type": "event", "event": change})


def _error_result(msg_id: Any, code: str, message: str) -> dict[str, Any]:
    """An HA WebSocket result message with success false."""
    return {
        "id": msg_id,
        "type": "result",
        "success": False,
        "error": {"code": WS_CODES.get(code, code), "message": message},
    }
