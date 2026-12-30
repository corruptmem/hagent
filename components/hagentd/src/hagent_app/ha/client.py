"""A WebSocket client for the HA WebSocket API.

The client connects to HA Core at ``HAGENT_HA_URL``. It authenticates with
the long-lived access token in ``HAGENT_HA_TOKEN``.

The client runs a background task that keeps the connection open:

- When the connection closes, the client fails every pending command with
  ``HAConnectionError``, so that no caller waits forever.
- It reconnects with exponential backoff, capped at ``backoff_max`` seconds.
- After each connect, it subscribes again to every registered subscription.
  Then it calls the connect listeners. The state cache uses a connect
  listener to load all states again.
- When HA refuses a subscription after a connect, the client drops only that
  one and tells its owner (``on_refused``). All agents share the connection,
  so one bad subscription must not close it.

Event handlers are plain functions. The reader task calls them in arrival
order. A handler must be fast and must not block. A handler that needs I/O
must put the event on its own queue or start its own task.

HA sends the ``state_changed`` event of a service call before the call
result (task-2). ``call_service`` returns the result context, so that the
caller can link the events to the call with ``OwnWriteTracker``.

A frame of ``frames.LARGE_FRAME`` characters or more gets a parse in pieces
(``frames.loads``), so that the event loop runs during the parse (TASK-188).
The reader reads no other frame until the parse is complete, so the events
and the results keep their order. The events of a later frame wait for that
time. Each such frame gives one log line with its size and its command type,
so that a slow frame names its source.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from hagent_app import json_text
from hagent_app.ha import frames

_LOG = logging.getLogger(__name__)

type Event = dict[str, Any]
type EventHandler = Callable[[Event], None]
type Listener = Callable[[], Awaitable[None]]
# The owner of a subscription learns that HA refused it after a connect.
type RefusedHandler = Callable[[Subscription, HAError], None]

DEFAULT_TIMEOUT = 30.0
HEARTBEAT = 30.0
# HA Core closes the connection at a message of this size (the default of
# aiohttp). The connection serves all agents.
MAX_MESSAGE_BYTES = 4 * 1024 * 1024


class HAError(Exception):
    """The base class of HA client errors."""


class HAConnectionError(HAError):
    """The client has no connection, or the connection closed."""


class HAAuthError(HAError):
    """HA rejected the access token."""


class HACommandError(HAError):
    """HA returned an error result for a command."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class HATooLargeError(HAError):
    """The command is too large for HA. The client did not send it."""


class HAResultTooLargeError(HATooLargeError):
    """The answer is too large for the app (``ha.paging``). Ask for less."""


@dataclass(slots=True)
class _Pending:
    """A command that waits for its result."""

    future: asyncio.Future[Any]
    # The command type, for the log line of a large frame.
    kind: str
    # The characters of the result frame.
    size: int = field(default=0)


@dataclass(frozen=True, slots=True)
class ServiceResult:
    """The result of a ``call_service`` command.

    ``context`` is the context that HA created for the call. Its ``id`` is in
    every ``state_changed`` event that the call causes. ``response`` is the
    service response, or ``None`` if the caller did not ask for one.
    """

    context: Mapping[str, Any]
    response: Any

    @property
    def context_id(self) -> str | None:
        """The context ID, or ``None`` if HA did not send one."""
        value = self.context.get("id")
        return value if isinstance(value, str) else None


@dataclass(slots=True, eq=False)
class _Feed:
    """One HA subscription shared by all listeners of this event type."""

    event_type: str | None
    listeners: list[Subscription] = field(default_factory=list)
    joining: asyncio.Lock = field(default_factory=asyncio.Lock)
    ha_id: int | None = None


class Subscription:
    """A registered event subscription. It survives reconnects."""

    def __init__(
        self,
        client: HAClient,
        handler: EventHandler,
        event_type: str | None,
        on_refused: RefusedHandler | None = None,
        on_lost: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self.handler = handler
        self.event_type = event_type
        self.on_refused = on_refused
        self.on_lost = on_lost

    @property
    def ha_id(self) -> int | None:
        feed = self._client._subs.get(self.event_type)
        return feed.ha_id if feed and self in feed.listeners else None

    async def unsubscribe(self) -> None:
        """Remove the subscription, also from HA if connected."""
        await self._client.unsubscribe(self)


class HAClient:
    """A reconnecting HA WebSocket client.

    Call ``start`` once. The client then connects in the background. Call
    ``stop`` to close it. ``connected`` is true only after authentication and
    resubscription.
    """

    def __init__(
        self,
        url: str,
        token: str,
        *,
        backoff_initial: float = 1.0,
        backoff_max: float = 30.0,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._url = url
        self._token = token
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._timeout = timeout
        self._session: aiohttp.ClientSession | None = None
        self._task: asyncio.Task[None] | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._next_id = 1
        self._pending: dict[int, _Pending] = {}
        self._subs: dict[str | None, _Feed] = {}
        self._by_ha_id: dict[int, _Feed] = {}
        self._connect_listeners: list[Listener] = []
        self._disconnect_listeners: list[Listener] = []
        self._connected = asyncio.Event()
        self.ha_version: str | None = None
        self.connect_count = 0
        # The number of the link to HA. It changes at the moment when a
        # connection is lost, so what the app got or checked with another
        # number is from before the loss (TASK-277).
        self.link = 0

    @property
    def connected(self) -> bool:
        """True when the client is connected, authenticated and subscribed."""
        return self._connected.is_set()

    async def wait_connected(self) -> None:
        """Wait until the client is connected.

        Wrap the call in ``asyncio.timeout`` to limit the wait.
        """
        await self._connected.wait()

    def add_connect_listener(self, listener: Listener) -> None:
        """Call ``listener`` after each connect, after resubscription."""
        self._connect_listeners.append(listener)

    def add_disconnect_listener(self, listener: Listener) -> None:
        """Call ``listener`` after each disconnect."""
        self._disconnect_listeners.append(listener)

    async def start(self) -> None:
        """Start the background connection task."""
        if self._task is not None:
            return
        self._session = aiohttp.ClientSession()
        self._task = asyncio.create_task(self._run(), name="ha-client")

    async def stop(self) -> None:
        """Close the connection and stop the background task."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._session is not None:
            await self._session.close()
            self._session = None

    # Commands

    async def command(self, message: Mapping[str, Any]) -> Any:
        """Send a command and return the ``result`` field of the reply.

        Raise ``HAConnectionError`` if there is no connection or it closes,
        ``HACommandError`` if HA returns an error, ``HATooLargeError`` for a
        command that HA does not read, and ``TimeoutError`` if no reply
        arrives in time.
        """
        result, _size = await self.command_sized(message)
        return result

    async def command_sized(self, message: Mapping[str, Any]) -> tuple[Any, int]:
        """Like ``command``. Also return the characters of the result frame,
        so that a caller that reads in pages (``ha.paging``) can set the size
        of the next page."""
        ws = self._ws
        if ws is None or ws.closed:
            msg = "not connected to HA"
            raise HAConnectionError(msg)
        msg_id = self._next_id
        # Not ASCII: DEL becomes 6 bytes there, so 4 MiB of an agent stopped the
        # event loop for 60 ms and then passed the limit (TASK-210.35).
        data = json_text.encode(
            json.dumps({**message, "id": msg_id}, ensure_ascii=False)
        )
        if len(data) >= MAX_MESSAGE_BYTES:
            msg = (
                f"the command has {len(data)} bytes for HA;"
                f" HA reads less than {MAX_MESSAGE_BYTES}"
            )
            raise HATooLargeError(msg)
        self._next_id += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        pending = _Pending(future, str(message.get("type")))
        self._pending[msg_id] = pending
        try:
            await ws.send_frame(data, aiohttp.WSMsgType.TEXT)
            async with asyncio.timeout(self._timeout):
                return await future, pending.size
        except (aiohttp.ClientError, ConnectionError) as err:
            msg = f"send failed: {err}"
            raise HAConnectionError(msg) from err
        finally:
            self._pending.pop(msg_id, None)

    async def call_service(
        self,
        domain: str,
        service: str,
        service_data: Mapping[str, Any] | None = None,
        *,
        target: Mapping[str, Any] | None = None,
        return_response: bool = False,
    ) -> ServiceResult:
        """Call an HA service. Return the context and the response.

        This method does no scope check. Agent tools must call HA through
        the tool executor, which checks the scope first.
        """
        message: dict[str, Any] = {
            "type": "call_service",
            "domain": domain,
            "service": service,
        }
        if service_data:
            message["service_data"] = dict(service_data)
        if target:
            message["target"] = dict(target)
        if return_response:
            message["return_response"] = True
        result = await self.command(message) or {}
        return ServiceResult(
            context=result.get("context") or {},
            response=result.get("response"),
        )

    async def get_states(self) -> list[dict[str, Any]]:
        """Return all current entity states."""
        states = await self.command({"type": "get_states"})
        return list(states or [])

    # Subscriptions

    async def subscribe_events(
        self,
        handler: EventHandler,
        event_type: str | None = None,
        *,
        on_refused: RefusedHandler | None = None,
        on_lost: Callable[[], None] | None = None,
    ) -> Subscription:
        """Register an event subscription and return it.

        If the client is connected, it subscribes in HA now. Otherwise it
        subscribes after the next connect. ``event_type=None`` means all
        events. If the connection closes during the subscribe, the client
        subscribes after the next connect, and this method does not raise.

        When this method raises, the client keeps nothing: the caller has no
        object to remove it with.

        HA can refuse the subscription after a later connect. The client then
        drops it and calls ``on_refused(subscription, error)`` before the
        connect listeners. It is a plain function and must be fast, as a
        handler.

        ``on_lost()`` runs at once when the connection is lost: HA sends no
        event of the time until the next connect. The same rules apply.
        """
        sub = Subscription(self, handler, event_type, on_refused, on_lost)
        # Wait only for a first subscribe of this type. A refusal or a
        # cancellation removes the feed, so the next listener must retry.
        while True:
            feed = self._subs.setdefault(event_type, _Feed(event_type))
            async with feed.joining:
                if self._subs.get(event_type) is not feed:
                    continue
                feed.listeners.append(sub)
                if (
                    len(feed.listeners) == 1
                    and self._ws is not None
                    and not self._ws.closed
                ):
                    try:
                        await self._send_subscribe(feed)
                    except HAConnectionError as err:
                        _LOG.info("subscribe deferred to the next connect: %s", err)
                    except BaseException:
                        del self._subs[event_type]
                        raise
                return sub

    async def unsubscribe(self, sub: Subscription) -> None:
        """Only the last listener removes the subscription from HA."""
        feed = self._subs.get(sub.event_type)
        if feed is None or sub not in feed.listeners:
            return
        feed.listeners.remove(sub)
        if feed.listeners:
            return
        del self._subs[sub.event_type]
        ha_id, feed.ha_id = feed.ha_id, None
        if ha_id is None:
            return
        self._by_ha_id.pop(ha_id, None)
        with contextlib.suppress(HAError, TimeoutError):
            await self.command({"type": "unsubscribe_events", "subscription": ha_id})

    async def _send_subscribe(self, sub: _Feed) -> None:
        message: dict[str, Any] = {"type": "subscribe_events"}
        if sub.event_type is not None:
            message["event_type"] = sub.event_type
        # Register the ID before the reply, because HA can send an event
        # before the result of the subscribe command.
        msg_id = self._next_id
        sub.ha_id = msg_id
        self._by_ha_id[msg_id] = sub
        try:
            await self.command(message)
        except BaseException:
            self._by_ha_id.pop(msg_id, None)
            sub.ha_id = None
            raise

    # Connection loop

    async def _run(self) -> None:
        delay = self._backoff_initial
        while True:
            # ``delay`` starts again only after a setup that worked. Else a
            # setup that always fails would connect without a wait.
            try:
                ws = await self._connect()
            except HAAuthError as err:
                _LOG.warning("HA rejected the token: %s", err)
                delay = self._backoff_max
            except (HAError, aiohttp.ClientError, OSError, TimeoutError) as err:
                _LOG.warning("cannot connect to HA: %s", err)
            else:
                if await self._serve(ws):
                    delay = self._backoff_initial
                    continue
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._backoff_max)

    async def _connect(self) -> aiohttp.ClientWebSocketResponse:
        assert self._session is not None  # noqa: S101 - set in start()
        ws = await self._session.ws_connect(
            self._url,
            heartbeat=HEARTBEAT,
            max_msg_size=0,
            # ty: aiohttp builds ClientWSTimeout with attr.ib; ty does not model its __init__.
            timeout=aiohttp.ClientWSTimeout(ws_close=10.0),  # ty: ignore[unknown-argument]
        )
        try:
            async with asyncio.timeout(self._timeout):
                hello = await _receive(ws)
                await ws.send_json({"type": "auth", "access_token": self._token})
                reply = await _receive(ws)
        except BaseException:
            await ws.close()
            raise
        if hello.get("type") != "auth_required" or reply.get("type") != "auth_ok":
            await ws.close()
            if reply.get("type") == "auth_invalid":
                raise HAAuthError(str(reply.get("message", "auth failed")))
            msg = f"unexpected auth messages: {hello.get('type')}, {reply.get('type')}"
            raise HAConnectionError(msg)
        self.ha_version = reply.get("ha_version")
        return ws

    async def _serve(self, ws: aiohttp.ClientWebSocketResponse) -> bool:
        """Use the connection until it closes. Return true when its setup
        worked."""
        count = self.connect_count
        self._ws = ws
        self._next_id = 1
        self._by_ha_id.clear()
        setup = asyncio.create_task(self._on_connect(ws), name="ha-client-setup")
        try:
            await self._read(ws)
        finally:
            # First the parts that do not wait: from here, nothing can use
            # the connection or count it as current.
            self._ws = None
            self._connected.clear()
            self.link += 1
            setup.cancel()
            self._fail_pending()
            for feed in list(self._subs.values()):
                feed.ha_id = None
                for sub in feed.listeners:
                    self._lost(sub)
            self._by_ha_id.clear()
            with contextlib.suppress(asyncio.CancelledError):
                await setup
            if not ws.closed:
                await ws.close()
        _LOG.warning("connection to HA closed")
        await self._notify(self._disconnect_listeners)
        return self.connect_count > count

    async def _on_connect(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            for sub in list(self._subs.values()):
                # A subscribe_events call during setup subscribes on its own.
                if sub.ha_id is not None or self._subs.get(sub.event_type) is not sub:
                    continue
                try:
                    await self._send_subscribe(sub)
                except (HACommandError, HATooLargeError) as err:
                    if self._subs.get(sub.event_type) is sub:
                        del self._subs[sub.event_type]
                        for listener in sub.listeners:
                            self._refused(listener, err)
            self.connect_count += 1
            self._connected.set()
            _LOG.info("connected to HA %s", self.ha_version)
            await self._notify(self._connect_listeners)
        except HAError, TimeoutError:
            _LOG.exception("setup after connect failed; reconnecting")
            await ws.close()

    @staticmethod
    def _refused(sub: Subscription, err: HAError) -> None:
        """Tell one listener that HA refused the subscription."""
        _LOG.warning(
            "HA refused the subscription to %.100r: %.300s", sub.event_type, err
        )
        if sub.on_refused is None:
            return
        try:
            sub.on_refused(sub, err)
        except Exception:
            _LOG.exception("the owner of a refused subscription failed")

    @staticmethod
    def _lost(sub: Subscription) -> None:
        if sub.on_lost is None:
            return
        try:
            sub.on_lost()
        except Exception:
            _LOG.exception("the owner of a subscription failed")

    async def _notify(self, listeners: list[Listener]) -> None:
        for listener in list(listeners):
            try:
                await listener()
            except HAConnectionError as err:
                _LOG.warning("listener lost the connection: %s", err)
            except Exception:
                _LOG.exception("listener failed")

    async def _read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        began = time.monotonic()
        async for frame in ws:
            # A frame that waits comes with no pause. So in a burst of events
            # the event loop would not run until the last one (TASK-188).
            if time.monotonic() - began > frames.PIECE_SECONDS:
                await asyncio.sleep(0)
                began = time.monotonic()
            if frame.type is not aiohttp.WSMsgType.TEXT:
                if frame.type is aiohttp.WSMsgType.ERROR:
                    _LOG.warning("WebSocket error: %s", ws.exception())
                    break
                continue
            text: str = frame.data
            size = len(text)
            try:
                if size < frames.LARGE_FRAME:
                    data = json.loads(text)
                else:
                    data = await self._large(text)
            except json.JSONDecodeError:
                _LOG.warning("HA sent a frame that is not JSON")
                continue
            for message in data if isinstance(data, list) else [data]:
                self._dispatch(message, size)

    async def _large(self, text: str) -> Any:
        """Parse a large frame in pieces and log its size and its source."""
        start = time.monotonic()
        data = None
        try:
            data = await frames.loads(text)
        finally:
            _LOG.log(
                logging.WARNING if len(text) >= frames.WARN_FRAME else logging.INFO,
                "HA sent a large frame: %d characters, %s, parsed in pieces in %.2f s",
                len(text),
                self._source(data),
                time.monotonic() - start,
            )
        return data

    def _source(self, data: Any) -> str:
        """The command type or the event type of a parsed frame."""
        if isinstance(data, list):
            if not data:
                return "an empty list"
            return f"{self._source(data[0])} and {len(data) - 1} more messages"
        if not isinstance(data, dict):
            return "no message"
        msg_id = data.get("id")
        if data.get("type") == "event":
            event = data.get("event")
            kind = event.get("event_type") if isinstance(event, dict) else None
            return f"event {str(kind)[:100]} (id {msg_id})"
        pending = self._pending.get(msg_id) if isinstance(msg_id, int) else None
        kind = pending.kind if pending is not None else "an unknown command"
        return f"result of {kind[:100]} (id {msg_id})"

    def _dispatch(self, message: dict[str, Any], size: int = 0) -> None:
        kind = message.get("type")
        msg_id = message.get("id")
        if kind == "event":
            sub = self._by_ha_id.get(msg_id) if isinstance(msg_id, int) else None
            if sub is None:
                return
            for listener in sub.listeners:
                try:
                    listener.handler(message.get("event", {}))
                except Exception:
                    _LOG.exception("event handler failed")
            return
        if kind != "result" or not isinstance(msg_id, int):
            return
        pending = self._pending.get(msg_id)
        if pending is None or pending.future.done():
            return
        pending.size = size
        if message.get("success"):
            pending.future.set_result(message.get("result"))
        else:
            error = message.get("error") or {}
            pending.future.set_exception(
                HACommandError(
                    str(error.get("code", "unknown")),
                    str(error.get("message", "")),
                )
            )

    def _fail_pending(self) -> None:
        for pending in self._pending.values():
            if not pending.future.done():
                pending.future.set_exception(
                    HAConnectionError("connection to HA closed")
                )
        self._pending.clear()


async def _receive(ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
    """Receive one JSON object during authentication."""
    frame = await ws.receive()
    if frame.type is not aiohttp.WSMsgType.TEXT:
        msg = f"connection closed during authentication ({frame.type.name})"
        raise HAConnectionError(msg)
    try:
        data = json.loads(frame.data)
    except json.JSONDecodeError as err:
        msg = "HA sent a frame that is not JSON"
        raise HAConnectionError(msg) from err
    if not isinstance(data, dict):
        msg = "HA sent an authentication message that is not an object"
        raise HAConnectionError(msg)
    return data
