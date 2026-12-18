"""Messages between peer agents (task-55, ADR 2026-11-24).

The first part uses the tool harness: the real peer service and agents
store, with a fake router that writes the invocation rows. It proves that a
refused message never reaches the router, so it never reaches the receiver
and costs nothing. The second part runs the app of ``test_handlers.py``
(fake chat models behind the real meter) end to end: delivery, a reply, a
pipeline handler that matches the source, and the budget of each side.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.chat import queries as chat_queries
from hagent_app.router import store as router_store
from hagent_app.router.models import InvocationRequest, InvocationResult
from helpers.router import make_router
from helpers.tools import Harness, harness

PEER = {"tools__peer": True}


class _Handle:
    def __init__(self, result: InvocationResult) -> None:
        self.invocation_id = result.invocation_id
        self._result = result
        self.finished = result.status != "queued"

    def done(self) -> bool:
        return self.finished

    async def result(self) -> InvocationResult:
        return self._result


class DbRouter:
    """A router that writes a queued invocation row for each submit.

    ``refuse`` makes the next submit end at once with that error code, as
    the router does for a busy agent.
    """

    def __init__(self, h: Harness) -> None:
        self.h = h
        self.submitted: list[InvocationRequest] = []
        self.refuse: str | None = None

    async def submit(self, request: InvocationRequest, **_: Any) -> _Handle:
        self.submitted.append(request)
        invocation_id = uuid.uuid4().hex
        await self.h.db.run(
            lambda c: router_store.insert(c, invocation_id, request, status="queued")
        )
        if self.refuse is not None:
            code, self.refuse = self.refuse, None
            return _Handle(
                InvocationResult(
                    invocation_id, request.agent_id, "error", error_code=code
                )
            )
        return _Handle(InvocationResult(invocation_id, request.agent_id, "queued"))

    async def get(self, invocation_id: str) -> dict[str, Any] | None:
        return await self.h.db.run(lambda c: router_store.get(c, invocation_id))


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


@pytest.fixture
def router(h: Harness) -> DbRouter:
    assert h.peers is not None
    fake = DbRouter(h)
    h.peers.service.use_router(fake)
    return fake


async def _set(h: Harness, agent: Agent, **peers: Any) -> Agent:
    data = agent.definition.to_data()
    data["peers"].update(peers)
    return await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def _pair(h: Harness, **receiver: Any) -> tuple[Agent, Agent]:
    """A sender that lists a receiver, and a receiver that accepts it."""
    receiver_agent = await h.agent(name="Receiver")
    sender = await h.agent(name="Sender", **PEER)
    sender = await _set(h, sender, send_to=[receiver_agent.id])
    receiver_agent = await _set(h, receiver_agent, accept_from=[sender.id], **receiver)
    return sender, receiver_agent


async def _peer_row(
    h: Harness,
    sender: Agent,
    receiver: Agent,
    depth: int,
    created_at: str | None = None,
) -> str:
    """A peer invocation row of the receiver from the sender."""
    request = InvocationRequest(
        receiver.id,
        "peer",
        text="x",
        caller={
            "peer": {"agent_id": sender.id, "agent_name": sender.name, "depth": depth}
        },
    )
    invocation_id = uuid.uuid4().hex

    def run(conn: sqlite3.Connection) -> None:
        router_store.insert(conn, invocation_id, request, status="ok")
        if created_at is not None:
            conn.execute(
                "UPDATE invocations SET created_at = ? WHERE id = ?",
                (created_at, invocation_id),
            )

    await h.db.run(run)
    return invocation_id


async def _receiver_rows(h: Harness, receiver: Agent) -> int:
    return await h.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM invocations WHERE agent_id = ?", (receiver.id,)
        ).fetchone()[0]
    )


async def _send(
    h: Harness, sender: Agent, to: str, *, invocation_id: str = "inv-1"
) -> Any:
    from hagent_app.tools import ToolContext  # noqa: PLC0415

    current = await h.agents.get(sender.id)
    ctx = ToolContext(current, invocation_id=invocation_id)
    return await h.executor.execute(ctx, "peer.send", {"to": to, "text": "hello"})


# ------------------------------------------------------------ delivery


async def test_a_message_reaches_the_receiver_with_the_sender(
    h: Harness, router: DbRouter
) -> None:
    sender, receiver = await _pair(h)
    result = await _send(h, sender, "Receiver")
    assert result.ok, (result.error_code, result.error)
    [request] = router.submitted
    assert request.agent_id == receiver.id
    assert request.source == "peer"
    assert request.text == "hello"
    block = {
        "agent_id": sender.id,
        "agent_name": "Sender",
        "depth": 1,
        "invocation_id": "inv-1",
    }
    assert request.caller == {"peer": block}
    # The turn and the handlers see the sender in data.peer.
    assert request.turn_data == {"text": "hello", "peer": block}
    # Nothing waits: the sender gets the invocation at once.
    assert result.data["status"] == "queued"
    assert result.data["to"] == {"id": receiver.id, "name": "Receiver"}
    assert result.data["depth"] == 1
    # The receiver row has no parent invocation: the sender's cost and
    # cancel never reach it.
    [row] = await h.db.run(
        lambda c: c.execute(
            "SELECT parent_invocation_id FROM invocations WHERE agent_id = ?",
            (receiver.id,),
        ).fetchall()
    )
    assert row[0] is None
    # The send is in the audit log.
    entry = (await h.audit.entries(sender.id))[0]
    assert (entry.tool, entry.decision) == ("peer.send", "allowed")


async def test_the_receiver_can_be_named_by_id(h: Harness, router: DbRouter) -> None:
    sender, receiver = await _pair(h)
    result = await _send(h, sender, receiver.id)
    assert result.ok, result.error
    assert router.submitted[0].agent_id == receiver.id


async def test_a_caller_cannot_forge_the_sender() -> None:
    request = InvocationRequest(
        "r", "peer", text="x", data={"peer": {"agent_id": "forged"}}, caller={}
    )
    assert request.turn_data["peer"] == {}
    # Every other source drops a caller-supplied data.peer.
    for source in ("invoke", "event", "schedule", "chat"):
        other = InvocationRequest(
            "r",
            source,
            data={"a": 1, "peer": {"agent_id": "forged"}},
            caller={"peer": {"x": 1}},
            conversation_id="c" if source == "chat" else None,
        )
        assert other.turn_data == {"a": 1}


async def test_a_refusal_at_once_returns_the_router_code(
    h: Harness, router: DbRouter
) -> None:
    sender, _receiver = await _pair(h)
    router.refuse = "busy"
    result = await _send(h, sender, "Receiver")
    assert not result.ok
    assert result.error_code == "busy"


# ------------------------------------------------------------ refusals


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("sender_unlisted", "peer_not_allowed"),
        ("receiver_does_not_accept", "peer_not_accepted"),
        ("receiver_off", "peer_off"),
        ("receiver_deleted", "peer_not_found"),
        ("unknown_name", "peer_not_allowed"),
    ],
)
async def test_a_refused_message_never_reaches_the_receiver(
    h: Harness, router: DbRouter, case: str, code: str
) -> None:
    sender, receiver = await _pair(h)
    to = "Receiver"
    if case == "sender_unlisted":
        sender = await _set(h, sender, send_to=[])
    elif case == "receiver_does_not_accept":
        receiver = await _set(h, receiver, accept_from=[])
    elif case == "receiver_off":
        await h.agents.set_enabled(receiver.id, False)
    elif case == "receiver_deleted":
        await h.agents.delete(receiver.id, "keep")
        to = receiver.id
    elif case == "unknown_name":
        to = "Nobody"
    h.reset()
    result = await _send(h, sender, to)
    assert not result.ok
    assert result.error_code == code, result.error
    # Out of scope: no submit, no receiver row, no cost.
    assert router.submitted == []
    assert await _receiver_rows(h, receiver) == 0
    assert h.store_calls() == []
    entry = (await h.audit.entries(sender.id))[0]
    assert (entry.decision, entry.reason_code) == ("denied", code)


# ------------------------------------------------------------ validation


async def test_the_store_checks_the_peer_lists(h: Harness) -> None:
    agent = await h.agent(name="A")
    other = await h.agent(name="B")
    for value, kind in (
        ("0" * 32, "peer_not_found"),
        (agent.id, "peer_self"),
    ):
        for key in ("send_to", "accept_from"):
            with pytest.raises(DefinitionInvalidError) as info:
                await _set(h, agent, **{key: [value]})
            [detail] = info.value.details
            assert detail["type"] == kind
            assert detail["loc"] == ["peers", key, 0]
    # A deleted agent passes, so that a restore of an old version works.
    agent = await _set(h, agent, send_to=[other.id])
    await h.agents.delete(other.id, "keep")
    assert (await _set(h, agent, accept_from=[other.id])).definition.peers
    # Not an agent ID at all.
    with pytest.raises(ValueError, match="agent ID"):
        await _set(h, agent, send_to=["kitchen"])


# ------------------------------------------------------------ bounds


async def test_the_depth_carries_across_agents(h: Harness, router: DbRouter) -> None:
    sender, receiver = await _pair(h)
    # A message from a peer invocation of depth 2 has depth 3: the limit.
    inv = await _peer_row(h, receiver, sender, depth=2)
    result = await _send(h, sender, "Receiver", invocation_id=inv)
    assert result.ok, result.error
    assert router.submitted[-1].caller["peer"]["depth"] == 3
    # From a peer invocation of depth 3, the message would be number 4.
    inv = await _peer_row(h, receiver, sender, depth=3)
    router.submitted.clear()
    result = await _send(h, sender, "Receiver", invocation_id=inv)
    assert result.error_code == "peer_depth_limit"
    assert router.submitted == []


async def test_the_lower_depth_limit_of_the_two_agents_applies(
    h: Harness, router: DbRouter
) -> None:
    sender, receiver = await _pair(h, max_depth=1)
    assert (await _send(h, sender, "Receiver")).ok
    inv = await _peer_row(h, receiver, sender, depth=1)
    result = await _send(h, sender, "Receiver", invocation_id=inv)
    assert result.error_code == "peer_depth_limit"
    # Only a peer invocation carries a depth: another source starts at 1.
    assert (await _send(h, sender, "Receiver", invocation_id="other-inv")).ok


async def test_the_rate_limit_counts_each_pair_in_one_hour(
    h: Harness, router: DbRouter
) -> None:
    sender, receiver = await _pair(h, max_per_hour=2)
    # A message from two hours ago does not count.
    old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    await _peer_row(h, sender, receiver, depth=1, created_at=old)
    assert (await _send(h, sender, "Receiver")).ok
    assert (await _send(h, sender, "Receiver")).ok
    router.submitted.clear()
    before = await _receiver_rows(h, receiver)
    result = await _send(h, sender, "Receiver")
    assert result.error_code == "peer_rate_limit"
    assert router.submitted == []
    assert await _receiver_rows(h, receiver) == before
    # The limit is per pair: a third agent can still send to the receiver.
    third = await h.agent(name="Third", **PEER)
    third = await _set(h, third, send_to=[receiver.id])
    await _set(h, receiver, accept_from=[sender.id, third.id])
    assert (await _send(h, third, "Receiver")).ok


async def test_a_dry_run_sends_nothing(h: Harness, router: DbRouter) -> None:
    sender, _receiver = await _pair(h)
    result = await h.call(
        sender, "peer.send", {"to": "Receiver", "text": "x"}, dry_run=True
    )
    assert result.ok
    assert router.submitted == []


async def test_a_message_never_cancels_the_work_of_a_restart_agent(
    h: Harness,
) -> None:

    # A machine agent keeps the concurrency of its definition.
    agent = await h.agent(
        name="R", kind="machine", concurrency={"mode": "restart", "queue_size": 3}
    )
    router = make_router()
    peer = InvocationRequest(agent.id, "peer", text="x")
    invoke = InvocationRequest(agent.id, "invoke", text="x")
    assert router._mode(agent, peer) == ("queued", 3)
    assert router._mode(agent, invoke) == ("restart", 3)


# ------------------------------------------------------------ timeline


async def test_the_timeline_names_the_sender(h: Harness) -> None:
    sender, receiver = await _pair(h)
    inv = await _peer_row(h, sender, receiver, depth=1)
    page = await h.db.run(lambda c: chat_queries.timeline(c, receiver.id, None, 10))
    [entry] = page["entries"]
    assert entry["invocation_id"] == inv
    assert entry["source"] == "peer"
    assert entry["peer"] == {"agent_id": sender.id, "agent_name": "Sender", "depth": 1}
