"""Agent calls over A2A from a machine (design-machine section 5.5,
TASK-210.6).

The channel serves ``/agents``, ``/agents/<id>`` and ``/a2a/<agent>/...`` to
the machine of the sender. The sender is always the agent of the channel
socket, never a value of the request.

A2A is the Agent2Agent protocol, version 1.0, with the HTTP+JSON binding
(a2a-sdk 1.4.1). The channel is a proxy to the receiver ``<agent>``:

- **Checks.** Before anything reaches the receiver, the service runs the
  peer checks of design section 7.7 with the current cores of both agents:
  the sender is a live top-level agent that is on, ``peers.send_to`` of the
  sender lists the receiver, the receiver is a live top-level agent that is
  on, and ``peers.accept_from`` of the receiver lists the sender. A machine
  agent has no ``peer`` tool group, so that check does not apply to it. The
  channel counts no depth for a machine sender. A refused call reaches no
  agent and starts no model call, so it costs nothing.
- **Rate.** ``SendMessage`` and ``SendStreamingMessage`` count for the hourly
  limit of the pair (the lower ``peers.max_per_hour`` of the two agents): the
  peer invocations of the receiver from the sender, and the A2A calls that
  the channel forwarded to an ``a2a`` port.
- **A machine receiver with an ``a2a`` port** gets the call on that port.
  The app starts a stopped machine and waits at most 60 s for the port. The
  card gets one HTTP+JSON interface at the channel address of the sender.
  ``SendMessage`` gets ``message.metadata["hagent.sender"]`` (agent ID and
  name). The app writes it over any value of the sender.
- **Another receiver** (a code or pipeline agent, or a machine agent with no
  ``a2a`` port) gets ``SendMessage`` as a peer message: the text parts, at
  most 4000 characters. The answer is a task in the state
  ``TASK_STATE_SUBMITTED`` with the invocation ID as task ID. The app makes
  the card. The other methods answer ``not_supported``.
- **A code or pipeline sender** (TASK-210.44) sends a peer message with its
  ``peer`` tools. The peer service checks it, and the router submits a peer
  invocation. The machine harness then calls ``deliver``: a receiver with an
  ``a2a`` port gets ``SendMessage`` with ``Hagent-Sender`` and
  ``hagent.sender`` from the peer block that the app wrote. A receiver with
  no ``a2a`` port gets an inbox item.
- **Record.** Each call puts its request and its answer into ``Traffic``
  (TASK-268.1), which never delays or fails it.
- **Errors** use the error shape of the HTTP+JSON binding: ``code``,
  ``status``, ``message`` and ``details`` with one ``google.rpc.ErrorInfo``.
  The stock client of a2a-sdk 1.4.1 reads the first ``ErrorInfo``, maps its
  ``reason`` to an A2A error and keeps its ``metadata``. So the reason is an
  A2A reason, and ``metadata.hagent_code`` holds the hagent code, for example
  ``peer_not_accepted``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote

from aiohttp import web

from hagent_app import json_text
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import json_response
from hagent_app.machine import bodies, port_proxy
from hagent_app.machine import ports as port_rows
from hagent_app.machine.traffic import Tap
from hagent_app.machine.traffic_text import Raw
from hagent_app.peers.rules import link_refusal, sender_refusal
from hagent_app.peers.service import pair_count
from hagent_app.router.models import PEER_KEY, PEER_SOURCE, InvocationRequest
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.agents.models import Agent
    from hagent_app.agents.service import AgentReader
    from hagent_app.machine.traffic import Traffic
    from hagent_app.peers.service import Handle
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

CHANNEL_URL: Final = "http://127.0.0.1:3180"
PROTOCOL_BINDING: Final = "HTTP+JSON"
PROTOCOL_VERSION: Final = "1.0"
MEDIA_TYPE: Final = "application/a2a+json"
CARD_PATH: Final = ".well-known/agent-card.json"
SENDER_KEY: Final = "hagent.sender"
MAX_TEXT: Final = 4000
# The body of a call, as each other command of the channel (section 6).
MAX_BODY: Final = bodies.MAX_COMMAND_BYTES
MAX_CARD: Final = 1024 * 1024
_CARD_SLOTS = 8
type _CardKey = tuple[str, str, str, int]
RATE_WINDOW: Final = timedelta(hours=1)
# A task ID in a path: one segment.
_TASK = re.compile(r"^tasks/([^/:]{1,200})(:cancel)?$")
# The header with the sender of a forwarded call. The app sets it after the
# drop of each ``Hagent-*`` header of the sender, so the receiver can trust it.
SENDER_HEADER: Final = "Hagent-Sender"

ERROR_INFO: Final = "type.googleapis.com/google.rpc.ErrorInfo"
A2A_DOMAIN: Final = "a2a-protocol.org"
# hagent code: (HTTP status, gRPC status, A2A reason).
_ERRORS: Mapping[str, tuple[int, str, str]] = {
    "peer_not_allowed": (403, "PERMISSION_DENIED", "INVALID_REQUEST"),
    "peer_not_accepted": (403, "PERMISSION_DENIED", "INVALID_REQUEST"),
    "peer_sub_agent": (403, "PERMISSION_DENIED", "INVALID_REQUEST"),
    "peer_not_found": (404, "NOT_FOUND", "INVALID_REQUEST"),
    "peer_off": (409, "FAILED_PRECONDITION", "INVALID_REQUEST"),
    "peer_rate_limit": (429, "RESOURCE_EXHAUSTED", "INVALID_REQUEST"),
    "bad_request": (400, "INVALID_ARGUMENT", "INVALID_PARAMS"),
    "too_large": (413, "INVALID_ARGUMENT", "INVALID_PARAMS"),
    # The channel holds too many request bodies of all agents now.
    "rate_limited": (429, "RESOURCE_EXHAUSTED", "INTERNAL_ERROR"),
    "not_supported": (400, "FAILED_PRECONDITION", "UNSUPPORTED_OPERATION"),
    "machine_busy": (503, "UNAVAILABLE", "INTERNAL_ERROR"),
    "unavailable": (503, "UNAVAILABLE", "INTERNAL_ERROR"),
}


class A2aError(Exception):
    """A refused or failed call. ``code`` is a hagent code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def a2a_error(code: str, message: str) -> web.Response:
    """An error in the shape of the HTTP+JSON binding, with the hagent code
    in the metadata of the ``ErrorInfo``."""
    status, grpc, reason = _ERRORS.get(code, (502, "INTERNAL", "INTERNAL_ERROR"))
    body = {
        "error": {
            "code": status,
            "status": grpc,
            "message": message,
            "details": [
                {
                    "@type": ERROR_INFO,
                    "reason": reason,
                    "domain": A2A_DOMAIN,
                    "metadata": {"hagent_code": code},
                }
            ],
        }
    }
    response = json_response(body, status=status)
    response.content_type = MEDIA_TYPE
    response.headers["x-should-retry"] = "false"
    return response


def channel_url(receiver_id: str) -> str:
    """The address of the receiver for a stock A2A client in the sender."""
    return f"{CHANNEL_URL}/a2a/{receiver_id}"


def interface(receiver_id: str) -> dict[str, str]:
    return {
        "url": channel_url(receiver_id),
        "protocolBinding": PROTOCOL_BINDING,
        "protocolVersion": PROTOCOL_VERSION,
    }


def app_card(receiver: Agent) -> dict[str, Any]:
    """The card of a receiver with no ``a2a`` port: one skill, ``message``."""
    return {
        "name": receiver.name,
        "description": (
            f"The hagent agent {receiver.name!r}. It takes a short text as a peer"
            " message and can answer with a message of its own."
        ),
        "version": "1",
        "supportedInterfaces": [interface(receiver.id)],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "message",
                "name": "message",
                "description": (
                    f"Send a text of at most {MAX_TEXT} characters. The task"
                    " stays submitted; the agent answers with a message of its"
                    " own, if it wants to."
                ),
                "tags": ["message"],
            }
        ],
    }


# The fields of a card that no longer hold after the rewrite.
_CARD_DROP = frozenset(
    {"additionalInterfaces", "signatures", "supportsAuthenticatedExtendedCard"}
)


def rewrite_card(card: Any, receiver_id: str) -> dict[str, Any]:
    """The card of a machine receiver, with one HTTP+JSON interface at the
    channel address. A signature no longer holds, so it goes."""
    if not isinstance(card, dict):
        msg = "the a2a port sent no agent card"
        raise A2aError("upstream_error", msg)
    out = {
        k: v
        for k, v in card.items()
        if k
        not in {
            "additionalInterfaces",
            "signatures",
            "supportsAuthenticatedExtendedCard",
        }
    }
    out["supportedInterfaces"] = [interface(receiver_id)]
    if "url" in out:
        out["url"] = channel_url(receiver_id)
    if "preferredTransport" in out:
        out["preferredTransport"] = PROTOCOL_BINDING
    return out


def message_text(body: Any) -> str:
    """The text parts of a ``SendMessageRequest``. Raise ``A2aError``."""
    message = body.get("message") if isinstance(body, dict) else None
    parts = message.get("parts") if isinstance(message, dict) else None
    if not isinstance(parts, list):
        raise A2aError("bad_request", "the request needs a message with parts")
    texts = [
        p["text"]
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str)
    ]
    text = "\n".join(t for t in texts if t)
    if not text.strip():
        raise A2aError("bad_request", "the message has no text part")
    if len(text) > MAX_TEXT:
        msg = f"the text parts have more than {MAX_TEXT} characters"
        raise A2aError("bad_request", msg)
    return text


def with_sender(body: Any, sender: Agent) -> dict[str, Any]:
    """The ``SendMessageRequest`` with the sender in the message metadata.
    Raise ``A2aError``."""
    message = body.get("message") if isinstance(body, dict) else None
    if not isinstance(message, dict):
        raise A2aError("bad_request", "the request needs a message object")
    metadata = message.get("metadata")
    message = {
        **message,
        "metadata": {
            **(metadata if isinstance(metadata, dict) else {}),
            SENDER_KEY: {"agent_id": sender.id, "name": sender.name},
        },
    }
    return {**body, "message": message}


def record_call(  # noqa: PLR0913 - one record
    conn: sqlite3.Connection,
    *,
    agent_id: str,
    kind: str,
    method: str,
    path: str,
    status: int,
    port: str | None = None,
    sender_id: str | None = None,
    code: str | None = None,
    counted: bool = False,
) -> int:
    """Store the record of one webhook or A2A call. Return its ID."""
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO machine_port_calls (agent_id, kind, port, sender_id, at,"
            " method, path, status, code, counted) VALUES (?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?)",
            (
                agent_id,
                kind,
                port,
                sender_id,
                datetime.now(UTC).isoformat(),
                method,
                path[:512],
                status,
                code,
                int(counted),
            ),
        )
    return int(cur.lastrowid or 0)


def set_status(
    conn: sqlite3.Connection, call_id: int, status: int, code: str | None
) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE machine_port_calls SET status = ?, code = ? WHERE id = ?",
            (status, code, call_id),
        )


type Submit = Callable[[InvocationRequest], Awaitable[Handle]]


@dataclass(frozen=True, slots=True)
class PeerMessage:
    """A peer message of the router to a machine receiver: the sender from
    the peer block that the app wrote, the invocation and the text."""

    sender_id: str
    invocation_id: str
    text: str


@dataclass(frozen=True, slots=True)
class Delivered:
    """The answer of an ``a2a`` port to a peer message. ``task`` holds only
    the ID and the state of the task of the receiver, never its content."""

    status: int
    task: dict[str, str] | None


def _check_status(status: int) -> None:
    """Raise ``A2aError`` for an answer that is not 2xx."""
    if not 200 <= status < 300:  # noqa: PLR2004
        msg = f"the a2a port answered SendMessage with HTTP {status}"
        raise A2aError("upstream_error", msg)


def _task_of(data: bytes) -> dict[str, str] | None:
    """The ID and the state of the task in a ``SendMessageResponse``, or
    ``None``. The machine is not trusted: only two short strings stay."""
    try:
        found = json.loads(data)
    except ValueError, RecursionError:
        return None
    task = found.get("task") if isinstance(found, dict) else None
    if not isinstance(task, dict):
        return None
    out: dict[str, str] = {}
    status = task.get("status")
    state = status.get("state") if isinstance(status, dict) else None
    for key, value, limit in (("id", task.get("id"), 200), ("state", state, 64)):
        if isinstance(value, str):
            short = value[:limit]
            try:
                short.encode()
            except UnicodeEncodeError:
                continue
            out[key] = short
    return out or None


async def _never_held(agent_id: str) -> bool:
    del agent_id
    return False


@dataclass(frozen=True, slots=True)
class A2aParts:
    """What the service needs. ``submit`` is the router, or ``None`` before
    it runs. ``socket_of(agent_id, key)`` gives the host socket of a port.
    ``ensure`` makes the machine of an agent run."""

    db: Database
    reader: AgentReader
    socket_of: Callable[[str, str], str]
    ensure: Callable[[str], Awaitable[None]]
    submit: Callable[[], Submit | None]
    # True when the operator stopped the machine (``MachineComponent.held``).
    held: Callable[[str], Awaitable[bool]] = _never_held
    # The record of the content (TASK-268.1), or ``None`` for no record.
    traffic: Traffic | None = None
    # One lock over the count and the send, so that two messages at the same
    # time cannot both pass the hourly limit. All paths of the limit share it.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class A2a:
    """The A2A calls of the machines of one install."""

    # The time to wait for the a2a port of a machine (section 7.2).
    port_seconds: float = 60.0

    def __init__(self, parts: A2aParts) -> None:
        self._parts = parts
        self._lock = parts.lock
        # Concurrent readers of one address share its fetch and parse.
        self._fetching: dict[_CardKey, asyncio.Task[bytes]] = {}
        self._cards: dict[_CardKey, tuple[float, bytes]] = {}
        # The last peer message of each sender and receiver pair in
        # ``deliver``: each message waits for the one before it, so that the
        # messages of one sender reach the port in their order.
        self._pairs: dict[tuple[str, str], asyncio.Future[None]] = {}

    # ------------------------------------------------------------ checks

    async def _agent(self, agent_id: str) -> Agent | None:
        return await self._parts.reader.get(agent_id)

    async def link(self, sender_id: str, receiver_id: str) -> tuple[Agent, Agent]:
        """The sender and the receiver when the link holds now. Raise
        ``A2aError`` with a ``peer_*`` code."""
        sender = await self._agent(sender_id)
        refusal = sender_refusal(sender)
        if refusal is not None or sender is None:
            code, message = refusal or ("peer_not_found", "no sender")
            raise A2aError(code, message)
        if receiver_id not in sender.definition.peers.send_to:
            msg = (
                f"the agent {receiver_id!r} is not in peers.send_to of {sender.name!r}"
            )
            raise A2aError("peer_not_allowed", msg)
        receiver = await self._agent(receiver_id)
        if receiver is None:
            msg = f"the agent {receiver_id!r} no longer exists"
            raise A2aError("peer_not_found", msg)
        refusal = link_refusal(sender, receiver)
        if refusal is not None:
            raise A2aError(*refusal)
        return sender, receiver

    async def _rate(self, sender: Agent, receiver: Agent) -> None:
        per_hour = min(
            sender.definition.peers.max_per_hour,
            receiver.definition.peers.max_per_hour,
        )
        since = (datetime.now(UTC) - RATE_WINDOW).isoformat()
        sent = await self._parts.db.run(
            lambda c: pair_count(c, sender.id, receiver.id, since)
        )
        if sent >= per_hour:
            msg = (
                f"{sent} messages went to {receiver.name!r} in the last hour; the"
                f" limit is {per_hour} (peers.max_per_hour)"
            )
            raise A2aError("peer_rate_limit", msg)

    # ------------------------------------------------------------ facts

    async def peers(self, sender_id: str) -> list[dict[str, Any]]:
        """The agents of ``peers.send_to`` of the sender that exist and are
        on."""
        sender = await self._agent(sender_id)
        if sender is None:
            return []
        out = []
        for peer_id in sender.definition.peers.send_to:
            entry = await self.peer(sender_id, peer_id)
            if entry is not None:
                out.append(entry)
        return out

    async def peer(self, sender_id: str, peer_id: str) -> dict[str, Any] | None:
        """One entry of ``/agents``, or ``None``. ``a2a`` is true when the
        receiver accepts calls of the sender now."""
        sender = await self._agent(sender_id)
        if sender is None or peer_id not in sender.definition.peers.send_to:
            return None
        peer = await self._agent(peer_id)
        if peer is None or not peer.enabled or peer.parent_agent_id is not None:
            return None
        return {
            "agent_id": peer.id,
            "name": peer.name,
            "kind": peer.definition.kind,
            "description": None,
            "a2a": sender.id in peer.definition.peers.accept_from,
        }

    # ------------------------------------------------------------ record

    def _request(
        self, ref: str, receiver: Agent, sender: Agent, body: bytes, **kw: Any
    ) -> None:
        """Record the request of a message."""
        if self._parts.traffic is not None:
            raw = Raw(body, len(body), "application/json")
            self._parts.traffic.put(ref, "request", receiver.id, sender.id, raw, **kw)

    def _answer(self, ref: str, receiver: Agent, sender: Agent, tap: Tap) -> None:
        """Record the answer of the port to a message."""
        if self._parts.traffic is not None:
            self._parts.traffic.put(ref, "answer", receiver.id, sender.id, tap.raw())

    async def _ended(self, call_id: int | None, status: int, code: str | None) -> None:
        """Set the end of a call record. The answer passed, so a fault of the
        database must not fail the call."""
        if call_id is None:
            return
        try:
            await self._parts.db.run(lambda c: set_status(c, call_id, status, code))
        except Exception:
            _LOG.exception("the record of A2A call %d has no end", call_id)

    async def _uncounted(
        self, receiver: Agent, sender: Agent, status: int
    ) -> int | None:
        """The record of a peer message. Its invocation counts for the hourly
        limit, so a fault of the database does not stop the message."""
        try:
            return await self._parts.db.run(
                lambda c: record_call(
                    c,
                    agent_id=receiver.id,
                    kind="a2a",
                    method="POST",
                    path="/message:send",
                    status=status,
                    sender_id=sender.id,
                )
            )
        except Exception:
            _LOG.exception("a peer message has no call record")
            return None

    # ------------------------------------------------------------ calls

    async def a2a_port(self, agent: Agent) -> port_rows.Port | None:
        if not MACHINE.owns(agent.definition):
            return None
        return await self._parts.db.run(lambda c: port_rows.port_of(c, agent.id, "a2a"))

    async def call(
        self, request: web.Request, sender_id: str, receiver_id: str, tail: str
    ) -> web.StreamResponse:
        """One request to ``/a2a/<receiver_id>/<tail>``."""
        try:
            return await self._call(request, sender_id, receiver_id, tail)
        except A2aError as err:
            return a2a_error(err.code, err.message)

    async def _call(
        self, request: web.Request, sender_id: str, receiver_id: str, tail: str
    ) -> web.StreamResponse:
        operation = _operation(request.method, tail)
        sender, receiver = await self.link(sender_id, receiver_id)
        if operation is None:
            msg = f"{request.method} {tail} is not an A2A request of the channel"
            raise A2aError("not_supported", msg)
        port = await self.a2a_port(receiver)
        if port is None:
            return await self._app_receiver(request, operation, sender, receiver)
        return await self._machine_receiver(request, operation, sender, receiver, port)

    async def _app_receiver(
        self, request: web.Request, operation: str, sender: Agent, receiver: Agent
    ) -> web.StreamResponse:
        """A receiver with no ``a2a`` port: the call becomes a peer message."""
        if operation == "card":
            return _json(app_card(receiver))
        if operation != "send":
            msg = (
                f"the agent {receiver.name!r} takes only SendMessage; it has no"
                " a2a port"
            )
            raise A2aError("not_supported", msg)
        sent = await _read_json(request)
        text = message_text(sent)
        submit = self._parts.submit()
        if submit is None:
            raise A2aError("unavailable", "the router does not run")
        async with self._lock:
            await self._rate(sender, receiver)
            block = {"agent_id": sender.id, "agent_name": sender.name, "depth": 1}
            handle = await submit(
                InvocationRequest(
                    receiver.id, PEER_SOURCE, text=text, caller={PEER_KEY: block}
                )
            )
        if handle.done():
            result = await handle.result()
            if result.status in {"error", "cancelled"} and result.path is None:
                code = result.error_code or "peer_refused"
                msg = (
                    f"the agent {receiver.name!r} did not take the message:"
                    f" {result.error or code}"
                )
                raise A2aError("peer_off" if code == "agent_off" else code, msg)
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        task = {
            "id": handle.invocation_id,
            "contextId": handle.invocation_id,
            "status": {"state": "TASK_STATE_SUBMITTED", "timestamp": now},
            "metadata": {"hagent.invocation_id": handle.invocation_id},
        }
        # The whole message of the sender: the invocation has only its text.
        self._request(
            f"inv:{handle.invocation_id}",
            receiver,
            sender,
            await asyncio.to_thread(_dumps, sent),
        )
        await self._uncounted(receiver, sender, 200)
        return _json({"task": task})

    async def _machine_receiver(
        self,
        request: web.Request,
        operation: str,
        sender: Agent,
        receiver: Agent,
        port: port_rows.Port,
    ) -> web.StreamResponse:
        """A machine receiver with an ``a2a`` port: the channel forwards the
        call to the port."""
        body = b""
        if operation in {"send", "stream"}:
            sent = with_sender(await _read_json(request), sender)
            # A body of 100,000 values takes time to write: off the event loop.
            body = await asyncio.to_thread(_dumps, sent)
        socket = self._parts.socket_of(receiver.id, port.key)
        call_id: int | None = None
        if operation in {"send", "stream"}:
            async with self._lock:
                await self._rate(sender, receiver)
                call_id = await self._parts.db.run(
                    lambda c: record_call(
                        c,
                        agent_id=receiver.id,
                        kind="a2a",
                        method=request.method,
                        path=f"/message:{operation}",
                        status=0,
                        sender_id=sender.id,
                        counted=True,
                    )
                )
            self._request(f"call:{call_id}", receiver, sender, body)
        code: str | None = None
        status = 502
        tap = Tap()
        try:
            if call_id is not None:
                # Only a send may start the machine, after the rate check. A
                # read finds the port down and gets ``machine_busy`` at once.
                await self._ready(receiver.id, socket, port.port, sender)
            if operation == "card":
                card = await self._card(receiver, socket, port.port, sender, tap)
                status = card.status
                return card
            # The checked operation, quoted again: the path holds no other
            # segment.
            path = "/" + quote(request.match_info["tail"], safe="/:.")
            query = request.rel_url.raw_query_string
            headers = port_proxy.request_headers(request, port.port)
            headers[SENDER_HEADER] = sender.id
            if body:
                headers["Content-Type"] = "application/json"
            try:
                response = await port_proxy.forward(
                    request,
                    socket,
                    port.port,
                    f"{path}?{query}" if query else path,
                    body,
                    headers=headers,
                    tap=tap,
                )
            except port_proxy.PortDownError as err:
                raise A2aError("machine_busy", str(err)) from err
            status = response.status
        except A2aError as err:
            code = err.code
            raise
        else:
            return response
        finally:
            if call_id is not None:
                self._answer(f"call:{call_id}", receiver, sender, tap)
            elif self._parts.traffic is not None:
                tail = request.match_info["tail"]
                self._parts.traffic.read(
                    receiver.id,
                    sender.id,
                    request.method,
                    ("/" + quote(tail, safe="/:."))[:512],
                    raw=tap.raw(),
                    status=status,
                    code=code,
                )
            await self._ended(call_id, status, code)

    # ------------------------------------------------- app senders

    async def has_port(self, agent: Agent) -> bool:
        """True when a peer message goes to the ``a2a`` port of the agent:
        the agent has an ``a2a`` port, and the operator did not stop its
        machine. A message to a stopped machine is an inbox item: it waits
        until the operator starts the machine (TASK-210.44)."""
        if await self.a2a_port(agent) is None:
            return False
        return not await self._parts.held(agent.id)

    @contextlib.asynccontextmanager
    async def _pair(
        self, sender_id: str, receiver_id: str, release: Callable[[], None]
    ) -> AsyncIterator[None]:
        """Wait for the turn of this message in its pair. The place in the
        order is taken before the first ``await``. Then ``release`` frees the
        lane of the router, so a wait never holds the lane."""
        key = (sender_id, receiver_id)
        before = self._pairs.get(key)
        mine: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pairs[key] = mine
        release()
        try:
            if before is not None:
                await asyncio.shield(before)
            yield
        finally:
            if before is None or before.done():
                mine.set_result(None)
            else:
                # A cancelled wait: the next message still waits for the
                # message before this one.
                before.add_done_callback(lambda _: mine.set_result(None))
            if self._pairs.get(key) is mine and mine.done():
                del self._pairs[key]

    async def deliver(
        self,
        receiver: Agent,
        peer: PeerMessage,
        release: Callable[[], None] = lambda: None,
    ) -> Delivered | None:
        """Send a peer message of a code or pipeline agent to the ``a2a`` port
        of a machine receiver as ``SendMessage`` (TASK-210.44). Return
        ``None`` when the receiver has no ``a2a`` port: the message is then an
        inbox item. Raise ``A2aError``.

        The peer service checked both peer lists, the depth and the hourly
        limit of the pair before the submit, and the router checked the link
        at the start of the job. This method reads both agents again and
        checks both peer lists before the start of the machine, and again
        after it, just before the send. The invocation row of the message
        counts for the hourly limit, so the record of this call does not count
        again. ``Hagent-Sender`` and ``hagent.sender`` come from the peer
        block that the app wrote, never from a value of the sender.

        Each message of a pair waits for the message before it, so the order
        of one sender holds. ``release`` frees the lane of the router after
        the message took its place in that order, so the lane never waits.
        """
        async with self._pair(peer.sender_id, receiver.id, release):
            return await self._deliver(receiver.id, peer)

    async def _deliver(self, receiver_id: str, peer: PeerMessage) -> Delivered | None:
        sender, receiver = await self.link(peer.sender_id, receiver_id)
        port = await self.a2a_port(receiver)
        if port is None:
            return None
        body = {
            "message": {
                "messageId": peer.invocation_id,
                "role": "ROLE_USER",
                "parts": [{"text": peer.text[:MAX_TEXT]}],
                "metadata": {SENDER_KEY: {"agent_id": sender.id, "name": sender.name}},
            },
            # The app does not wait for the turn of the receiver.
            "configuration": {"returnImmediately": True},
        }
        socket = self._parts.socket_of(receiver.id, port.key)
        ref = f"inv:{peer.invocation_id}"
        call_id = await self._uncounted(receiver, sender, 0)
        # The request of the sender itself, when there is one, says more.
        self._request(ref, receiver, sender, _dumps(body), replace=False)
        tap = Tap()
        status, code = 502, None
        try:
            await self._ready(receiver.id, socket, port.port, sender)
            # The start can take 60 s: the link must still hold now.
            sender, _ = await self.link(peer.sender_id, receiver.id)
            status, data = await self._post_send(socket, port.port, sender, body, tap)
            _check_status(status)
            return Delivered(status, await asyncio.to_thread(_task_of, data))
        except A2aError as err:
            code = err.code
            raise
        finally:
            self._answer(ref, receiver, sender, tap)
            await self._ended(call_id, status, code)

    async def _post_send(
        self, socket: str, port: int, sender: Agent, body: dict[str, Any], tap: Tap
    ) -> tuple[int, bytes]:
        """``POST /message:send`` to the port. Raise ``A2aError``."""
        try:
            status, headers, data = await port_proxy.fetch(
                socket,
                port,
                "POST",
                "/message:send",
                body=_dumps(body),
                headers={SENDER_HEADER: sender.id, "Content-Type": "application/json"},
                limit=MAX_CARD,
                seconds=self.port_seconds,
            )
        except port_proxy.BodyTooLargeError as err:
            raise A2aError("upstream_error", str(err)) from err
        except port_proxy.PortDownError as err:
            raise A2aError("machine_busy", str(err)) from err
        _tapped(tap, status, headers, data)
        return status, data

    async def _ready(
        self, receiver_id: str, socket: str, port: int, sender: Agent
    ) -> None:
        """Start the machine when it is stopped, then wait for the port.
        Raise ``A2aError`` with ``machine_busy``."""
        deadline = time.monotonic() + self.port_seconds
        started = False
        while True:
            try:
                await port_proxy.fetch(
                    socket,
                    port,
                    "GET",
                    f"/{CARD_PATH}",
                    headers={SENDER_HEADER: sender.id},
                    limit=MAX_CARD,
                    seconds=5,
                )
            except port_proxy.BodyTooLargeError:
                return
            except port_proxy.PortDownError:
                pass
            else:
                return
            if not started:
                started = True
                try:
                    await self._parts.ensure(receiver_id)
                except Exception:
                    _LOG.exception("the machine of agent %s did not start", receiver_id)
            if time.monotonic() >= deadline:
                msg = f"the a2a port did not answer in {self.port_seconds:.0f} s"
                raise A2aError("machine_busy", msg)
            await asyncio.sleep(min(1.0, self.port_seconds / 10))

    async def _card(
        self, receiver: Agent, socket: str, port: int, sender: Agent, tap: Tap
    ) -> web.Response:
        # The port can vary its card by sender. The caller has already
        # checked the live link and port, including on a cache hit.
        key = (sender.id, receiver.id, socket, port)
        cached = self._cards.get(key)
        if cached is not None and cached[0] > time.monotonic():
            data = cached[1]
        else:
            task = self._fetching.get(key)
            if task is None:
                task = asyncio.create_task(
                    self._read_card(receiver, socket, port, sender, tap)
                )
                self._fetching[key] = task
                task.add_done_callback(partial(self._card_done, key))
                data = await asyncio.shield(task)
                return web.Response(body=data, content_type=MEDIA_TYPE)
            # Losing one reader must not cancel the fetch for the others.
            data = await asyncio.shield(task)
        _tapped(tap, 200, {"Content-Type": MEDIA_TYPE}, data)
        return web.Response(body=data, content_type=MEDIA_TYPE)

    def _card_done(self, key: _CardKey, task: asyncio.Task[bytes]) -> None:
        self._fetching.pop(key, None)
        if task.cancelled() or task.exception() is not None:
            return
        data = task.result()
        # At most eight rewritten cards of at most 2 MiB each.
        if len(data) <= 2 * MAX_CARD:
            self._cards.pop(key, None)
            if len(self._cards) >= _CARD_SLOTS:
                self._cards.pop(next(iter(self._cards)))
            self._cards[key] = time.monotonic() + 5, data

    async def _read_card(
        self, receiver: Agent, socket: str, port: int, sender: Agent, tap: Tap
    ) -> bytes:
        try:
            status, headers, data = await port_proxy.fetch(
                socket,
                port,
                "GET",
                f"/{CARD_PATH}",
                headers={SENDER_HEADER: sender.id},
                limit=MAX_CARD,
            )
        except (port_proxy.PortDownError, port_proxy.BodyTooLargeError) as err:
            raise A2aError("machine_busy", str(err)) from err
        _tapped(tap, status, headers, data)
        if status != 200:  # noqa: PLR2004
            msg = f"the a2a port answered the card with HTTP {status}"
            raise A2aError("upstream_error", msg)

        def encoded() -> bytes:
            try:
                card = json.loads(data)
                return json_text.dumps(rewrite_card(card, receiver.id)).encode()
            except (ValueError, RecursionError) as err:
                raise A2aError("upstream_error", "the agent card is not JSON") from err

        return await asyncio.to_thread(encoded)


def _operation(method: str, tail: str) -> str | None:
    """The A2A operation of a request, or ``None`` for each other request."""
    if method == "GET" and tail == CARD_PATH:
        return "card"
    if method == "POST" and tail == "message:send":
        return "send"
    if method == "POST" and tail == "message:stream":
        return "stream"
    found = _TASK.match(tail)
    # ``.`` and ``..`` are no task IDs: a URL library would make another path
    # of them.
    if found is not None and found.group(1) not in {".", ".."}:
        if found.group(2) is None and method == "GET":
            return "get"
        if found.group(2) is not None and method == "POST":
            return "cancel"
    return None


async def _read_json(request: web.Request) -> Any:
    """The JSON body of a send or a stream, by the body rules of the channel
    (``bodies.read_json``): the ``Hold`` of the request counts its bytes, a
    body has at most 4 MiB and 100,000 values, a large body parses off the
    event loop, and a body that stops for 30 s ends. Each refusal has the A2A
    error shape."""
    try:
        return await bodies.read_json(request)
    except bodies.BodyError as err:
        raise A2aError(err.code, err.message) from err


def _tapped(tap: Tap, status: int, headers: Mapping[str, str], data: bytes) -> None:
    """Record an answer that the app read in full and unpacked."""
    kept = {k: v for k, v in headers.items() if k.lower() == "content-type"}
    tap.start(status, {k.title(): v for k, v in kept.items()})
    tap.add(data)
    tap.end()


def _dumps(value: Any) -> bytes:
    return json.dumps(value).encode()


def _json(body: Any) -> web.Response:
    response = json_response(body)
    response.content_type = MEDIA_TYPE
    return response


type AgentOf = Callable[[web.Request], str]
type ErrorResponse = Callable[..., web.Response]


class A2aRoutes:
    """``/agents``, ``/agents/<id>`` and ``/a2a/<agent>/...`` of the channel."""

    def __init__(self, a2a: A2a, error: ErrorResponse, agent_of: AgentOf) -> None:
        self._a2a = a2a
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        app.router.add_get("/agents", self._agents)
        app.router.add_get("/agents/{id}", self._one)
        app.router.add_get("/a2a/{agent}/{tail:.*}", self._call)
        app.router.add_post("/a2a/{agent}/{tail:.*}", self._call)
        app.router.add_route("*", "/a2a/{agent}/{tail:.*}", self._call)
        app.router.add_route("*", "/a2a{tail:.*}", self._other)

    async def _agents(self, request: web.Request) -> web.Response:
        found = await self._a2a.peers(self._agent_of(request))
        return json_response({"agents": found})

    async def _one(self, request: web.Request) -> web.Response:
        found = await self._a2a.peer(self._agent_of(request), request.match_info["id"])
        if found is None:
            return self._error("not_found", "no agent with this ID in peers.send_to")
        return json_response(found)

    async def _call(self, request: web.Request) -> web.StreamResponse:
        return await self._a2a.call(
            request,
            self._agent_of(request),
            request.match_info["agent"],
            request.match_info["tail"],
        )

    async def _other(self, request: web.Request) -> web.Response:
        return a2a_error("not_supported", f"{request.path} names no agent")
