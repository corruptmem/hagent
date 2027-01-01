"""The HTTP server of the app: the management API and, later, the UI.

``HttpServer`` is a component. It serves one aiohttp application on the
configured port. Other areas add their routes with ``add_routes`` and their
middleware with ``add_middleware``. They must do this before the server
starts, because aiohttp freezes the routes at start. The normal place is
``default_components()`` in ``app.py``::

    http = HttpServer()
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    return [agents, http]

Keep ``HttpServer`` last in the component list. ``App`` then starts it after
the components that serve its routes, and stops it before them.

The event WebSocket also carries the **pulse** (TASK-231.1): one message
each second with the responsiveness of the app (``pulse``, set by the
diagnostics). The pulse goes only to the WebSocket queues, not through
``ChangeEvents``, so no in-process listener gets it. The pulse task runs
only while a WebSocket is open. A full queue skips a pulse and keeps the
client.

Middleware order: the JSON error middleware runs first. It converts an
``ApiError`` from any later middleware or handler to a JSON response. The
middlewares from ``add_middleware`` run next, in the order of the calls, and
then the handler. Each answer forbids a frame in a page of another origin
(TASK-292.15): the UI and the API run with the rights of the operator, so another
page must not lead a click on them. Task-18 adds the Ingress source-address
check (design section 6.1) with ``add_middleware``, so that the check runs
before every route.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from aiohttp import WSMsgType, web
from aiohttp.typedefs import Handler, Middleware

from hagent_app.health import HEALTH_PATH, publish_port
from hagent_app.http.errors import ApiError, error_response, json_response
from hagent_app.http.events import TEXT_TOPIC, ChangeEvent, ChangeEvents

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

# The app runs in a container, and the host publishes its port. So the server
# must accept requests on every interface of the container. ``IngressGuard``
# limits the source address.
DEFAULT_HOST = "0.0.0.0"  # noqa: S104
EVENTS_PATH = "/api/events"
EVENT_QUEUE_SIZE = 256
# The most seconds that the stop waits for open requests and WebSocket
# connections (the link, the UI event stream) to end. Then aiohttp cancels
# their handlers. The aiohttp default is 60 s, much longer than the stop
# budget of the app (TASK-135).
SHUTDOWN_SECONDS = 1.0
POLICY_HEADER = "Content-Security-Policy"
FRAME_POLICY = "frame-ancestors 'self'"
# The time between two pulse messages (TASK-231.1).
PULSE_SECONDS = 1.0


@web.middleware
async def _error_middleware(
    request: web.Request, handler: Handler
) -> web.StreamResponse:
    try:
        return await handler(request)
    except ApiError as err:
        return error_response(err.status, err.code, err.message, err.details)
    except web.HTTPException as err:
        if err.status < 400:  # noqa: PLR2004 - redirects pass through
            raise
        code = err.reason.lower().replace(" ", "_")
        return error_response(err.status, code, err.reason)


async def _own_frames(request: web.Request, response: web.StreamResponse) -> None:
    """Permit a frame of the answer only in a page of the same origin. A handler
    can name its own rule. An answer outside ``/api/`` keeps its own policy: the
    webhook answers have ``sandbox``."""
    policy = response.headers.get(POLICY_HEADER)
    if policy is None:
        response.headers[POLICY_HEADER] = FRAME_POLICY
    elif "frame-ancestors" not in policy and request.path.startswith("/api/"):
        response.headers[POLICY_HEADER] = f"{policy}; {FRAME_POLICY}"


class HttpServer:
    """The aiohttp server component."""

    name = "http"

    def __init__(self, *, host: str = DEFAULT_HOST, port: int | None = None) -> None:
        self.events = ChangeEvents()
        self._host = host
        self._port = port
        self._routes: list[web.AbstractRouteDef] = []
        self._middlewares: list[Middleware] = []
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._clients: set[asyncio.Queue[ChangeEvent | None]] = set()
        # TASK-231.1: the pulse of the event WebSocket. ``pulse`` gives the
        # data of one pulse message, ``pulse_history`` the extra data of the
        # ``ready`` message. ``None``: no pulse.
        self.pulse: Callable[[], dict[str, Any]] | None = None
        self.pulse_history: Callable[[], dict[str, Any]] | None = None
        self._pulse_task: asyncio.Task[None] | None = None
        self._unsubscribe = self.events.subscribe(self._fan_out)
        self.add_routes(
            [
                web.get(EVENTS_PATH, self._events_ws),
                web.get(HEALTH_PATH, self._health),
            ]
        )

    # ------------------------------------------------------------ hooks

    def add_routes(self, routes: Iterable[web.AbstractRouteDef]) -> None:
        """Add routes. Call this before the server starts."""
        self._check_not_started()
        self._routes.extend(routes)

    def add_middleware(self, middleware: Middleware) -> None:
        """Add a middleware that runs before the routes. Call it before start."""
        self._check_not_started()
        self._middlewares.append(middleware)

    def _check_not_started(self) -> None:
        if self._runner is not None:
            msg = "add routes and middleware before the HTTP server starts"
            raise RuntimeError(msg)

    # -------------------------------------------------------- lifecycle

    def make_app(self) -> web.Application:
        """Build the aiohttp application with every route and middleware."""
        app = web.Application(middlewares=[_error_middleware, *self._middlewares])
        app.add_routes(self._routes)
        app.on_response_prepare.append(_own_frames)
        app.on_shutdown.append(self._close_clients)
        return app

    async def start(self, ctx: AppContext) -> None:
        """Start to serve on the configured port."""
        port = ctx.config.port if self._port is None else self._port
        runner = web.AppRunner(
            self.make_app(), access_log=None, shutdown_timeout=SHUTDOWN_SECONDS
        )
        await runner.setup()
        self._runner = runner
        self._site = web.TCPSite(runner, self._host, port)
        await self._site.start()
        if self.port is not None:
            publish_port(self.port)
        _LOG.info("HTTP server listens on port %s", self.port)

    async def stop(self) -> None:
        """Close the event connections and stop the server."""
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = None
        self._site = None

    @property
    def port(self) -> int | None:
        """The bound port, also when the configured port is 0."""
        if self._runner is None:
            return None
        for address in self._runner.addresses:
            if isinstance(address, tuple):
                return int(address[1])
        return None

    @staticmethod
    async def _health(_request: web.Request) -> web.Response:
        """``GET api/health``: the event loop runs (``hagent_app.health``). It
        needs no login, so it tells nothing else."""
        return json_response({"ok": True}, headers={"Cache-Control": "no-store"})

    # ----------------------------------------------------------- events

    def _fan_out(self, event: ChangeEvent) -> None:
        for queue in list(self._clients):
            # A slow client misses a part of a growing text, and its page reads the
            # chat again. It must not lose its connection for that.
            if event.topic == TEXT_TOPIC and queue.qsize() > EVENT_QUEUE_SIZE // 2:
                continue
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A slow client loses its connection, not other clients'
                # events. It loads the data again when it reconnects.
                self._clients.discard(queue)
                with contextlib.suppress(asyncio.QueueFull):
                    queue.get_nowait()
                    queue.put_nowait(None)

    async def _close_clients(self, _app: web.Application) -> None:
        task, self._pulse_task = self._pulse_task, None
        if task is not None:
            task.cancel()
        for queue in list(self._clients):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
        self._clients.clear()

    async def _events_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        queue: asyncio.Queue[ChangeEvent | None] = asyncio.Queue(EVENT_QUEUE_SIZE)
        self._clients.add(queue)
        sender = asyncio.create_task(self._send_events(ws, queue))
        self._start_pulse()
        try:
            await ws.send_json(
                {"topic": "events", "action": "ready", "id": "", "data": self._ready()}
            )
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._clients.discard(queue)
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sender
            await ws.close()
        return ws

    # ------------------------------------------------------------ pulse

    def _ready(self) -> dict[str, Any]:
        if self.pulse_history is None:
            return {}
        try:
            return self.pulse_history()
        except Exception:
            _LOG.exception("cannot read the pulse history")
            return {}

    def _start_pulse(self) -> None:
        if self.pulse is None:
            return
        if self._pulse_task is None or self._pulse_task.done():
            self._pulse_task = asyncio.create_task(self._pulse_loop(), name="pulse")

    async def _pulse_loop(self) -> None:
        """Send one pulse each second while a WebSocket is open."""
        while self._clients and self.pulse is not None:
            await asyncio.sleep(PULSE_SECONDS)
            self._send_pulse()

    def _send_pulse(self) -> None:
        """Put one pulse in each WebSocket queue."""
        if self.pulse is None:
            return
        try:
            event = ChangeEvent("pulse", "tick", "", self.pulse())
        except Exception:
            _LOG.exception("cannot read the pulse")
            return
        for queue in list(self._clients):
            # A full queue skips this pulse and keeps the client: the next
            # pulse comes in 1 s.
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    @staticmethod
    async def _send_events(
        ws: web.WebSocketResponse, queue: asyncio.Queue[ChangeEvent | None]
    ) -> None:
        while (event := await queue.get()) is not None:
            await ws.send_json(event.to_json())
        await ws.close()
