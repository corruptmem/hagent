"""The integration link: a WebSocket server for the HA integration.

The HA integration (``components/integration/custom_components/hagent``) runs inside
HA Core. It connects to ``LINK_PATH`` from HA Core, so the Ingress guard
exempts exactly that path. The link authenticates each
connection itself: the upgrade request must carry the shared secret in the
``Authorization`` header. Otherwise the app answers 401 and does not open the
WebSocket. ``docs/link.md`` describes the messages.

Terms:

- **Agent snapshot**: the data of one agent that the integration shows on
  the agent device (name, status, last result, cost today, and so on).
- **Delivered result**: a result that the app returned to a waiting
  ``invoke`` command. The integration fires ``hagent_result`` only for
  results that it did not receive as response data.
- **Managed input** (TASK-271): an HA entity that an agent defines and that a
  person or an automation changes in HA. The command ``input`` carries the
  change. ``InputsComponent`` checks it and gives it to the router.
- **Run mark** (TASK-153): the start or the end of an invocation of an
  agent. A run mark sends the snapshot of the agent at once, with the new
  ``status``, ``running`` and ``last_result``.
- **Radio tap** (TASK-254.1): on request, the integration reads the
  advert table of each HA Bluetooth scanner and sends new records with
  the command ``radio_records``. The ``hello`` holds the settings (the
  ``radio`` section of the options, off by default). ``radio_sink``
  receives the records: the radio store (TASK-254.2).
- **Duration cache** (TASK-153): the duration fields of the snapshot
  (``last_invocation``) of each agent, with the loop time
  of the read. A snapshot reads the durations again only when the cache is
  older than ``agent_update_seconds``. A run mark inside the interval
  schedules one deferred mark at the end of the interval, so the last
  snapshot holds fresh durations. So an agent that runs every few seconds
  does not fill the HA recorder with duration changes, and a snapshot
  does not query the durations each time.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import socket
import sqlite3
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, Protocol

from aiohttp import WSMsgType, web

from hagent_app.agents import Agent, AgentReader, AgentSwitch
from hagent_app.agents.models import AgentNotFoundError
from hagent_app.ha.config_files import CODES, FILES_REVISION, FileError, LinkState
from hagent_app.ha.state_cache import ReportedTimes
from hagent_app.harness.descriptor import Feature, has
from hagent_app.harness.turns import TURN_SOURCE_LIKE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.ingress.client import client_of
from hagent_app.link import durations as duration_rows
from hagent_app.link.config import LinkConfig
from hagent_app.link.protocol import (
    APPROVAL_DELIVERY,
    CONFIG_FILES,
    CONFIG_FILES_RESULT,
    CONFIG_FILES_STATE,
    CREDIT,
    DATABASE,
    EVENT_SECONDS,
    INSTALLATION_BUDGETS,
    INVALID_MESSAGE,
    KINDS_REVISION,
    LAST_INVOCATION,
    LAST_REPORTED,
    LAST_REPORTED_RESULT,
    LAST_REPORTED_REVISION,
    LAST_REPORTED_SECONDS,
    LINK_PATH,
    MAX_MESSAGE_BYTES,
    MAX_OUTPUTS_BYTES,
    NOT_FOUND,
    OUTPUT_EVENT,
    OUTPUT_EVENT_RESULT,
    OUTPUT_IMAGE,
    OUTPUTS_WITHHELD,
    PROTOCOL_REVISION,
    PROTOCOL_VERSION,
    RADIO,
    RADIO_RECORDS,
    REVISION_HEADER,
    SPEND,
    STATUS_BUDGET,
    STATUS_ERROR,
    STATUS_IDLE,
    STATUS_OFF,
    STATUS_RUNNING,
    STATUS_STOPPED,
    STATUS_UNAVAILABLE,
    TIMEOUT,
    UNKNOWN_COMMAND,
    LinkError,
    agent_snapshot,
    credit_state,
    error_response,
    event_error,
    for_revision,
    integration_revision,
    last_result_data,
    parse_input,
    parse_invoke,
    response,
    spend_state,
)
from hagent_app.link.secret import (
    create_secret,
    load_or_create_secret,
    secret_matches,
)
from hagent_app.outputs.store import new_context_id
from hagent_app.radio import (
    RadioConfig,
    RadioSink,
    parse_batch,
    radio_state,
)
from hagent_app.router.errors import RouterNotRunningError
from hagent_app.router.models import (
    NOT_RUNNING,
    REMOVED_SOURCES,
    InvocationResult,
)
from hagent_app.router.store import path_sql
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.router import RouterComponent

_LOG = logging.getLogger(__name__)

INFO_PATH = "/api/integration"
# How long the end of a link can take after a new secret.
CLOSE_SECONDS = 5.0
SECRET_PATH = INFO_PATH + "/secret"
STATE_PATH = INFO_PATH + "/state"
# Outgoing messages per connection. A slow client loses its connection; it
# loads every agent again when it reconnects.
SEND_QUEUE_SIZE = 1024

# The spend of an agent today, the rest of its budget, and the start of the budget
# day of both.
type CostSource = Callable[[str], Awaitable[tuple[Decimal, Decimal, datetime]]]
# The spent daily budgets of an agent as JSON objects (TASK-131).
type BudgetSource = Callable[[str], Awaitable[list[dict[str, Any]]]]
# The open pins of an agent (TASK-158): ``{"open", "titles"}``.
type PinSource = Callable[[str], Awaitable[dict[str, Any]]]
# The spent budgets of the harnesses as JSON objects (TASK-208.6).
type InstallationBudgetSource = Callable[[], Awaitable[list[dict[str, Any]]]]
# The status of an agent that is on, from its harness (TASK-210.9), or
# ``None`` for a harness with no status of its own.
type StatusSource = Callable[[Agent], Awaitable[str | None]]


# A machine in these states makes no call.
_NOT_RUNNING = frozenset({STATUS_UNAVAILABLE, STATUS_ERROR, STATUS_STOPPED})


class OutputSource(Protocol):
    """The managed outputs of an agent for its snapshot (task-64)."""

    async def link_outputs(self, agent_id: str) -> list[dict[str, Any]]:
        """The outputs with their values, in the link form."""
        ...

    async def link_devices(self, agent_id: str) -> list[dict[str, Any]]:
        """The managed devices (TASK-137), in the link form."""
        ...

    async def image(
        self, agent_id: str, key: str, sha256: str
    ) -> tuple[str, bytes] | None:
        """The type and the bytes of an image, or ``None``."""
        ...


class InputPort(Protocol):
    """The managed inputs of an agent (TASK-271): ``InputsComponent``."""

    async def link_inputs(self, agent_id: str) -> list[dict[str, Any]]:
        """The inputs with their values, in the link form."""
        ...

    async def change(  # noqa: PLR0913 - one value for each field of the command
        self,
        agent_id: str,
        key: str,
        value: Any,
        *,
        user_id: str | None,
        user_name: str | None,
        context_id: str | None,
        unit: tuple[str | None] | None,
    ) -> dict[str, Any]:
        """Take a change from HA. Raise ``StoreError`` when it is refused."""
        ...


# The answers of the integration to a message with an ID.
_ANSWERS = frozenset({OUTPUT_EVENT_RESULT, CONFIG_FILES_RESULT, LAST_REPORTED_RESULT})


class _Connection:
    """One authenticated integration connection."""

    def __init__(
        self,
        ws: web.WebSocketResponse,
        revision: int,
        transport: asyncio.Transport | None = None,
    ) -> None:
        self.ws = ws
        self.transport = transport
        self.sender: asyncio.Task[None] | None = None
        # The link revision of the integration (``REVISION_HEADER``).
        self.revision = revision
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(
            SEND_QUEUE_SIZE
        )
        self.tasks: set[asyncio.Task[None]] = set()
        # The events that wait for their answer, by event ID (TASK-272).
        self.fired: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # The rows of a ``last_reported`` answer that is not complete, by ID.
        self.reported: dict[str, list[Any]] = {}
        self.opened = 0
        # The last ``config_files_state`` (TASK-300): the option of HA, and an ID of
        # the start of HA.
        self.files_allowed: bool | None = None
        self.files_boot: str | None = None
        # True after ``close``: the app takes no more message.
        self.closed = False

    def send(self, message: dict[str, Any]) -> None:
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            _LOG.warning("the integration link is too slow; closing it")
            self.close()

    def close(self) -> None:
        self.closed = True
        with contextlib.suppress(asyncio.QueueEmpty):
            while True:
                self.queue.get_nowait()
        self.queue.put_nowait(None)
        # No answer comes on a closed connection.
        for answer in self.fired.values():
            answer.cancel()

    async def end(self) -> None:
        """End the socket in ``CLOSE_SECONDS``, also when the client reads nothing
        and the sender waits for it."""
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_SECONDS):
                if self.sender is not None:
                    # The sender ends the socket after the last message.
                    await asyncio.wait({self.sender})
                await self.ws.close()
        if self.sender is not None:
            self.sender.cancel()
        if self.transport is not None:
            self.transport.abort()


class LinkComponent:
    """The integration link. List it after ``router`` in ``default_components``.

    ``exempt_paths`` is the value for ``IngressGuard(exempt_paths=...)``. It
    holds only the exact link path, not its subpaths.
    """

    name = "link"
    exempt_paths = (LINK_PATH,)

    def __init__(  # noqa: PLR0913 - one source for each part of a snapshot
        self,
        events: ChangeEvents,
        router: RouterComponent,
        *,
        cost: CostSource | None = None,
        outputs: OutputSource | None = None,
        inputs: InputPort | None = None,
        budgets: BudgetSource | None = None,
    ) -> None:
        self._events = events
        # The status of a machine agent (TASK-210.9).
        self.status: StatusSource | None = None
        # The open pins of the agents (TASK-158): ``PinsComponent``.
        self.pins: PinSource | None = None
        # The OpenRouter credit balance (TASK-186): ``CreditWatcher.status``.
        self.credit: Callable[[], dict[str, Any] | None] | None = None
        # The spend comparison (TASK-293.12): ``ProvidersComponent.spend_status``.
        self.spend: Callable[[], dict[str, Any] | None] | None = None
        # The database size (TASK-219): ``DiagnosticsComponent.database_state``.
        self.database: Callable[[], dict[str, Any]] | None = None
        # The spent daily budgets of an agent (TASK-131).
        self._budgets = budgets
        # The spent budgets of the harnesses (TASK-208.6), and the list that
        # the link sent last. The refresher
        # sends the list again when it changed (``_check_installation``).
        self.installation_budgets: InstallationBudgetSource | None = None
        self._installation_sent: list[dict[str, Any]] | None = None
        self._installation_due = False
        self._router = router
        self._cost = cost
        # The managed outputs of each agent (task-64): ``OutputsComponent``.
        self._outputs = outputs
        # The managed inputs of each agent (TASK-271): ``InputsComponent``.
        self._inputs = inputs
        # The longest wait for the answer to an event (the tests shorten it).
        self.event_seconds = EVENT_SECONDS
        self._ctx: AppContext | None = None
        self._config = LinkConfig()
        # The radio tap (TASK-254.1): its settings and the sink of the
        # records. The app sets the radio store (TASK-254.2) as the sink.
        # With no sink, the link takes the records and drops them.
        self._radio = RadioConfig()
        self.radio_sink: RadioSink | None = None
        self._radio_seen = False
        # The setting ``true_last_reported`` (TASK-303).
        self.true_last_reported: Callable[[], bool] = lambda: False
        self._secret = ""
        self._renewing = asyncio.Lock()
        self._reader: AgentReader | None = None
        # Only the on/off switch: the link changes no definition.
        self._service: AgentSwitch | None = None
        self._connections: set[_Connection] = set()
        # The connections that wait for their hello.
        self._opening: set[_Connection] = set()
        # A snapshot leaves in the order in which the app read it.
        self._sending = asyncio.Lock()
        # Counts the connections: the newest one gets the events.
        self._count = 0
        self._dirty: set[str] = set()
        # The agents with a chat event, and the harness status of each agent that
        # the link sent last. The events are many, so the link sends a snapshot
        # only when the status changed.
        self._check: set[str] = set()
        self._own_sent: dict[str, str | None] = {}
        # The duration cache of each agent (loop time of the read, the
        # fields), and the deferred marks that refresh it (TASK-153).
        self._durations: dict[str, tuple[float, dict[str, dict[str, Any] | None]]] = {}
        self._deferred: dict[str, asyncio.TimerHandle] = {}
        self._wake = asyncio.Event()
        self._last: dict[str, dict[str, Any]] = {}
        # The agents whose outputs the link leaves out for their size, so
        # that the log gets one line for each change (review R2).
        self._withheld: set[str] = set()
        # Invocations that an invoke command waits for, and invocations
        # whose caller got an error (on_timeout: cancel).
        self._waiting: set[str] = set()
        self._suppressed: set[str] = set()
        self._tasks: list[asyncio.Task[None]] = []
        self._refreshes: set[asyncio.Task[None]] = set()
        self._unsubscribe: Callable[[], None] | None = None
        router.add_result_listener(self._on_result)
        router.add_activity_listener(self._on_activity)

    # ------------------------------------------------------------ lifecycle

    async def start(self, ctx: AppContext) -> None:
        """Load the secret, then accept connections."""
        self._config = ctx.config.section("link", LinkConfig)
        self._radio = ctx.config.section("radio", RadioConfig)
        self._secret = await asyncio.to_thread(
            load_or_create_secret, ctx.config.data_dir
        )
        self._ctx = ctx
        ctx.states.reported_source = self._ask_reported
        self._reader = AgentReader(ctx.db)
        self._service = AgentSwitch(ctx.db, self._events)
        self._wake = asyncio.Event()
        self._unsubscribe = self._events.subscribe(self._on_change)
        self._tasks = [
            asyncio.create_task(self._refresher(), name="link-refresh"),
            asyncio.create_task(self._ticker(), name="link-tick"),
        ]
        _LOG.info(
            "add the integration in HA by hand: host %s, port %s",
            self._host(),
            ctx.config.port,
        )

    async def stop(self) -> None:
        """Close every connection and stop the background tasks."""
        if self._ctx is not None:
            self._ctx.states.reported_source = None
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for conn in self._connections | self._opening:
            conn.close()
        for handle in self._deferred.values():
            handle.cancel()
        self._deferred.clear()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self._ctx = None

    @property
    def secret(self) -> str:
        """The shared secret. Empty before start."""
        return self._secret

    def routes(self) -> list[web.RouteDef]:
        """The link WebSocket, and the guarded routes of the set-up information,
        of the state and of a new secret."""
        return [
            web.get(LINK_PATH, self._link_ws),
            web.get(INFO_PATH, self._info),
            web.get(STATE_PATH, self._state),
            web.post(SECRET_PATH, self._new_secret),
        ]

    # ------------------------------------------------------------- routes

    async def _info(self, _request: web.Request) -> web.Response:
        """``GET api/integration``: what the integration set-up needs.

        This route is not under the exempt link path, so the Ingress guard
        checks it like every other route.
        """
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the link is not running")
        return json_response(
            {
                "host": self._host(),
                "port": self._ctx.config.port,
                "path": LINK_PATH,
                "secret": self._secret,
                "protocol": PROTOCOL_VERSION,
                "revision": PROTOCOL_REVISION,
                "connections": len(self._open()),
            }
        )

    def _open(self) -> list[_Connection]:
        """The connections that the app uses."""
        return [c for c in self._connections if not c.closed]

    def _retire(self, conn: _Connection) -> None:
        """Take the connection out of use."""
        self._opening.discard(conn)
        if conn not in self._connections:
            return
        self._connections.discard(conn)
        if not self._connections and self.radio_sink is not None:
            # The radio store marks the time without records (TASK-254.2).
            self.radio_sink.link_state(False)

    async def _state(self, _request: web.Request) -> web.Response:
        """``GET api/integration/state``: the state for the UI, with no secret."""
        return json_response(
            {
                "connections": len(self._open()),
                "config_files": self.files_state().name,
                "last_reported": self._reported_state(),
            }
        )

    async def _new_secret(self, request: web.Request) -> web.Response:
        """``POST api/integration/secret``: make a new secret, and answer like
        ``GET api/integration``. The Ingress guard checks this route too."""
        await self.renew_secret()
        return await self._info(request)

    async def renew_secret(self) -> None:
        """Make a new secret and close each link connection (TASK-293.15)."""
        ctx = self._ctx
        if ctx is None:
            raise ApiError(503, "not_ready", "the link is not running")
        async with self._renewing:
            try:
                self._secret = await asyncio.to_thread(
                    create_secret, ctx.config.data_dir
                )
            except OSError as err:
                _LOG.exception("cannot write the new link secret")
                msg = "the app cannot write the new link secret; the old one stays"
                raise ApiError(500, "secret_not_saved", msg) from err
            open_now = self._connections | self._opening
            for conn in open_now:
                # Not at the end of the queue: the sender can wait for a client
                # that reads nothing.
                self._retire(conn)
                conn.close()
                task = asyncio.create_task(conn.end())
                self._refreshes.add(task)
                task.add_done_callback(self._refreshes.discard)
        _LOG.warning(
            "the integration link has a new secret; closed %d connections",
            len(open_now),
        )

    def output_state(self, agent_id: str) -> Literal["link_down", "withheld"] | None:
        """Why HA cannot show the outputs of the agent now, or ``None``:
        no link is open, or the link leaves out the outputs for their size."""
        if not self._open():
            return "link_down"
        if agent_id in self._withheld:
            return "withheld"
        return None

    def integration_revision(self) -> int | None:
        """The newest revision of the connected integrations (TASK-272), or
        ``None`` with no integration."""
        return max((c.revision for c in self._open()), default=None)

    async def _link_ws(self, request: web.Request) -> web.StreamResponse:
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the link is not running")
        secret = self._secret
        if not secret_matches(secret, request.headers.get("Authorization")):
            _LOG.warning("refused an integration link from %s", client_of(request))
            raise ApiError(401, "unauthorized", "the link secret is not valid")
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_MESSAGE_BYTES)
        await ws.prepare(request)
        revision = integration_revision(request.headers.get(REVISION_HEADER))
        conn = _Connection(ws, revision, request.transport)
        # Queue changes while we build the snapshot. Only the hello can go
        # out before the sender starts.
        self._opening.add(conn)
        sender: asyncio.Task[None] | None = None
        try:
            if secret != self._secret or not await self._greet(conn):
                # A new secret came after the check above, or the client left.
                return ws
            self._opening.remove(conn)
            sender = conn.sender = asyncio.create_task(self._sender(conn))
            self._count += 1
            conn.opened = self._count
            self._connections.add(conn)
            if len(self._connections) == 1 and self.radio_sink is not None:
                self.radio_sink.link_state(True)
            _LOG.info("the integration link connected from %s", client_of(request))
            self.last_reported_changed()
            async for msg in ws:
                if conn.closed:
                    break
                if msg.type == WSMsgType.TEXT:
                    await self._dispatch(conn, msg.data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._retire(conn)
            for task in list(conn.tasks):
                task.cancel()
            conn.close()
            with contextlib.suppress(asyncio.CancelledError):
                if sender is not None:
                    await sender
            await ws.close()
            _LOG.info("the integration link disconnected")
        return ws

    async def _greet(self, conn: _Connection) -> bool:
        """Send the hello. False when the connection is over: a new secret takes it
        out of ``_opening``."""
        hello = _encode(await self._hello(conn.revision))
        if conn not in self._opening:
            return False
        try:
            await conn.ws.send_str(hello)
        except ConnectionError:
            return False
        return conn in self._opening

    @staticmethod
    async def _sender(conn: _Connection) -> None:
        while (message := await conn.queue.get()) is not None:
            try:
                await conn.ws.send_str(_encode(message))
            except ConnectionError, RuntimeError:
                break
        await conn.ws.close()

    # ----------------------------------------------------------- commands

    async def _dispatch(self, conn: _Connection, text: str) -> None:
        try:
            if len(text) > 64 * 1024:
                msg = await asyncio.to_thread(json.loads, text)
            else:
                msg = json.loads(text)
        except ValueError, RecursionError:
            conn.send(error_response(None, INVALID_MESSAGE, "the message is not JSON"))
            return
        if conn.closed:
            # A new secret came while the thread read the message.
            return
        if isinstance(msg, dict) and msg.get("type") == CONFIG_FILES_STATE:
            allowed, boot = msg.get("allowed"), msg.get("boot")
            conn.files_allowed = allowed if isinstance(allowed, bool) else None
            conn.files_boot = boot if isinstance(boot, str) else None
            return
        if isinstance(msg, dict) and msg.get("type") in _ANSWERS:
            ident = msg.get("id")
            if msg["type"] == LAST_REPORTED_RESULT and not _whole(conn, msg):
                return
            answer = conn.fired.get(ident) if isinstance(ident, str) else None
            if answer is not None and not answer.done():
                answer.set_result(msg)
            return
        msg_id = msg.get("id") if isinstance(msg, dict) else None
        if not isinstance(msg, dict) or not isinstance(msg_id, int):
            conn.send(
                error_response(None, INVALID_MESSAGE, "a command needs an integer id")
            )
            return
        task = asyncio.create_task(self._command(conn, msg_id, msg))
        conn.tasks.add(task)
        task.add_done_callback(conn.tasks.discard)

    async def _command(
        self, conn: _Connection, msg_id: int, msg: dict[str, Any]
    ) -> None:
        kind = msg.get("type")
        try:
            if kind == "invoke":
                data = await self._invoke(msg)
            elif kind == "cancel":
                data = await self._cancel(msg)
            elif kind == "set_enabled":
                data = await self._set_enabled(msg)
            elif kind == "input":
                data = await self._input(msg)
            elif kind == OUTPUT_IMAGE:
                data = await self._output_image(msg)
            elif kind == RADIO_RECORDS:
                data = self._radio_records(msg)
            elif kind == "ping":
                data = {}
            else:
                data = _unknown(kind)
        except LinkError as err:
            conn.send(error_response(msg_id, err.code, err.message))
            return
        except Exception as err:
            _LOG.exception("link command %s failed", kind)
            conn.send(error_response(msg_id, "internal_error", repr(err)))
            return
        conn.send(response(msg_id, data))

    def _radio_records(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Take the records of the radio tap (revision 18, TASK-254.1)."""
        try:
            batch = parse_batch(msg)
        except ValueError as err:
            raise LinkError(INVALID_MESSAGE, str(err)) from err
        sink = self.radio_sink
        if sink is not None:
            sink.add(batch)
        if not self._radio_seen:
            self._radio_seen = True
            _LOG.info(
                "the radio tap sends records: %d in the first message",
                len(batch.records),
            )
        return {}

    def radio_stats(self) -> dict[str, Any]:
        """The radio tap settings and counts, for the diagnostics."""
        sink = self.radio_sink
        return {
            "settings": radio_state(self._radio),
            "counts": None if sink is None else sink.stats(),
        }

    def set_radio(self, config: RadioConfig) -> None:
        """Change the radio tap settings and send them to the integration."""
        self._radio = config
        self._broadcast({"type": RADIO, RADIO: radio_state(config)})

    async def _invoke(self, msg: dict[str, Any]) -> dict[str, Any]:
        command = await asyncio.to_thread(parse_invoke, msg)
        request = command.request
        # The router can publish a refusal before submit returns.
        invocation_id = uuid.uuid4().hex
        if command.wait:
            self._waiting.add(invocation_id)
        try:
            try:
                handle = await self._router.submit(
                    request, invocation_id=invocation_id, waits=command.wait
                )
            except RouterNotRunningError as err:
                raise LinkError(NOT_RUNNING, str(err)) from err
            if not command.wait:
                if handle.done():
                    return (await handle.result()).to_data()
                return {"invocation_id": handle.invocation_id, "status": "queued"}
            result = await asyncio.wait_for(handle.result(), command.timeout)
        except TimeoutError:
            on_timeout = command.on_timeout or await self._default_on_timeout(
                request.agent_id
            )
            if on_timeout == "cancel":
                self._suppressed.add(invocation_id)
                await self._router.cancel(invocation_id)
                msg_text = (
                    f"the invocation did not finish in {command.timeout:g} s;"
                    " the app cancelled it"
                )
                raise LinkError(TIMEOUT, msg_text) from None
            await self._router.detach(invocation_id)
            return {
                "invocation_id": invocation_id,
                "status": "running",
                "timed_out": True,
            }
        finally:
            self._waiting.discard(invocation_id)
        return result.to_data()

    async def _input(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Give the change of a managed input to the agent (TASK-271). An
        integration can still hold an entity of an input that is gone."""
        command = parse_input(msg)
        if await self._agents().get(command.agent_id) is None:
            raise LinkError("agent_not_found", "no agent has this ID")
        if self._inputs is None:
            raise LinkError("unknown_input", "the agent has no inputs")
        try:
            return await self._inputs.change(
                command.agent_id,
                command.key,
                command.value,
                user_id=command.user_id,
                user_name=command.user_name,
                context_id=command.context_id,
                unit=command.unit,
            )
        except StoreError as err:
            raise LinkError(err.code, err.message) from err
        except RouterNotRunningError as err:
            raise LinkError(NOT_RUNNING, str(err)) from err

    async def _output_image(self, msg: dict[str, Any]) -> dict[str, Any]:
        """The bytes of the newest image of an image output (TASK-272)."""
        names = ("agent_id", "key", "sha256")
        agent_id, key, sha256 = (msg.get(n) for n in names)
        if not (
            isinstance(agent_id, str)
            and isinstance(key, str)
            and isinstance(sha256, str)
        ):
            raise LinkError(INVALID_MESSAGE, f"output_image needs {', '.join(names)}")
        found = None
        if self._outputs is not None:
            try:
                found = await self._outputs.image(agent_id, key, sha256)
            except StoreError as err:
                raise LinkError(err.code, err.message) from err
        if found is None:
            raise LinkError(NOT_FOUND, "the output has no image with this sha256")
        kind, data = found
        text = await asyncio.to_thread(lambda: base64.b64encode(data).decode())
        return {"sha256": sha256, "content_type": kind, "data": text}

    async def send_event(
        self,
        agent_id: str,
        event: dict[str, Any],
        prepare: Callable[[], Awaitable[None]],
    ) -> None:
        """Fire an event of an event output in HA (TASK-272). Raise ``StoreError``
        when HA did not take it.

        First goes a new snapshot of the agent on the same connection, so that HA
        knows the entity. ``prepare`` runs before it, and only when a connected
        integration can take the event. The app sends the event one time: an answer
        that does not come is ``delivery_unknown``, because HA can have the event."""
        able = [c for c in self._open() if c.revision >= KINDS_REVISION]
        if not able:
            why = "is too old for events" if self._open() else "is not connected"
            msg = f"the hagent integration in HA {why}: the event did not fire"
            raise StoreError("ha_unavailable", msg)
        conn = max(able, key=lambda c: c.opened)
        agent = await self._agents().get(agent_id)
        if agent is None:
            raise StoreError("agent_not_found", "the agent is gone")
        if conn.closed:
            msg = "the link to HA closed: the event did not fire"
            raise StoreError("ha_unavailable", msg)
        await prepare()
        ident = new_context_id()
        async with self._sending:
            snapshot = await self._snapshot(agent, {})
            if snapshot.get(OUTPUTS_WITHHELD) or conn not in self._open():
                msg = "HA does not get the outputs now: the event did not fire"
                raise StoreError("ha_unavailable", msg)
            answer = conn.fired[ident] = asyncio.get_running_loop().create_future()
            conn.send({"type": "agent", "agent": snapshot})
            conn.send(
                {"type": OUTPUT_EVENT, "agent_id": agent_id, "id": ident, **event}
            )
        try:
            # ``wait`` does not mix the end of the connection, which cancels the
            # answer, with a cancel of this task.
            await asyncio.wait({answer}, timeout=self.event_seconds)
            if not answer.done() or answer.cancelled():
                msg = (
                    "HA gave no answer: the event can have fired or not. Do not "
                    "send it again when a second event does harm"
                )
                raise StoreError("delivery_unknown", msg)
        finally:
            del conn.fired[ident]
        error = event_error(answer.result())
        if error is not None:
            raise StoreError(*error)

    # ------------------------------------------------- the config files of HA

    def _files_conn(self) -> _Connection | None:
        """The newest connection that knows the config files (TASK-300)."""
        able = [c for c in self._open() if c.revision >= FILES_REVISION]
        return max(able, key=lambda c: c.opened, default=None)

    def files_state(self) -> LinkState:
        """What the app knows of the config files of HA (``FilesLink``)."""
        conn = self._files_conn()
        if conn is None:
            return LinkState(connected=bool(self._open()))
        return LinkState(True, True, conn.files_allowed, conn.files_boot)

    async def ask_files(
        self,
        op: str,
        fields: Mapping[str, Any],
        timeout: float,  # noqa: ASYNC109 - the deadline of the answer
    ) -> dict[str, Any]:
        """Send one question about the config files, and return the data of the
        answer (``FilesLink``). Raise ``FileError``. The app sends a question one
        time. A ``write`` with no answer is ``unsure``."""
        problem, conn = self.files_state().problem, self._files_conn()
        if problem is not None and (op != "status" or conn is None):
            raise problem
        assert conn is not None  # noqa: S101 - else there is a problem
        ident = new_context_id()
        answer = conn.fired[ident] = asyncio.get_running_loop().create_future()
        try:
            conn.send({"type": CONFIG_FILES, "id": ident, "op": op, **fields})
            # As in ``send_event``: the end of the connection cancels the answer.
            await asyncio.wait({answer}, timeout=timeout)
            if not answer.done() or answer.cancelled():
                msg = "the hagent integration in Home Assistant gave no answer"
                raise FileError("unavailable", msg, unsure=op == "write")
        finally:
            del conn.fired[ident]
        found = answer.result()
        data, error = found.get("data"), found.get("error")
        if found.get("ok") is True and isinstance(data, dict):
            return data
        code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        raise FileError(
            code if isinstance(code, str) and code in CODES else "failed",
            message[:20_000]
            if isinstance(message, str)
            else "the hagent integration in Home Assistant sent a wrong answer",
        )

    # -------------------------------------------- the true last_reported (TASK-303)

    def _reported_conn(self) -> _Connection | None:
        """The newest connection that can give the true times."""
        able = [c for c in self._open() if c.revision >= LAST_REPORTED_REVISION]
        return max(able, key=lambda c: c.opened, default=None)

    def _reported_state(self) -> str:
        """Which ``last_reported`` the agents get, for the UI: ``on`` is the true
        one. Each other value says why it is not."""
        if not self.true_last_reported():
            return "off"
        if self._ctx is not None and not self._ctx.states.refresh_seconds:
            return "refresh_off"
        if self._reported_conn() is not None:
            return "on"
        return "old_integration" if self._open() else "no_link"

    def last_reported_changed(self) -> None:
        """The setting or the link is new: ask for the true times now."""
        if self._ctx is not None and self.true_last_reported():
            self._ctx.states.refresh_soon()

    async def _ask_reported(self, since: float | None) -> ReportedTimes | None:
        """The true times of the entities that reported since ``since``
        (``StateCache.reported_source``). ``None`` with the setting off, and with no
        integration that can answer."""
        conn = self._reported_conn()
        if conn is None or not self.true_last_reported():
            return None
        ident = new_context_id()
        answer = conn.fired[ident] = asyncio.get_running_loop().create_future()
        rows = conn.reported[ident] = []
        try:
            conn.send({"type": LAST_REPORTED, "id": ident, "since": since})
            # As in ``send_event``: the end of the connection cancels the answer.
            await asyncio.wait({answer}, timeout=LAST_REPORTED_SECONDS)
        finally:
            del conn.fired[ident], conn.reported[ident]
        if answer.cancelled():
            return None
        if not answer.done():
            msg = "the hagent integration in Home Assistant gave no answer"
            raise TimeoutError(msg)
        started = answer.result().get("started")
        if isinstance(started, bool) or not isinstance(started, int | float):
            msg = "the hagent integration in Home Assistant sent a wrong answer"
            raise ValueError(msg)  # noqa: TRY004 - bad data, not a bad call
        return ReportedTimes(started, rows)

    async def _default_on_timeout(self, agent_id: str) -> str:
        """``cancel`` for agents with control entities (the old outputs,
        TASK-248.1), ``continue`` for others (9.2)."""
        agent = await self._agents().get(agent_id)
        if agent is not None and agent.definition.tools.ha.control.entities:
            return "cancel"
        return "continue"

    async def _cancel(self, msg: dict[str, Any]) -> dict[str, Any]:
        invocation_id = msg.get("invocation_id")
        if not isinstance(invocation_id, str):
            raise LinkError(INVALID_MESSAGE, "'invocation_id' must be a text")
        if not await self._router.cancel(invocation_id):
            raise LinkError(NOT_FOUND, "no queued or running invocation has this ID")
        return {}

    async def _set_enabled(self, msg: dict[str, Any]) -> dict[str, Any]:
        agent_id = msg.get("agent_id")
        enabled = msg.get("enabled")
        if not isinstance(agent_id, str) or not isinstance(enabled, bool):
            raise LinkError(INVALID_MESSAGE, "set_enabled needs agent_id and enabled")
        if self._service is None:
            raise LinkError(NOT_RUNNING, "the link is not running")
        try:
            agent = await self._service.set_enabled(agent_id, enabled)
        except AgentNotFoundError as err:
            raise LinkError("agent_not_found", err.message) from err
        return {"enabled": agent.enabled}

    # ------------------------------------------------------------ snapshots

    def _agents(self) -> AgentReader:
        if self._reader is None:
            raise LinkError(NOT_RUNNING, "the link is not running")
        return self._reader

    async def _hello(self, revision: int = PROTOCOL_REVISION) -> dict[str, Any]:
        assert self._ctx is not None  # noqa: S101 - checked by the caller
        own: dict[str, str | None] = {}
        agents = [
            await self._snapshot(agent, own)
            for agent in await self._agents().list_agents()
        ]
        hello = {
            "type": "hello",
            "protocol": PROTOCOL_VERSION,
            "revision": PROTOCOL_REVISION,
            "installation_id": self._ctx.installation_id,
            "agents": agents,
        }
        # The app has no approvals (TASK-159). An empty list clears the
        # delivery repair issue of an integration of revision 7 or later
        # (TASK-138).
        hello[APPROVAL_DELIVERY] = []
        # TASK-186: the credit balance. A low balance raises one repair
        # issue in an integration of revision 12 or later.
        hello[CREDIT] = self._credit_state()
        hello[SPEND] = self._spend_state()
        # TASK-219: the database size. A large database raises one repair
        # issue in an integration of revision 13 or later.
        hello[DATABASE] = self._database_state()
        # TASK-254.1: the radio tap settings. An integration of revision 18
        # or later starts the tap when ``enabled`` is true.
        hello[RADIO] = radio_state(self._radio)
        # TASK-208.6: the spent budgets of the harnesses. Each raises
        # one repair issue in an integration of
        # revision 14 or later.
        installation = await self._installation_budgets()
        if installation is not None:
            hello[INSTALLATION_BUDGETS] = installation
            self._installation_sent = installation
        else:
            # The integration has no list from this connection (review S2):
            # the next good read sends the list, also an unchanged one.
            self._installation_sent = None
            if self.installation_budgets is not None:
                self._check_installation_soon()
        hello = for_revision(hello, revision)
        for agent_id, size in _fit_hello(hello):
            self._note_withheld(agent_id, withheld=True, size=size)
        for agent_id, value in own.items():
            # This connection and an older one can have different values: the next
            # snapshot goes to both.
            if self._own_sent.setdefault(agent_id, value) != value:
                self._mark(agent_id)
        return hello

    def _note_withheld(self, agent_id: str, *, withheld: bool, size: int = 0) -> None:
        """Log a change of the withheld state of the outputs of an agent."""
        if withheld and agent_id not in self._withheld:
            self._withheld.add(agent_id)
            _LOG.error(
                "the link leaves out the managed outputs of agent %s (%d bytes; "
                "the bounds are %d for the outputs and %d for the hello); HA "
                "shows them as unavailable; delete outputs or shorten their "
                "options",
                agent_id,
                size,
                MAX_OUTPUTS_BYTES,
                MAX_MESSAGE_BYTES,
            )
        elif not withheld and agent_id in self._withheld:
            self._withheld.discard(agent_id)
            _LOG.info("the link sends the managed outputs of agent %s again", agent_id)

    async def _link_outputs(
        self, agent: Agent
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
        """The outputs and the devices (TASK-137) of the snapshot. ``None``
        leaves both fields out, so the integration keeps the output entities
        and the devices (review M1)."""
        if self._outputs is None:
            return None
        try:
            outputs = await self._outputs.link_outputs(agent.id)
            devices = await self._outputs.link_devices(agent.id)
        except Exception:
            _LOG.warning("no output data for agent %s", agent.id, exc_info=True)
            return None
        return outputs, devices

    async def _link_inputs(self, agent: Agent) -> list[dict[str, Any]] | None:
        """The managed inputs of the snapshot. ``None`` leaves the field out,
        so the integration keeps the input entities."""
        if self._inputs is None:
            return []
        try:
            return await self._inputs.link_inputs(agent.id)
        except Exception:
            _LOG.warning("no input data for agent %s", agent.id, exc_info=True)
            return None

    async def _snapshot(
        self, agent: Agent, owned: dict[str, str | None] | None = None
    ) -> dict[str, Any]:
        """The snapshot. ``owned`` gets the harness status that it has."""
        running = self._router.running_count(agent.id)
        last = self._last.get(agent.id)
        if last is None:
            last = await self._load_last(agent.id)
            if last is not None:
                self._last[agent.id] = last
        cost: Decimal | None = None
        remaining: Decimal | None = None
        day_start: datetime | None = None
        if self._cost is not None:
            try:
                cost, remaining, day_start = await self._cost(agent.id)
            except Exception:
                _LOG.debug("no cost data for agent %s", agent.id, exc_info=True)
        budgets = await self._budgets_of(agent)
        own = await self._own_status(agent)
        (owned if owned is not None else {})[agent.id] = own
        if not agent.enabled:
            status = STATUS_OFF
        elif own is not None and own in _NOT_RUNNING:
            status = own
        elif own is not None:
            # An inbox item can run after its invocation ended, and the spent
            # budget explains why nothing goes on.
            spent = budgets or (remaining is not None and remaining <= 0)
            status = STATUS_BUDGET if spent else own
        elif running:
            status = STATUS_RUNNING
        elif budgets or (remaining is not None and remaining <= 0):
            status = STATUS_BUDGET
        elif last is not None and last.get("status") == "error":
            status = STATUS_ERROR
        else:
            status = STATUS_IDLE
        found = await self._link_outputs(agent)
        outputs, devices = (None, None) if found is None else found
        durations = await self._durations_of(agent)
        snapshot = agent_snapshot(
            agent,
            status=status,
            running=running,
            cost_today_usd=None if cost is None else float(cost),
            cost_day_start=day_start,
            last_result=last,
            outputs=outputs,
            inputs=await self._link_inputs(agent),
            budgets=budgets,
            devices=devices,
            durations=durations,
            pins=await self._pins_of(agent),
        )
        if outputs is not None:
            self._fit_outputs(snapshot, outputs)
        return snapshot

    async def _own_status(self, agent: Agent) -> str | None:
        """The status that the harness of the agent gives (TASK-210.9)."""
        if self.status is None or not agent.enabled:
            return None
        try:
            return await self.status(agent)
        except Exception:
            _LOG.warning("no status for agent %s", agent.id, exc_info=True)
            return None

    async def _durations_of(self, agent: Agent) -> dict[str, dict[str, Any] | None]:
        """The run durations of the snapshot (revision 10, TASK-153). A
        field that the app cannot read stays out of the snapshot.

        The app reads the durations at most once in each
        ``agent_update_seconds``. Inside the interval, the snapshot uses
        the duration cache."""
        assert self._ctx is not None  # noqa: S101 - set before connections
        now = asyncio.get_running_loop().time()
        cached = self._durations.get(agent.id)
        if cached is not None and now - cached[0] < self._config.agent_update_seconds:
            return dict(cached[1])
        readers: list[tuple[str, Callable[[sqlite3.Connection], Any]]] = [
            (
                LAST_INVOCATION,
                partial(duration_rows.last_invocation, agent_id=agent.id),
            )
        ]
        found: dict[str, dict[str, Any] | None] = {}
        for key, reader in readers:
            try:
                found[key] = await self._ctx.db.run(reader)
            except Exception:
                _LOG.warning("no %s for agent %s", key, agent.id, exc_info=True)
        if len(found) == len(readers):
            # A failed read is not cached: the next snapshot tries again.
            self._durations[agent.id] = (now, dict(found))
        return found

    async def _pins_of(self, agent: Agent) -> dict[str, Any] | None:
        """The open pins of the agent (revision 11, TASK-158), or
        ``None``: the field then stays out of the snapshot."""
        if self.pins is None or not has(agent.definition, Feature.PINS):
            return None
        try:
            return await self.pins(agent.id)
        except Exception:
            _LOG.warning("no pin data for agent %s", agent.id, exc_info=True)
            return None

    async def _budgets_of(self, agent: Agent) -> list[dict[str, Any]] | None:
        """The spent budgets of the snapshot (TASK-131). ``None`` leaves the
        field out, so that a read failure clears no repair issue."""
        if self._budgets is None:
            return None
        try:
            return await self._budgets(agent.id)
        except Exception:
            _LOG.warning("no budget data for agent %s", agent.id, exc_info=True)
            return None

    async def _installation_budgets(self) -> list[dict[str, Any]] | None:
        """The spent budgets of the harnesses (TASK-208.6). ``None``
        when the app cannot read them."""
        if self.installation_budgets is None:
            return None
        try:
            return await self.installation_budgets()
        except Exception:
            _LOG.warning("no installation budget data", exc_info=True)
            return None

    def _check_installation_soon(self) -> None:
        """Let the refresher check the installation budgets."""
        self._installation_due = True
        self._wake.set()

    async def _check_installation(self) -> None:
        """Send the installation budgets when they changed since the last
        send (TASK-208.6)."""
        self._installation_due = False
        if not self._connections and not self._opening:
            return
        found = await self._installation_budgets()
        if found is None or found == self._installation_sent:
            return
        self._installation_sent = found
        self._broadcast({"type": INSTALLATION_BUDGETS, INSTALLATION_BUDGETS: found})

    def _fit_outputs(
        self, snapshot: dict[str, Any], outputs: list[dict[str, Any]]
    ) -> None:
        """Leave out ``outputs`` above MAX_OUTPUTS_BYTES (review R2).

        Only the outputs list can be large, so only it is measured (review
        R6). A large last result does not hide the outputs.
        """
        size = len(_encode_value(outputs).encode())
        withheld = size > MAX_OUTPUTS_BYTES
        if withheld:
            # The devices go with the outputs: the integration keeps both.
            del snapshot["outputs"]
            snapshot.pop("devices", None)
            snapshot[OUTPUTS_WITHHELD] = True
        self._note_withheld(str(snapshot["id"]), withheld=withheld, size=size)

    async def _load_last(self, agent_id: str) -> dict[str, Any] | None:
        assert self._ctx is not None  # noqa: S101 - set before connections
        row = await self._ctx.db.run(lambda c: _last_row(c, agent_id))
        if row is None:
            return None
        (inv_id, status, path, result, code, error, finished) = row
        value = None if result is None else json.loads(result)
        return last_result_data(
            InvocationResult(
                inv_id,
                agent_id,
                status,
                path=path,
                result=value,
                error_code=code,
                error=error,
            ),
            finished,
        )

    # --------------------------------------------------------------- events

    def _credit_state(self) -> dict[str, Any]:
        status = None
        if self.credit is not None:
            try:
                status = self.credit()
            except Exception:
                _LOG.exception("cannot read the credit balance")
        return credit_state(status)

    def _spend_state(self) -> dict[str, Any]:
        status = None
        if self.spend is not None:
            try:
                status = self.spend()
            except Exception:
                _LOG.exception("cannot read the provider spend")
        return spend_state(status)

    def spend_changed(self) -> None:
        """Send the spend comparison: its state changed (TASK-293.12)."""
        self._broadcast({"type": SPEND, SPEND: self._spend_state()})

    def _database_state(self) -> dict[str, Any]:
        if self.database is not None:
            try:
                return self.database()
            except Exception:
                _LOG.exception("cannot read the database size")
        return {"large": None, "used_mb": None, "file_mb": None, "threshold_mb": None}

    def database_changed(self) -> None:
        """Send the database size: its large state changed (TASK-219)."""
        self._broadcast({"type": DATABASE, DATABASE: self._database_state()})

    def credit_changed(self) -> None:
        """Send the credit balance: its low state changed (TASK-186)."""
        self._broadcast({"type": CREDIT, CREDIT: self._credit_state()})

    def _broadcast(
        self, message: dict[str, Any], recipients: set[_Connection] | None = None
    ) -> None:
        active = self._connections | self._opening
        if recipients is not None:
            active.intersection_update(recipients)
        for conn in active:
            conn.send(for_revision(message, conn.revision))

    def _mark(self, agent_id: str) -> None:
        """Send the snapshot of the agent at once."""
        self._dirty.add(agent_id)
        self._wake.set()

    def _mark_run(self, agent_id: str) -> None:
        """A run mark (TASK-153): send the snapshot at once. If the
        duration cache is fresh, the snapshot uses it, so one deferred mark
        at the end of the interval sends the fresh durations."""
        self._mark(agent_id)
        if agent_id in self._deferred:
            return
        cached = self._durations.get(agent_id)
        if cached is None:
            return
        loop = asyncio.get_running_loop()
        due = cached[0] + self._config.agent_update_seconds
        if loop.time() < due:
            self._deferred[agent_id] = loop.call_at(due, self._deferred_mark, agent_id)

    def _deferred_mark(self, agent_id: str) -> None:
        self._deferred.pop(agent_id, None)
        self._mark(agent_id)

    def _on_change(self, event: ChangeEvent) -> None:
        # ``outputs`` (task-64): a managed output of the agent changed.
        # ``inputs`` (TASK-271): a managed input of the agent changed.
        # ``pins`` (TASK-158): a pin of an agent opened or closed.
        if event.topic in {
            "agents",
            "outputs",
            "inputs",
            "pins",
        }:
            if event.topic == "agents":
                # The next snapshot reads the durations again.
                self._durations.pop(event.id, None)
            self._mark(event.id)
        elif event.topic == "machine_chat":
            # TASK-210.9: the state, the inbox or the chat of a machine agent
            # changed. Each draft and each trace gives an event.
            self._check.add(event.id)
            self._wake.set()
        elif event.topic == "settings":
            # A new installation or default agent budget (TASK-131) can
            # free or spend a budget of each agent.
            self._spawn_refresh_all()
            self._check_installation_soon()

    def _on_activity(self, agent_id: str, _running: int) -> None:
        self._mark_run(agent_id)

    def _on_result(self, result: InvocationResult) -> None:
        if result.coalesced_into is not None:
            # The integration gets one result for a merge: the one of the head.
            self._suppressed.discard(result.invocation_id)
            return
        if result.dry_run or result.source in REMOVED_SOURCES:
            return
        finished = datetime.now(UTC).isoformat()
        self._last[result.agent_id] = last_result_data(result, finished)
        delivered = result.invocation_id in self._waiting
        if result.invocation_id in self._suppressed:
            self._suppressed.discard(result.invocation_id)
            delivered = True
        data = result.to_data()
        data["agent_id"] = result.agent_id
        self._broadcast({"type": "result", "delivered": delivered, "result": data})
        self._mark_run(result.agent_id)
        # The calls of the run can spend the budget of its harness.
        self._check_installation_soon()

    async def _refresher(self) -> None:
        """Send the snapshot of each changed agent."""
        while True:
            await self._wake.wait()
            self._wake.clear()
            # A connection that opens later gets a fresher hello. Never
            # follow it with a snapshot that was already in progress.
            recipients = self._connections | self._opening
            ids, self._dirty = self._dirty, set()
            checks, self._check = self._check - ids, set()
            for agent_id in [*ids, *await self._own_changed(checks)]:
                try:
                    agent = await self._agents().get(agent_id)
                    if agent is None:
                        self._last.pop(agent_id, None)
                        self._durations.pop(agent_id, None)
                        self._own_sent.pop(agent_id, None)
                        handle = self._deferred.pop(agent_id, None)
                        if handle is not None:
                            handle.cancel()
                        self._withheld.discard(agent_id)
                        self._broadcast(
                            {"type": "agent_removed", "agent_id": agent_id}, recipients
                        )
                    else:
                        own: dict[str, str | None] = {}
                        async with self._sending:
                            snapshot = await self._snapshot(agent, own)
                            # A connection can get the earlier status in its
                            # hello during this pass. Send a fresh snapshot.
                            if self._connections - recipients and any(
                                self._own_sent.get(key) != value
                                for key, value in own.items()
                            ):
                                self._mark(agent_id)
                            self._own_sent.update(own)
                            self._broadcast(
                                {"type": "agent", "agent": snapshot}, recipients
                            )
                except Exception:
                    _LOG.exception("could not send the snapshot of %s", agent_id)
            if self._installation_due:
                try:
                    await self._check_installation()
                except Exception:
                    _LOG.exception("could not send the installation budgets")

    async def _own_changed(self, agent_ids: set[str]) -> list[str]:
        """The agents whose harness status is not the one that the link sent
        last."""
        changed = []
        for agent_id in agent_ids:
            try:
                agent = await self._agents().get(agent_id)
                if agent is None:
                    continue
                own = await self._own_status(agent)
            except Exception:
                _LOG.exception("could not read the status of %s", agent_id)
                continue
            if agent_id not in self._own_sent or self._own_sent[agent_id] != own:
                changed.append(agent_id)
        return changed

    def _spawn_refresh_all(self) -> None:
        if not self._connections and not self._opening:
            return
        task = asyncio.ensure_future(self._mark_all())
        self._refreshes.add(task)
        task.add_done_callback(self._refreshes.discard)

    async def _mark_all(self) -> None:
        with contextlib.suppress(Exception):
            for agent in await self._agents().list_agents():
                self._mark(agent.id)

    async def _ticker(self) -> None:
        """Refresh every agent at an interval: cost today and budget state."""
        while True:
            await asyncio.sleep(self._config.refresh_seconds)
            if not self._connections:
                continue
            await self._mark_all()
            # The calls of no agent send no event: the tick finds their
            # spent budget.
            self._check_installation_soon()

    def _host(self) -> str:
        return self._config.host or socket.gethostname()


def _whole(conn: _Connection, msg: dict[str, Any]) -> bool:
    """Keep the rows of one part of a ``last_reported`` answer. True for the last
    part."""
    ident, rows = msg.get("id"), msg.get("rows")
    kept = conn.reported.get(ident) if isinstance(ident, str) else None
    if kept is not None and isinstance(rows, list):
        kept.extend(rows)
    return msg.get("done") is True


def _encode_value(value: Any) -> str:
    """The JSON text of a link message or a part of one."""
    return json.dumps(value, ensure_ascii=False, default=str)


def _encode(message: dict[str, Any]) -> str:
    """The JSON text of a link message."""
    return _encode_value(message)


def _size(message: dict[str, Any]) -> int:
    """The UTF-8 size of a link message in bytes."""
    return len(_encode(message).encode())


def _fit_hello(hello: dict[str, Any]) -> list[tuple[str, int]]:
    """Leave out ``outputs`` of the largest agents until the hello fits.

    The peer refuses a frame larger than MAX_MESSAGE_BYTES and closes the
    link. It then connects again and gets the same hello. So the app never
    sends such a frame (review M2). Each agent is encoded once to measure
    it (review R6). Return the ID and the snapshot size of each agent that
    lost its outputs.
    """
    agents: list[dict[str, Any]] = hello["agents"]
    sizes = [_size(a) for a in agents]
    # The JSON text of the list adds ", " between two agents.
    total = _size({**hello, "agents": []}) + sum(sizes) + 2 * max(len(agents) - 1, 0)
    withheld: list[tuple[str, int]] = []
    order = sorted(
        ((sizes[i], i) for i, a in enumerate(agents) if "outputs" in a),
        reverse=True,
    )
    for size, index in order:
        if total <= MAX_MESSAGE_BYTES:
            break
        agent = agents[index]
        del agent["outputs"]
        agent.pop("devices", None)
        agent[OUTPUTS_WITHHELD] = True
        withheld.append((str(agent["id"]), size))
        total -= size - _size(agent)
    # The managed inputs (TASK-271) have the same bound as the outputs. A
    # snapshot without ``inputs`` keeps the input entities of the agent.
    for _size_before, index in sorted(
        ((_size(a), i) for i, a in enumerate(agents) if "inputs" in a), reverse=True
    ):
        if total <= MAX_MESSAGE_BYTES:
            break
        agent = agents[index]
        before = _size(agent)
        del agent["inputs"]
        total -= before - _size(agent)
    return withheld


def _last_row(conn: sqlite3.Connection, agent_id: str) -> tuple[Any, ...] | None:
    row = conn.execute(
        f"SELECT id, status, {path_sql()}, result, error_code, error, finished_at"  # noqa: S608 - fixed clause
        " FROM invocations WHERE agent_id = ? AND dry_run = 0"
        " AND finished_at IS NOT NULL AND status != 'coalesced'"
        # The turn rows of the removed code harness (``harness/turns.py``) are
        # not results of an invocation.
        " AND source NOT LIKE ? ORDER BY finished_at DESC LIMIT 1",
        (agent_id, TURN_SOURCE_LIKE),
    ).fetchone()
    return None if row is None else tuple(row)


def _unknown(kind: Any) -> dict[str, Any]:
    raise LinkError(UNKNOWN_COMMAND, f"unknown command {kind!r}")
