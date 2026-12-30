"""Messages between peer agents (task-55, ADR 2026-11-24).

A **peer** is another top-level agent: not a sub-agent, and not the agent
itself. A **message** is a short text from a sender agent to a receiver
agent. It starts a new invocation of the receiver with the source ``peer``.
Nothing waits: the sender gets the invocation ID at once, and the receiver
can answer with a message of its own.

The service is the one path of the ``peer`` tools. Each method takes the
sender from the invocation, never from model arguments. A message goes out
only when every check passes, in this order:

1. The current core of the sender lists the receiver in ``peers.send_to``
   (``peer_not_allowed``). The sender is a live top-level agent
   (``peer_not_found``, ``peer_sub_agent``) that is on (``peer_off``), and
   its current core turns on the peer group (``tool_off``).
2. The receiver is a live agent (``peer_not_found``) and is on
   (``peer_off``).
3. The current core of the receiver lists the sender in
   ``peers.accept_from`` (``peer_not_accepted``).
4. The **depth** of the message is at most the lower ``peers.max_depth`` of
   the two agents (``peer_depth_limit``). A message from an invocation of
   another source has depth 1. A message from a peer invocation has the
   depth of that invocation plus 1.
5. The sender sent fewer than the lower ``peers.max_per_hour`` of the two
   agents to this receiver in the last hour (``peer_rate_limit``). The
   count reads the invocation rows, so it holds across a restart.

A refused message submits nothing, so it costs nothing. The router runs
the link rule (``peers/rules.py``) again when a queued message starts. The receiver runs
its invocation alone: the row has no parent invocation, and no guard of the
sender applies. So the receiver pays from its own budget, under its own
guardrails, and a cancel of the sender never cancels it.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.peers.rules import link_refusal, sender_refusal
from hagent_app.router.models import (
    PEER_KEY,
    PEER_SOURCE,
    InvocationRequest,
    InvocationResult,
)
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.agents.service import AgentReader
    from hagent_app.storage import Database

RATE_WINDOW = timedelta(hours=1)


class PeerError(StoreError):
    """A peer message was refused. ``code`` is stable.

    It is a ``StoreError``, so the tool executor returns the code to the
    model.
    """


class Handle(Protocol):
    """A submitted invocation (``router.InvocationHandle``)."""

    invocation_id: str

    def done(self) -> bool: ...

    async def result(self) -> InvocationResult: ...


class RouterLike(Protocol):
    """What the service needs from the router."""

    async def submit(self, request: InvocationRequest) -> Handle: ...

    async def get(self, invocation_id: str) -> dict[str, Any] | None: ...


@dataclass(frozen=True, slots=True)
class Delivery:
    """A message that passed every check: the receiver and the depth."""

    sender: Agent
    receiver: Agent
    depth: int


def sent_in_window(
    conn: sqlite3.Connection, sender_id: str, receiver_id: str, since: str
) -> int:
    """The peer messages of the router and the room mentions from the sender to
    the receiver since ``since``.

    Every row counts, also a message that the receiver refused at once
    (busy, queue full): the limit is on what the sender sends. A row that
    was cancelled before it started does not count (task-55 review L2).
    The mentions of a room count too (TASK-268.2): each one wakes the receiver.
    """
    mentions = conn.execute(
        "SELECT COUNT(*) FROM room_mentions WHERE agent_id = ? AND at >= ?"
        " AND sender_id = ? AND counted = 1",
        (receiver_id, since, sender_id),
    ).fetchone()
    row = conn.execute(
        "SELECT COUNT(*) FROM invocations"
        " WHERE agent_id = ? AND source = ? AND created_at >= ?"
        " AND NOT (status = 'cancelled' AND started_at IS NULL)"
        " AND json_extract(request, '$.caller.peer.agent_id') = ?",
        (receiver_id, PEER_SOURCE, since, sender_id),
    ).fetchone()
    removed = conn.execute(
        "SELECT COUNT(*) FROM room_rate_history WHERE sender=? AND"
        " recipient=? AND at>=?",
        (sender_id, receiver_id, since),
    ).fetchone()
    return int(row[0]) + int(mentions[0]) + int(removed[0])


def forwarded_in_window(
    conn: sqlite3.Connection, sender_id: str, receiver_id: str, since: str
) -> int:
    """The A2A sends from the sender that the channel forwarded to an ``a2a``
    port of the receiver since ``since``."""
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_port_calls WHERE kind = 'a2a'"
        " AND sender_id = ? AND agent_id = ? AND at >= ? AND counted = 1",
        (sender_id, receiver_id, since),
    ).fetchone()
    return int(row[0])


def pair_count(
    conn: sqlite3.Connection, sender_id: str, receiver_id: str, since: str
) -> int:
    """The messages that count for the hourly limit of the pair, on each path:
    peer messages, mentions in rooms and forwarded A2A sends."""
    return sent_in_window(conn, sender_id, receiver_id, since) + forwarded_in_window(
        conn, sender_id, receiver_id, since
    )


def peer_block(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """The sender block of a peer invocation row, or ``None``."""
    if row is None or row.get("source") != PEER_SOURCE:
        return None
    request = row.get("request")
    if isinstance(request, str):
        request = json.loads(request)
    if not isinstance(request, dict):
        return None
    block = (request.get("caller") or {}).get(PEER_KEY)
    return block if isinstance(block, dict) else None


class PeerService:
    """Checks and sends the messages between peer agents."""

    def __init__(self) -> None:
        self._db: Database | None = None
        # A reader only: the peer tools never reach a definition writer.
        self._agents: AgentReader | None = None
        # Private: the peer tools reach the router only through ``send``
        # (task-55 review L5). ``use_router`` sets it at start.
        self._submitter: RouterLike | None = None
        # One lock over the rate count and the submit, so that two turns
        # that send at the same time cannot both pass the limit. The app gives
        # it to A2A and to the rooms too: they share the limit.
        self.lock = asyncio.Lock()

    def bind(self, db: Database, agents: AgentReader) -> None:
        """Bind the database and the agent reader (at start)."""
        self._db = db
        self._agents = agents

    def use_router(self, router: RouterLike | None) -> None:
        """Set the router that ``send`` submits to."""
        self._submitter = router

    def unbind(self) -> None:
        """Drop the bindings (at stop)."""
        self._db = None
        self._agents = None

    def _reader(self) -> AgentReader:
        if self._agents is None:
            raise PeerError("unavailable", "peer messages are not available yet")
        return self._agents

    def _database(self) -> Database:
        if self._db is None:
            raise PeerError("unavailable", "peer messages are not available yet")
        return self._db

    def _router(self) -> RouterLike:
        if self._submitter is None:
            raise PeerError("unavailable", "the router is not running")
        return self._submitter

    # ------------------------------------------------------------ reads

    async def _live(self, agent_id: str) -> Agent | None:
        return await self._reader().get(agent_id)

    async def _sender(self, sender: Agent) -> Agent:
        """The current state of the sender: a live top-level agent that is
        on, and whose current core turns on the peer group (task-55 review
        L3: the user can stop a running turn with either)."""
        current = await self._live(sender.id)
        refusal = sender_refusal(current)
        if refusal is not None:
            raise PeerError(*refusal)
        assert current is not None  # noqa: S101 - sender_refusal checks it
        return current

    async def list_peers(self, sender: Agent) -> dict[str, Any]:
        """The peers of the sender, from its current core.

        ``send_to`` lists each allowed receiver with its name and whether
        a message can reach it now (``ok``, ``not_found``, ``off`` or
        ``not_accepted``). ``accept_from`` lists the agents that the
        sender accepts messages from.
        """
        current = await self._sender(sender)
        send_to: list[dict[str, Any]] = []
        for peer_id in current.definition.peers.send_to:
            peer = await self._live(peer_id)
            if peer is None:
                send_to.append({"id": peer_id, "name": None, "status": "not_found"})
                continue
            status = "ok"
            if not peer.enabled:
                status = "off"
            elif current.id not in peer.definition.peers.accept_from:
                status = "not_accepted"
            send_to.append({"id": peer.id, "name": peer.name, "status": status})
        accept_from: list[dict[str, Any]] = []
        for peer_id in current.definition.peers.accept_from:
            peer = await self._live(peer_id)
            accept_from.append(
                {"id": peer_id, "name": None if peer is None else peer.name}
            )
        peers = current.definition.peers
        return {
            "send_to": send_to,
            "accept_from": accept_from,
            "max_depth": peers.max_depth,
            "max_per_hour": peers.max_per_hour,
        }

    async def _resolve(self, sender: Agent, ref: str) -> Agent:
        """The receiver that ``ref`` (an ID or a name) names in ``send_to``."""
        listed = sender.definition.peers.send_to
        if ref in listed:
            peer = await self._live(ref)
            if peer is None:
                raise PeerError("peer_not_found", f"the agent {ref!r} no longer exists")
            return peer
        for peer_id in listed:
            peer = await self._live(peer_id)
            if peer is not None and peer.name == ref:
                return peer
        raise PeerError(
            "peer_not_allowed",
            f"{ref!r} is not in peers.send_to of your core; the user must add it",
        )

    async def _depth(self, invocation_id: str | None) -> int:
        """The depth of the current invocation: 0 unless it is a peer message."""
        if invocation_id is None:
            return 0
        row = await self._router().get(invocation_id)
        block = peer_block(row)
        if block is None:
            return 0
        depth = block.get("depth")
        return depth if isinstance(depth, int) and depth > 0 else 0

    async def check(
        self, sender: Agent, ref: str, invocation_id: str | None
    ) -> Delivery:
        """Run every check for one message. Raise ``PeerError``. Send nothing."""
        current = await self._sender(sender)
        receiver = await self._resolve(current, ref)
        refusal = link_refusal(current, receiver)
        if refusal is not None:
            raise PeerError(*refusal)
        depth = await self._depth(invocation_id) + 1
        limit = min(
            current.definition.peers.max_depth, receiver.definition.peers.max_depth
        )
        if depth > limit:
            raise PeerError(
                "peer_depth_limit",
                f"this message would be message {depth} of one chain; the "
                f"limit is {limit} (peers.max_depth). Do not answer it with a "
                "message",
            )
        per_hour = min(
            current.definition.peers.max_per_hour,
            receiver.definition.peers.max_per_hour,
        )
        since = (datetime.now(UTC) - RATE_WINDOW).isoformat()
        sent = await self._database().run(
            lambda c: pair_count(c, current.id, receiver.id, since)
        )
        if sent >= per_hour:
            raise PeerError(
                "peer_rate_limit",
                f"you sent {sent} messages to {receiver.name!r} in the last "
                f"hour; the limit is {per_hour} (peers.max_per_hour)",
            )
        return Delivery(current, receiver, depth)

    # ------------------------------------------------------------ send

    async def send(
        self, sender: Agent, ref: str, text: str, invocation_id: str | None
    ) -> dict[str, Any]:
        """Check and send one message. Return at once; never wait for an answer.

        The result names the receiver and its invocation. When the router
        refuses the invocation at once (``busy``, ``queue_full``), raise
        ``PeerError`` with its code.
        """
        async with self.lock:
            delivery = await self.check(sender, ref, invocation_id)
            block: dict[str, Any] = {
                "agent_id": delivery.sender.id,
                "agent_name": delivery.sender.name,
                "depth": delivery.depth,
            }
            if invocation_id is not None:
                block["invocation_id"] = invocation_id
            request = InvocationRequest(
                delivery.receiver.id,
                PEER_SOURCE,
                text=text,
                caller={PEER_KEY: block},
            )
            handle = await self._router().submit(request)
        status = "queued"
        if handle.done():
            result = await handle.result()
            if result.status in {"error", "cancelled"} and result.path is None:
                raise PeerError(
                    result.error_code or "peer_refused",
                    f"the agent {delivery.receiver.name!r} did not take the "
                    f"message: {result.error or result.error_code}",
                )
            status = result.status
        return {
            "invocation_id": handle.invocation_id,
            "to": {"id": delivery.receiver.id, "name": delivery.receiver.name},
            "depth": delivery.depth,
            "status": status,
        }
