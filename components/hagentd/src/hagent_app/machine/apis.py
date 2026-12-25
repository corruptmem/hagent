"""Calls to the ``api`` port of a peer (design-machine section 5.15,
TASK-268.4).

The channel serves ``GET /apis`` and ``/apis/<agent>/<port>/<tail>``. The caller
is always the agent of the channel socket. The path names the receiver and the
port, and no body or header can change them. ``<tail>`` is the path on the port.

- **Checks** (``PeerApis.target``), at each call: the caller is on, both peer
  lists permit the link, the receiver is on, the operator did not stop its
  machine, and the port is an ``api`` port with ``peers: true``. Each missing
  link gives the same refusal. So a caller with no link does not learn that an
  agent or a port exists. The checks run again after the read of a body, and each
  ``check_seconds`` while the call is open: a failed check cuts the answer.
- **Path.** The path is clean and below the declared path, as for a webhook.
- **Headers.** The port gets ``Hagent-Sender`` from the app, and no cookie and no
  ``Hagent-*`` header of the caller. ``Authorization`` passes: the caller wrote it
  for this port, and hagent has no credential there. The answer has
  ``Hagent-Peer``, which a refusal of the app never has. ``Location`` passes only
  as a channel path of the same port. Else a client that follows a redirect could
  send its request to another route of its own channel.
- **Limits** stop only a runaway: ``MAX_CALLS`` in ``WINDOW_SECONDS`` for each
  caller and receiver, and ``MAX_OPEN`` open calls for each caller and port. The
  gate is not the gate of the sandbox origin, so the operator can always open the
  port. The open calls also stop a loop of agents that wait for each other.
- **No start.** A call starts no turn and no machine.
- **Record.** ``Traffic`` keeps each call that passed the checks and the limits.
  It never delays or fails the call.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import unquote, urljoin, urlsplit

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import json_response
from hagent_app.machine import bodies, port_proxy
from hagent_app.machine import ports as port_rows
from hagent_app.machine.a2a import CHANNEL_URL, SENDER_HEADER
from hagent_app.machine.hooks import clean_tail, under
from hagent_app.machine.traffic import ApiCall, Tap
from hagent_app.machine.traffic_text import Raw
from hagent_app.peers.rules import list_refusal, sender_refusal

if TYPE_CHECKING:
    from multidict import CIMultiDict

    from hagent_app.agents.models import Agent
    from hagent_app.agents.service import AgentReader
    from hagent_app.machine.traffic import Traffic
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

PREFIX: Final = "/apis"
METHODS: Final = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_BODY: Final = bodies.MAX_COMMAND_BYTES
MAX_CALLS: Final = 600
WINDOW_SECONDS: Final = 60.0
MAX_OPEN: Final = 8
# Only an answer of the port has this header: the ID of the receiver.
PEER_HEADER: Final = "Hagent-Peer"
# The status of each code of a call.
STATUS: Final[Mapping[str, int]] = {
    "bad_request": 400,
    "too_large": 413,
    "rate_limited": 429,
    "peer_not_allowed": 403,
    "peer_sub_agent": 403,
    "port_closed": 403,
    "port_not_found": 404,
    "peer_off": 409,
    "port_down": 502,
    "machine_busy": 503,
    "port_timeout": 504,
}


class CallError(Exception):
    """A refused or failed call. ``code`` is stable."""

    def __init__(self, code: str, message: str, retry: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry = retry


@dataclass(frozen=True, slots=True)
class Target:
    """A port that the caller can call now."""

    sender: Agent
    receiver: Agent
    port: port_rows.Port


@dataclass(frozen=True, slots=True)
class ApiParts:
    """What the service needs. ``socket_of(agent_id, key)`` gives the host
    socket of a port. ``held`` is true when the operator stopped the machine."""

    db: Database
    reader: AgentReader
    socket_of: Callable[[str, str], str]
    held: Callable[[str], Awaitable[bool]]
    traffic: Traffic


def channel_path(receiver_id: str, name: str) -> str:
    return f"{PREFIX}/{receiver_id}/{name}"


def _allowed(raw_path: str, prefix: str) -> bool:
    """True when the encoded path is clean and below ``prefix``."""
    path = unquote(raw_path)
    return clean_tail(raw_path[1:], path[1:]) and under(path, prefix)


def _raw_path(request: web.Request, port: port_rows.Port) -> str:
    """The encoded path for the port. Raise ``CallError``."""
    raw = "/" + request.rel_url.raw_path.split("/", 4)[4]
    if not _allowed(raw, port.path):
        msg = (
            f"the path must be below {port.path}, with no '.', '..' or empty"
            " segment, no encoded '/' and no '\\'"
        )
        raise CallError("bad_request", msg)
    return raw


def moved(value: str, raw_path: str, target: Target) -> str | None:
    """The channel path for a ``Location`` of the port, or ``None`` when it does
    not stay below the declared path of the port."""
    if "\\" in value or any(ord(c) <= 0x20 for c in value):  # noqa: PLR2004
        return None
    host = f"127.0.0.1:{target.port.port}"
    try:
        found = urlsplit(urljoin(f"http://{host}{raw_path}", value))
    except ValueError:
        return None
    if (found.scheme, found.netloc) != ("http", host):
        return None
    if not found.path or not _allowed(found.path, target.port.path):
        return None
    query = f"?{found.query}" if found.query else ""
    return channel_path(target.receiver.id, target.port.name) + found.path + query


def _headers(request: web.Request, target: Target) -> CIMultiDict[str]:
    """The headers that go to the port."""
    out = port_proxy.request_headers(request, target.port.port)
    # The app read and unpacked the whole body already.
    out.popall("Expect", None)
    out.popall("Content-Encoding", None)
    # Else the HTTP client of the app asks for a packed answer, and the caller
    # did not say that it can unpack one.
    out.setdefault("Accept-Encoding", "identity")
    out[SENDER_HEADER] = target.sender.id
    return out


class PeerApis:
    """The calls of the machines of one install to the ``api`` ports of peers."""

    # The time between two checks of an open call.
    check_seconds: float = 15.0

    def __init__(self, parts: ApiParts) -> None:
        self._parts = parts
        self.gate = port_proxy.Gate(MAX_OPEN)
        # The times of the recent calls, by (caller, receiver).
        self._calls: dict[tuple[str, str], collections.deque[float]] = {}

    # ------------------------------------------------------------ checks

    async def target(self, sender_id: str, receiver_id: str, name: str) -> Target:
        """The port when the caller can call it now. Raise ``CallError``."""
        sender = await self._parts.reader.get(sender_id)
        refusal = sender_refusal(sender)
        if refusal is not None or sender is None:
            raise CallError(*(refusal or ("peer_not_allowed", "no caller")))
        receiver = await self._linked(sender, receiver_id)
        if receiver is None:
            # One text for each reason: it must not tell that the agent exists.
            msg = "no link permits calls to this agent"
            raise CallError("peer_not_allowed", msg)
        if not receiver.enabled:
            raise CallError("peer_off", f"the agent {receiver.name!r} is turned off")
        if await self._parts.held(receiver_id):
            msg = f"the operator stopped the machine of {receiver.name!r}"
            raise CallError("machine_busy", msg)
        port = await self._parts.db.run(lambda c: port_rows.named(c, receiver_id, name))
        if port is None or port.mode != "api":
            msg = f"the agent {receiver.name!r} has no api port with this name"
            raise CallError("port_not_found", msg)
        if not port.peers:
            msg = f"the port {name!r} of {receiver.name!r} does not permit peers"
            raise CallError("port_closed", msg)
        return Target(sender, receiver, port)

    async def _linked(self, sender: Agent, receiver_id: str) -> Agent | None:
        """The receiver when both lists permit the link, else ``None``."""
        # ``list_refusal`` checks both lists. This check comes before the read, so
        # that the time tells nothing about an agent with no link.
        if receiver_id not in sender.definition.peers.send_to:
            return None
        receiver = await self._parts.reader.get(receiver_id)
        if (
            receiver is None
            or receiver.parent_agent_id is not None
            or not MACHINE.owns(receiver.definition)
            or list_refusal(sender, receiver) is not None
        ):
            return None
        return receiver

    def _rate(self, key: tuple[str, str]) -> bool:
        """Count one call. False when the pair had its ``MAX_CALLS``."""
        now = time.monotonic()
        calls = self._calls.setdefault(key, collections.deque())
        while calls and calls[0] <= now - WINDOW_SECONDS:
            calls.popleft()
        if len(calls) >= MAX_CALLS:
            return False
        calls.append(now)
        return True

    # ------------------------------------------------------------ list

    async def ports(self, sender_id: str) -> list[dict[str, Any]]:
        """The ports that the agent can call."""
        sender = await self._parts.reader.get(sender_id)
        if sender is None or sender_refusal(sender) is not None:
            return []
        out = []
        for peer_id in sender.definition.peers.send_to:
            peer = await self._linked(sender, peer_id)
            if peer is None or not peer.enabled:
                continue
            found = await self._parts.db.run(
                lambda c, i=peer_id: port_rows.list_ports(c, i)  # type: ignore[misc]
            )
            out += [
                {
                    "agent_id": peer.id,
                    "agent_name": peer.name,
                    "port": p.name,
                    "title": p.title,
                    "path": p.path,
                    "url": f"{CHANNEL_URL}{channel_path(peer.id, p.name)}{p.path}",
                }
                for p in found
                if p.mode == "api" and p.peers
            ]
        return out

    # ------------------------------------------------------------ calls

    async def call(
        self, request: web.Request, sender_id: str, receiver_id: str, name: str
    ) -> web.StreamResponse:
        """One request to ``/apis/<receiver_id>/<name>/...``. Raise
        ``CallError`` or ``BodyError``."""
        target = await self.target(sender_id, receiver_id, name)
        path = _raw_path(request, target.port)
        if "Upgrade" in request.headers:
            raise CallError("not_supported", "an api call takes no WebSocket")
        try:
            with self.gate.hold((sender_id, f"{receiver_id}/{name}")):
                if not self._rate((sender_id, receiver_id)):
                    msg = (
                        f"more than {MAX_CALLS} calls to {target.receiver.name!r}"
                        f" in {WINDOW_SECONDS:.0f} s"
                    )
                    raise CallError("rate_limited", msg, WINDOW_SECONDS)
                return await self._recorded(request, target, path)
        except port_proxy.PortBusyError:
            msg = f"you have {MAX_OPEN} open calls to this port"
            raise CallError("rate_limited", msg, 1) from None

    async def _recorded(
        self, request: web.Request, target: Target, path: str
    ) -> web.StreamResponse:
        """Make the call, with its record."""
        traffic = self._parts.traffic
        call = ApiCall(
            uuid.uuid4().hex,
            target.receiver.id,
            target.sender.id,
            target.port.name,
            datetime.now(UTC).isoformat(),
            request.method,
            unquote(path),
            request.rel_url.raw_query_string,
        )
        began = time.monotonic()
        traffic.api_open(call)
        tap = Tap()
        body = b""
        # What stays when the app stops during the call.
        status, code = 502, "app_restart"
        try:
            body = bytes(
                await bodies.read_body(request, request[bodies.HOLD], MAX_BODY)
            )
            if body:
                # The read can take long: the link and the port must hold now.
                target = await self.target(call.sender_id, call.agent_id, call.port)
                path = _raw_path(request, target.port)
            status, ended, response = await self._forward(
                request, target, path, body, tap
            )
            code = ended or ""
        except (CallError, bodies.BodyError) as err:
            code = err.code
            status = STATUS.get(code, 502)
            raise
        except Exception:
            code = "upstream_error"
            raise
        else:
            return response
        finally:
            sent = Raw.start_of(body, request.headers.get("Content-Type"))
            traffic.api_end(
                call,
                status=status,
                code=code or None,
                duration_ms=round((time.monotonic() - began) * 1000),
                request=sent if body else None,
                answer=tap.raw(),
            )

    async def _forward(
        self,
        request: web.Request,
        target: Target,
        path: str,
        body: bytes,
        tap: Tap,
    ) -> tuple[int, str | None, web.StreamResponse]:
        """Forward the call. Return the status, the code of an answer that a
        check cut, and the answer. Raise ``CallError``."""
        query = request.rel_url.raw_query_string
        port = target.port
        cut: CallError | None = None

        async def watch(scope: asyncio.Timeout) -> None:
            nonlocal cut
            while cut is None:
                await asyncio.sleep(self.check_seconds)
                cut = await self._ended(request, target)
            scope.reschedule(asyncio.get_running_loop().time())

        try:
            async with asyncio.timeout(None) as scope:
                watcher = asyncio.create_task(watch(scope), name="api-call-check")
                try:
                    response = await port_proxy.forward(
                        request,
                        self._parts.socket_of(target.receiver.id, port.key),
                        port.port,
                        f"{path}?{query}" if query else path,
                        body,
                        headers=_headers(request, target),
                        extra={PEER_HEADER: target.receiver.id},
                        tap=tap,
                        location=lambda value: moved(value, path, target),
                    )
                finally:
                    watcher.cancel()
        except port_proxy.PortUnreachableError as err:
            msg = f"the machine of {target.receiver.name!r} does not run now"
            raise CallError("machine_busy", msg) from err
        except port_proxy.PortTimeoutError as err:
            msg = "the port has the call, but its answer did not start in time"
            raise CallError("port_timeout", msg) from err
        except port_proxy.PortDownError as err:
            msg = "the port ended the connection with no answer"
            raise CallError("port_down", msg) from err
        except TimeoutError:
            if cut is None:
                raise
            if tap.status is None:
                raise cut from None
            # The caller has a part of the answer: only the end of the
            # connection tells it that the rest does not come.
            if request.protocol is not None:
                request.protocol.force_close()
            return tap.status, cut.code, web.Response(status=tap.status)
        return response.status, None, response

    async def _ended(self, request: web.Request, target: Target) -> CallError | None:
        """Why an open call must end now, or ``None``."""
        if request.transport is None or request.transport.is_closing():
            return CallError("caller_gone", "the caller closed the connection")
        try:
            now = await self.target(
                target.sender.id, target.receiver.id, target.port.name
            )
        except CallError as err:
            return err
        except Exception:
            _LOG.exception("cannot check an open api call: it ends")
            return CallError("upstream_error", "the check of the link failed")
        if now.port != target.port:
            return CallError("port_down", "the agent changed the port")
        return None


type AgentOf = Callable[[web.Request], str]
type ErrorResponse = Callable[..., web.Response]


class ApiRoutes:
    """``/apis`` and ``/apis/<agent>/<port>/...`` of the channel."""

    def __init__(self, apis: PeerApis, error: ErrorResponse, agent_of: AgentOf) -> None:
        self._apis = apis
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get(PREFIX, self._list)
        for method in METHODS:
            app.router.add_route(
                method, PREFIX + "/{agent}/{port}/{tail:.*}", self._call
            )
        app.router.add_route("*", PREFIX + "{tail:.*}", self._other)

    async def _list(self, request: web.Request) -> web.Response:
        found = await self._apis.ports(self._agent_of(request))
        return json_response({"apis": found})

    async def _call(self, request: web.Request) -> web.StreamResponse:
        try:
            return await self._apis.call(
                request,
                self._agent_of(request),
                request.match_info["agent"],
                request.match_info["port"],
            )
        except CallError as err:
            return self._error(
                err.code,
                err.message,
                status=STATUS.get(err.code),
                retry_after=err.retry,
            )

    async def _other(self, request: web.Request) -> web.Response:
        return self._error(
            "not_supported",
            f"{request.method} {request.path} is no api call: use"
            f" {', '.join(METHODS)} {PREFIX}/<agent>/<port>/<path>",
        )
