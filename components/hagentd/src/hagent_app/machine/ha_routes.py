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
import itertools
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from aiohttp import WSCloseCode, WSMsgType, web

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
from hagent_app.machine.grants import CHANGING_TEXT
from hagent_app.machine.ha_api import (
    LIST_PART,
    MAX_READS,
    Fate,
    HAFailure,
    HAGateway,
    Make,
    Scoped,
    compressed,
    compressed_state,
    entity_fate,
    gather_quietly,
    split_target,
    state_data,
)
from hagent_app.maintenance.gate import CODE, TEXT, MaintenanceError, RunGate
from hagent_app.scheduler.specs import UNFILTERED_EVENT_TYPES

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
    "maintenance": "home_assistant_error",
}
# Runaway limit of design-machine section 6.
MAX_SUBSCRIPTIONS = 200
# The open WebSocket connections of one agent. aiohttp holds at most one
# message of each connection before the app reads it, and gives no count of its
# bytes. So each connection holds the size of one message in the share of the
# agent and in the count of all agents.
MAX_WEBSOCKETS = 16
# The time that the close of the channel waits for the machine to answer the
# close of a WebSocket.
CLOSE_SECONDS = 0.5
# The commands of one message between two pauses: other requests run then.
COMMANDS_PER_PAUSE = 100
# The events that wait for the machine on one connection. A slow reader
# past this loses its subscriptions: each gets a result message with
# success false (section 4.2).
MAX_QUEUED = 2000
# The events of one connection that wait for the HA registries (TASK-277).
# Of a state, only the newest event waits. Past this the machine loses its
# subscriptions, as with a slow reader.
MAX_HELD = 10_000
# The time between two checks of the events that wait.
HELD_CHECK_SECONDS = 0.5
# The event loop runs after this many of them.
HELD_PART = 20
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

# The error of a raw subscription that lost events with the link to HA.
LOST_TEXT = (
    "the link to Home Assistant was lost, and events that waited for this "
    "subscription are gone; subscribe again and read the states again"
)

type AgentOf = Callable[[web.Request], str]


@dataclass(eq=False, slots=True)
class _Stream:
    """One subscription of the machine. ``entities`` marks
    ``subscribe_entities``, and ``wanted`` is its filter (``None``: each).
    ``shown`` holds the entity IDs that the machine has from it."""

    msg_id: int
    entities: bool
    wanted: frozenset[str] | None = None
    sub: Subscription | None = None
    shown: set[str] = field(default_factory=set)

    def wants(self, event: Mapping[str, Any]) -> bool:
        """True if the filter of the subscription takes the event."""
        if self.wanted is None:
            return True
        data = event.get("data")
        entity_id = data.get("entity_id") if isinstance(data, Mapping) else None
        return isinstance(entity_id, str) and entity_id in self.wanted


@dataclass(frozen=True, slots=True)
class _Item:
    """An event for one subscription, and the link that it came with
    (``HAClient.link``)."""

    stream: _Stream
    event: Mapping[str, Any]
    link: int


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


async def _send_large[T](
    gateway: HAGateway,
    read: Callable[[], Awaitable[Make]],
    message: Callable[[Any], Any],
    lock: AbstractAsyncContextManager[Any],
    leave: Callable[[str], Awaitable[T]],
) -> T:
    """Send an answer that can have some MB: REST and WebSocket.

    A thread makes the text of ``message(data)`` (TASK-188). The access can end
    in each wait: the read, the thread and the ``lock``. So the last check comes
    after all of them, and ``leave`` must write with no wait before. When the
    answer holds something that the scope does not permit any more, the app
    makes it one time again from the same data. HA gets no new command."""
    make = await read()
    for _ in range(2):
        answer = await make()
        text = await asyncio.to_thread(json_text.dumps_large, message(answer.data))
        async with lock:
            if await gateway.permits(answer):
                return await leave(text)
    raise HAFailure("ha_unavailable", CHANGING_TEXT)


class HARoutes:
    """The ``/ha/api/...`` routes of one channel."""

    def __init__(
        self, gateway: HAGateway, ha: HAClient, agent_of: AgentOf, gate: RunGate
    ) -> None:
        self._gate = gate
        self._gateway = gateway
        self._ha = ha
        self._agent_of = agent_of
        self._websockets = 0
        self._open: set[web.WebSocketResponse] = set()
        self._subscriptions: set[_Stream] = set()

    def add(self, app: web.Application) -> None:
        # The stop of a server waits for its open requests, and a machine keeps
        # its WebSocket open for days.
        app.on_shutdown.append(self._shutdown)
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

    async def _shutdown(self, _app: web.Application) -> None:
        """Close each WebSocket. A limit ends the wait for a machine that does
        not answer or does not read."""

        async def close(ws: web.WebSocketResponse) -> None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(CLOSE_SECONDS):
                    await ws.close(code=WSCloseCode.GOING_AWAY)

        await asyncio.gather(*(close(ws) for ws in self._open))

    # ------------------------------------------------------------- REST

    async def _run(
        self,
        request: web.Request,
        work: Callable[[str], Awaitable[Any]],
    ) -> web.Response:
        agent_id = self._agent_of(request)
        try:
            self._gateway.count(agent_id)
            return json_response(await work(agent_id))
        except HAFailure as err:
            return rest_error(err.code, err.message)

    async def _run_large(
        self,
        request: web.Request,
        read: Callable[[str], Awaitable[Make]],
        message: Callable[[Any], Any] = lambda data: data,
    ) -> web.Response:
        """``_run`` for an answer that can have some MB (``_send_large``)."""
        agent_id = self._agent_of(request)

        async def leave(text: str) -> web.Response:
            return json_response(text=text)

        try:
            self._gateway.count(agent_id)
            return await _send_large(
                self._gateway,
                lambda: read(agent_id),
                message,
                contextlib.nullcontext(),
                leave,
            )
        except HAFailure as err:
            return rest_error(err.code, err.message)

    async def _root(self, request: web.Request) -> web.Response:
        del request
        return json_response({"message": "API running."})

    async def _config(self, request: web.Request) -> web.Response:
        return await self._run(request, lambda _a: self._gateway.config())

    async def _states(self, request: web.Request) -> web.Response:
        return await self._run_large(request, self._gateway.states)

    async def _state(self, request: web.Request) -> web.Response:
        entity_id = request.match_info["entity_id"]
        return await self._run(request, lambda a: self._gateway.state(a, entity_id))

    async def _services(self, request: web.Request) -> web.Response:
        def rows(found: dict[str, Any]) -> list[dict[str, Any]]:
            return [{"domain": d, "services": s} for d, s in sorted(found.items())]

        return await self._run_large(request, self._gateway.services, rows)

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
        return await self._run_large(
            request, lambda a: self._gateway.history(a, start, end, ids, flags)
        )

    async def _logbook(self, request: web.Request) -> web.Response:
        start = _start(request)
        end = request.query.get("end_time")
        ids = _ids(request)
        return await self._run_large(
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
        # count of its values. ``compress=False``: aiohttp compresses a large
        # message in a thread, so the scope could end between the last check and
        # the write. A local socket does not need it.
        ws = web.WebSocketResponse(
            compress=False,
            autoping=True,
            heartbeat=None,
            max_msg_size=MAX_COMMAND_BYTES,
            decode_text=False,
        )
        await ws.prepare(request)
        self._open.add(ws)
        session = _Session(
            self._gateway,
            self._ha,
            agent_id,
            ws,
            bodies,
            self._gate,
            self._subscriptions,
        )
        try:
            await session.run()
        finally:
            self._open.discard(ws)
            await session.close()
        return ws


class _Session:
    """One HA WebSocket connection of a machine."""

    def __init__(  # noqa: PLR0913, PLR0917 - the parts of one connection
        self,
        gateway: HAGateway,
        ha: HAClient,
        agent_id: str,
        ws: web.WebSocketResponse,
        bodies: Bodies,
        gate: RunGate,
        subscriptions: set[_Stream] | None = None,
    ) -> None:
        self._subscriptions = subscriptions if subscriptions is not None else set()
        self._gate = gate
        self._bodies = bodies
        self._gateway = gateway
        self._ha = ha
        self._agent_id = agent_id
        self._ws = ws
        self._streams: dict[int, _Stream] = {}
        # ``None`` only wakes the sender.
        self._queue: asyncio.Queue[_Item | None] = asyncio.Queue(MAX_QUEUED)
        # The events that wait until the app knows the scope (TASK-277).
        self._held: dict[tuple[int, str | int], _Item] = {}
        self._held_ids = itertools.count()
        self._held_due = 0.0
        # The entity streams that need all their states again: the link to
        # HA was lost, or the states were not current at the start.
        self._behind: set[_Stream] = set()
        self._sender: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        # The tasks that end a subscription that HA refused or that lost
        # events.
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
                try:
                    # The connection can be older than the maintenance mode.
                    with self._gate.enter("channel"):
                        await self._handle(item)
                except MaintenanceError:
                    await self._error(item.get("id"), CODE, TEXT)

    async def close(self) -> None:
        streams = list(self._streams.values())
        self._streams.clear()
        for stream in streams:
            await self._leave(stream)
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

    async def _large_result(
        self, msg_id: Any, read: Callable[[], Awaitable[Make]]
    ) -> None:
        """``_result`` for an answer that can have some MB (``_send_large``)."""
        await _send_large(
            self._gateway,
            read,
            lambda data: {
                "id": msg_id,
                "type": "result",
                "success": True,
                "result": data,
            },
            self._send_lock,
            self._ws.send_str,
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
            reads: Mapping[str, Callable[[], Awaitable[Make]]] = {
                "get_states": lambda: gateway.states(agent_id),
                "get_services": lambda: gateway.services(agent_id),
            } | {
                f"config/{which}_registry/list": partial(
                    gateway.registry_list, agent_id, which
                )
                for which in ("entity", "device", "area")
            }
            read = reads.get(kind)
            if read is not None:
                await self._large_result(msg_id, read)
            elif kind == "get_config":
                await self._result(msg_id, await gateway.config())
            elif kind == STATISTICS:
                self._start_read(msg_id, lambda: gateway.statistics(agent_id, message))
            elif kind == "call_service":
                await self._call_service(msg_id, message)
            elif kind == "subscribe_events":
                await self._subscribe(msg_id, message.get("event_type"), entities=False)
            elif kind == "subscribe_entities":
                await self._subscribe(msg_id, None, entities=True, message=message)
            elif kind == "unsubscribe_events":
                await self._unsubscribe(msg_id, message.get("subscription"))
            else:
                await self._error(msg_id, "not_supported", f"Unknown command: {kind}")
        except HAFailure as err:
            await self._error(msg_id, err.code, err.message)

    def _start_read(self, msg_id: Any, read: Callable[[], Awaitable[Make]]) -> None:
        """Run a long read in a task of its own (MAX_STATISTICS_READS)."""
        if len(self._reads) >= MAX_STATISTICS_READS:
            msg = (
                f"more than {MAX_STATISTICS_READS} statistics reads at the same"
                " time on one connection"
            )
            raise HAFailure("rate_limited", msg)
        task = asyncio.create_task(self._run_read(msg_id, read))
        self._reads.add(task)
        task.add_done_callback(self._reads.discard)

    async def _run_read(self, msg_id: Any, read: Callable[[], Awaitable[Make]]) -> None:
        try:
            await self._large_result(msg_id, read)
        except ConnectionError:
            pass  # The machine went away.
        except HAFailure as err:
            await self._read_failed(msg_id, err.code, err.message)
        except Exception:
            _LOG.exception("machine HA: a read of agent %s failed", self._agent_id)
            await self._read_failed(msg_id, "upstream_error", "the read failed")

    async def _read_failed(self, msg_id: Any, code: str, message: str) -> None:
        # The connection can be closed now: the machine went away.
        with contextlib.suppress(Exception):
            await self._error(msg_id, code, message)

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
        if msg_id in self._streams:
            raise HAFailure("bad_request", "subscription id already in use")
        what = "subscribe_entities" if entities else "subscribe_events"
        await self._gateway.subscribe_check(self._agent_id, what)
        if len(self._subscriptions) >= MAX_SUBSCRIPTIONS:
            msg = f"more than {MAX_SUBSCRIPTIONS} subscriptions for one agent"
            raise HAFailure("rate_limited", msg)
        stream = _Stream(msg_id, entities)
        if entities and message is not None:
            ids = message.get("entity_ids")
            if isinstance(ids, list):
                stream.wanted = frozenset(e for e in ids if isinstance(e, str))

        def handler(event: dict[str, Any]) -> None:
            if not stream.wants(event):
                return  # It must not fill the queue.
            try:
                self._queue.put_nowait(_Item(stream, event, self._ha.link))
            except asyncio.QueueFull:
                self._overflowed()

        def refused(_sub: Subscription, err: HAError) -> None:
            # The result of the subscribe has the lock first, if it waits.
            text = f"HA refused the subscription: {err}"[:300]
            self._spawn_end(stream, "upstream_error", text)

        # Reserve before the first wait so simultaneous sockets share the cap.
        self._subscriptions.add(stream)
        try:
            stream.sub = await self._ha.subscribe_events(
                handler,
                "state_changed" if entities else (event_type or None),
                on_refused=refused,
                on_lost=self._lost,
            )
        except HATooLargeError as err:
            raise HAFailure("too_large", str(err)) from None
        except (HAError, TimeoutError) as err:
            raise HAFailure("ha_unavailable", f"HA failed: {err}") from None
        finally:
            if stream.sub is None:
                self._subscriptions.discard(stream)
        self._streams[msg_id] = stream
        # The lock keeps each event of the subscription after its result
        # (and after the first state list of subscribe_entities), as HA does.
        async with self._send_lock:
            await self._send_unlocked(
                {"id": msg_id, "type": "result", "success": True, "result": None}
            )
            if entities:
                await self._send_states(stream, first=True)

    async def _send_states(self, stream: _Stream, *, first: bool = False) -> None:
        """Send all states of ``subscribe_entities``: at its start
        (``first``), and after the link to HA was lost. The caller holds the
        lock. While the app has no present states or no scope, all of them
        come later.

        A state that the scope cannot permit yet comes later, as an event. An
        entity that the machine knows and that is gone, or out of the scope,
        gets a removal."""
        for _ in range(MAX_READS):
            async with self._gateway.builds:
                present = await self._gateway.present(self._agent_id)
                if present is None:
                    break
                found = await self._list(stream, *present)
            if not self._owns(stream):
                return
            if found is None:
                continue
            # Nothing waits from the last check in ``_list`` to the write.
            added, waiting = found
            self._behind.discard(stream)
            for item in waiting:
                self._hold(item)
            change: dict[str, Any] = {"a": added}
            open_ids = {item.event["data"]["entity_id"] for item in waiting}
            if gone := stream.shown - added.keys() - open_ids:
                change["r"] = sorted(gone)
                stream.shown -= gone
            stream.shown.update(added)
            self._wake()
            await self._send_unlocked(
                {"id": stream.msg_id, "type": "event", "event": change}
            )
            return
        if not self._owns(stream):
            return
        self._behind.add(stream)
        self._wake()
        if first:
            await self._send_unlocked(
                {"id": stream.msg_id, "type": "event", "event": {"a": {}}}
            )

    async def _list(
        self, stream: _Stream, scoped: Scoped, states: list[Any]
    ) -> tuple[dict[str, Any], list[_Item]] | None:
        """The states for ``_send_states``, and the ones that must wait. The
        event loop runs between two parts. ``None`` when the scope or the
        stream ended in that time."""
        added: dict[str, Any] = {}
        waiting: list[_Item] = []
        link = self._ha.link
        for start in range(0, len(states), LIST_PART):
            if start:
                await asyncio.sleep(0)
                if not self._owns(stream) or not self._gateway.holds(scoped):
                    return None
            for state in states[start : start + LIST_PART]:
                entity_id = state.entity_id
                if stream.wanted is not None and entity_id not in stream.wanted:
                    continue
                fate = entity_fate(scoped.scope, entity_id)
                if fate == "pass":
                    added[entity_id] = compressed_state(state)
                elif fate == "hold":
                    waiting.append(_Item(stream, _state_event(state), link))
        return added, waiting

    def _wake(self) -> None:
        """Let the sender look at the events that wait."""
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)

    def _lost(self) -> None:
        """The link to HA is lost. No event from before it may count as the
        present state. An entity stream gets its states again. A raw stream
        has no such list, so it ends when events of it waited."""
        lost = {item.stream for item in self._held.values()}
        self._held.clear()
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if item is not None:
                lost.add(item.stream)
        for stream in self._streams.values():
            if stream.entities:
                self._behind.add(stream)
        for stream in lost:
            self._missed(stream)
        self._wake()

    def _missed(self, stream: _Stream) -> None:
        """An event of the stream is gone with the link."""
        if not stream.entities:
            self._spawn_end(stream, "ha_unavailable", LOST_TEXT)

    def _spawn_end(self, stream: _Stream, code: str, text: str) -> None:
        task = asyncio.create_task(self._end(stream, code, text))
        self._refusals.add(task)
        task.add_done_callback(self._refusals.discard)

    async def _end(self, stream: _Stream, code: str, text: str) -> None:
        """End one subscription: the machine gets an error result for its ID
        (section 4.2)."""
        async with self._send_lock:
            if not self._owns(stream):
                return
            del self._streams[stream.msg_id]
            self._forget(stream)
            try:
                with contextlib.suppress(Exception):
                    await self._send_unlocked(_error_result(stream.msg_id, code, text))
            finally:
                await self._leave(stream)

    def _owns(self, stream: _Stream) -> bool:
        """False after the end of the stream, also when a later one has its
        ID."""
        return self._streams.get(stream.msg_id) is stream

    def _forget(self, stream: _Stream) -> None:
        self._behind.discard(stream)
        self._held = {k: v for k, v in self._held.items() if v.stream is not stream}

    async def _leave(self, stream: _Stream) -> None:
        self._subscriptions.discard(stream)
        if stream.sub is not None:
            with contextlib.suppress(Exception):
                await stream.sub.unsubscribe()

    def _overflowed(
        self,
        reason: str = f"the reader is too slow: more than {MAX_QUEUED} events wait",
    ) -> None:
        """Too many events wait: end each subscription once (section 4.2)."""
        if self._overflow is not None and not self._overflow.done():
            return
        _LOG.warning(
            "machine HA events of agent %s: %s; the channel ends its %d subscriptions",
            self._agent_id,
            reason,
            len(self._streams),
        )
        self._overflow = asyncio.create_task(self._end_subscriptions(reason))

    async def _end_subscriptions(self, reason: str) -> None:
        streams = list(self._streams.values())
        self._behind.clear()
        self._held.clear()
        while not self._queue.empty():
            self._queue.get_nowait()
        # Keep each remaining stream visible to close() during the waits.
        for stream in streams:
            if self._owns(stream):
                del self._streams[stream.msg_id]
                await self._leave(stream)
        for stream in streams:
            with contextlib.suppress(Exception):
                await self.send(_error_result(stream.msg_id, "rate_limited", reason))

    async def _unsubscribe(self, msg_id: Any, subscription: Any) -> None:
        stream = (
            self._streams.pop(subscription, None)
            if isinstance(subscription, int)
            else None
        )
        if stream is None:
            raise HAFailure("not_found", "Subscription not found.")
        self._forget(stream)
        await self._leave(stream)
        await self._result(msg_id)

    def _hold(self, item: _Item) -> None:
        """Keep an event until the app knows if the scope permits it."""
        key = self._key(item)
        self._held.pop(key, None)
        self._held[key] = item
        if len(self._held) > MAX_HELD:
            self._overflowed(f"more than {MAX_HELD} events wait for the HA registries")

    def _key(self, item: _Item) -> tuple[int, str | int]:
        """One key for the states of an entity: the newest event holds its
        current state. Each other event has a key of its own."""
        entity_id = (item.event.get("data") or {}).get("entity_id")
        if item.event.get("event_type") == "state_changed" and isinstance(
            entity_id, str
        ):
            return item.stream.msg_id, entity_id
        return item.stream.msg_id, next(self._held_ids)

    async def _next_item(self) -> _Item | None:
        """The next event, or ``None`` when it is time to check what waits."""
        if not (self._held or self._behind):
            return await self._queue.get()
        left = self._held_due - time.monotonic()
        if left <= 0:
            return None
        try:
            async with asyncio.timeout(left):
                return await self._queue.get()
        except TimeoutError:
            return None

    async def _send_events(self) -> None:
        while True:
            item = await self._next_item()
            if (self._held or self._behind) and time.monotonic() >= self._held_due:
                await self._release()
                self._held_due = time.monotonic() + HELD_CHECK_SECONDS
            if item is not None and await self._deliver(item) == "hold":
                self._hold(item)
            # A queue with events and a socket with room do not wait. In a burst,
            # each machine would send its whole queue in one step (TASK-188).
            await asyncio.sleep(0)

    async def _deliver(self, item: _Item) -> Fate:
        """Send the event if the scope permits it now. The check comes under
        the send lock, and nothing waits between it and the write: a slow
        socket must not make an old permission count."""
        for _ in range(MAX_READS):
            async with self._send_lock:
                if not self._owns(item.stream):
                    return "drop"
                if item.link != self._ha.link:
                    self._missed(item.stream)
                    return "drop"
                fate = self._gateway.fate(self._agent_id, item.event)
                if fate == "hold":
                    return fate
                if fate is not None:
                    # An older state of the entity must not follow this one.
                    self._held.pop(self._key(item), None)
                    await self._write(item, removed=fate == "drop")
                    return fate
            if not await self._gateway.known(self._agent_id):
                return "drop"
        return "hold"  # The definition changes again and again.

    async def _release(self) -> None:
        """Send what waited and what the scope permits now."""
        for stream in list(self._behind):
            async with self._send_lock:
                if self._owns(stream) and stream in self._behind:
                    await self._send_states(stream)
        for number, (key, item) in enumerate(list(self._held.items())):
            if number % HELD_PART == HELD_PART - 1:
                await asyncio.sleep(0)
            if self._gateway.fate(self._agent_id, item.event) == "hold":
                continue  # the usual answer: no lock
            if self._held.get(key) is not item:
                continue  # a newer event took its place
            del self._held[key]
            if await self._deliver(item) == "hold":
                self._held.setdefault(key, item)

    async def _write(self, item: _Item, *, removed: bool) -> None:
        """Send the event. The caller holds the lock. ``removed``: the entity
        is out of the scope. A machine that has it from an entity stream gets
        one removal, so that no old state stays; else nothing goes out."""
        stream, change = item.stream, item.event
        if stream.entities:
            data = item.event.get("data") or {}
            entity_id, new = data.get("entity_id"), data.get("new_state")
            if not isinstance(entity_id, str):
                return
            if isinstance(new, Mapping) and not removed:
                stream.shown.add(entity_id)
                change = {"a": {entity_id: compressed(new)}}
            elif entity_id in stream.shown:
                stream.shown.discard(entity_id)
                change = {"r": [entity_id]}
            else:
                return
        elif removed:
            return
        await self._send_unlocked(
            {"id": stream.msg_id, "type": "event", "event": change}
        )


def _state_event(state: Any) -> dict[str, Any]:
    """A ``state_changed`` event of a state from the cache."""
    data = {"entity_id": state.entity_id, "new_state": state_data(state)}
    return {"event_type": "state_changed", "data": data}


def _error_result(msg_id: Any, code: str, message: str) -> dict[str, Any]:
    """An HA WebSocket result message with success false."""
    return {
        "id": msg_id,
        "type": "result",
        "success": False,
        "error": {"code": WS_CODES.get(code, code), "message": message},
    }
