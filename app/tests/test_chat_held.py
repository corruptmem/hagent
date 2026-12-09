"""Tests of chat messages that the budget holds (TASK-151).

The router sends the chat messages of an agent one at a time. A message
that the budget holds in the pending wake must not block the later
messages: a flagged message starts an operator turn, and the held messages
keep their order.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.chat import queries
from hagent_app.chat.api import ChatApi
from hagent_app.code import wake_store
from hagent_app.code.waker import BUDGET_HELD, PROVIDER_HELD, TurnOutcome
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import OperatorTurn
from hagent_app.router import store as router_store
from hagent_app.router.component import RouterComponent
from hagent_app.router.config import RouterConfig
from hagent_app.router.models import InvocationRequest
from hagent_app.storage import Database
from helpers.wait import wait_until
from test_code_chat import ChatCode, _chat_request, _ctx
from test_code_wakes import Env, _make_env
from test_operator_turns import _bind, _spend


@pytest.fixture
async def henv(tmp_path: Path) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    built = _make_env(db, tmp_path)
    await built.waker.load()
    yield built
    await built.waker.close()
    await db.close()


@dataclass
class _Pending:
    env: Env

    def pending(self, ident: str) -> dict[str, Any] | None:
        return self.env.waker.chat_state(ident)

    async def blocking_budget(
        self, _agent_id: str, _ident: str, _cache: object = None
    ) -> None:
        return None


async def _statuses(env: Env, agent_id: str) -> dict[str, str]:
    """The status of each chat message as the chat API shows it."""
    page = await env.db.run(lambda c: queries.timeline(c, agent_id, None, 20))
    entries: list[dict[str, Any]] = page["entries"]
    await ChatApi(_Pending(env))._code_states(agent_id, entries)  # type: ignore[arg-type]
    return {e["invocation_id"]: e["status"] for e in entries}


async def _leave_running(env: Env, agent: Agent, ident: str) -> None:
    """An unflagged chat message from before the upgrade: its router row
    runs, and its message waits in the pending wake."""
    request = _chat_request(agent, "from before the upgrade")

    def leave(conn: Any) -> None:
        router_store.insert(conn, ident, request, status="queued")
        router_store.mark_running(conn, ident, agent.version)
        row = wake_store.load(conn, agent.id)
        row.wake.add_chat({"invocation_id": ident, "text": "from before the upgrade"})
        wake_store.save(conn, agent.id, row, "2026-12-04T08:00:00+00:00")

    await env.db.run(leave)


async def _ended(env: Env, ident: str) -> bool:
    """Wait up to 5 s for the router row ``ident`` to end ``ok``."""
    for _ in range(500):
        row = await env.db.run(lambda c: router_store.get(c, ident))
        if row is not None and row["status"] == "ok":
            return True
        await asyncio.sleep(0.01)
    return False


def _flagged(agent: Agent, text: str) -> InvocationRequest:
    """A chat message from the chat route: it has the operator flag."""
    return InvocationRequest(
        agent.id,
        queries.CHAT_SOURCE,
        text=text,
        conversation_id=queries.CHAT_CONVERSATION,
        caller={"chat": True},
        operator=True,
    )


async def test_a_held_message_does_not_block_a_flagged_message(henv: Env) -> None:
    """AC1 to AC4, the live case: an unflagged message from before the
    upgrade stays running at the router after a restart, and the budget of
    the agent is spent. A later flagged message starts an operator turn.
    The held messages run in their order when the budget is free."""
    env = henv
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    old = "a" * 32
    await _leave_running(env, agent, old)
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = ChatCode(env.waker)
    await router.start(_ctx(env.db, env.base))
    try:
        await wait_until(lambda: env.waker.chat_state(old) is not None)
        later = await router.submit(_chat_request(agent, "no flag either"))
        await wait_until(lambda: env.waker.chat_state(later.invocation_id) is not None)
        flagged = await router.submit(_flagged(agent, "a person asks"))
        result = await asyncio.wait_for(flagged.result(), 5)
        assert (result.status, result.path) == ("ok", "conversation")
        await env.waker.idle()
        # AC1: one operator turn with only the flagged message.
        [(_, wake, _)] = starter.turns
        assert [m["invocation_id"] for m in wake.chat] == [flagged.invocation_id]
        assert starter.operators == [OperatorTurn(agent.id)]
        # AC3: the held messages show as waiting for the budget.
        for ident in (old, later.invocation_id):
            state = env.waker.chat_state(ident)
            assert state is not None
            assert (state["state"], state["reason"]) == ("pending", BUDGET_HELD)
        statuses = await _statuses(env, agent.id)
        assert statuses[old] == "pending"
        assert statuses[later.invocation_id] == "pending"
        assert statuses[flagged.invocation_id] == "ok"
        pending = await env.pending(agent)
        assert [m["invocation_id"] for m in pending.chat] == [
            old,
            later.invocation_id,
        ]
        # AC2: the budget is free again. The held messages run in one turn,
        # in their order.
        meter.set_agent_budgets({agent.id: 5.0})
        starter.outcome = TurnOutcome(reply="now I can answer both")
        [(_, wake, _)] = await env.turn()
        assert [m["invocation_id"] for m in wake.chat] == [old, later.invocation_id]
        assert starter.operators[-1] is None
        later_result = await asyncio.wait_for(later.result(), 5)
        assert later_result.result == "now I can answer both"
        assert await _ended(env, old)
    finally:
        await router.stop()


async def test_an_unflagged_message_during_an_operator_turn_waits_for_budget(
    henv: Env,
) -> None:
    """AC3: an operator turn takes flagged messages only. An unflagged
    message that arrives during it waits for the budget, and its hold
    callback runs once."""
    env = henv
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    starter.gate = asyncio.Event()
    await env.waker.send_chat(agent.id, "inv-1", "flagged", operator=True)
    await wait_until(lambda: bool(starter.turns))
    held: list[str] = []
    await env.waker.send_chat(
        agent.id, "inv-2", "no flag", on_held=lambda: held.append("inv-2")
    )
    state = env.waker.chat_state("inv-2")
    assert state is not None
    assert (state["state"], state["reason"]) == ("pending", BUDGET_HELD)
    assert held == ["inv-2"]
    starter.gate.set()
    await env.waker.idle()
    assert len(starter.turns) == 1
    assert held == ["inv-2"]


async def test_a_turn_that_the_budget_stops_frees_the_chat_queue(henv: Env) -> None:
    """A message that runs when the budget stops its turn goes back to the
    pending wake as held, and its hold callback runs."""
    env = henv
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(ok=False, error="spent", held=True)
    held: list[str] = []
    await env.waker.send_chat(
        agent.id, "inv-1", "hello", on_held=lambda: held.append("inv-1")
    )
    await env.waker.idle()
    assert held == ["inv-1"]
    state = env.waker.chat_state("inv-1")
    assert state is not None
    assert (state["state"], state["reason"]) == ("pending", BUDGET_HELD)


async def test_a_turn_that_the_provider_stops_frees_the_chat_queue(henv: Env) -> None:
    """TASK-169: a provider stop holds the message as a budget stop does,
    so its hold callback runs and the router frees the chat queue."""
    env = henv
    agent = await env.agent()
    env.starter.outcome = TurnOutcome(
        ok=False, error="ModelQuotaExceededError: spend limit", unavailable=True
    )
    held: list[str] = []
    await env.waker.send_chat(
        agent.id, "inv-1", "hello", on_held=lambda: held.append("inv-1")
    )
    await env.waker.idle()
    assert held == ["inv-1"]
    state = env.waker.chat_state("inv-1")
    assert state is not None
    assert (state["state"], state["reason"]) == ("pending", PROVIDER_HELD)


async def test_a_free_budget_keeps_one_chat_message_at_a_time(henv: Env) -> None:
    """With the budget free, the router still sends the next chat message
    only after the reply to the one before."""
    env = henv
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = ChatCode(env.waker)
    await router.start(_ctx(env.db, env.base))
    try:
        first = await router.submit(_chat_request(agent, "one"))
        second = await router.submit(_chat_request(agent, "two"))
        await wait_until(lambda: bool(env.starter.turns))
        # The router keeps the second message in its queue: only ``_pump``
        # sends it, and only after the first one ends.
        assert _waiting(router, agent) == [second.invocation_id]
        assert env.waker.chat_state(second.invocation_id) is None
        env.starter.gate.set()
        await asyncio.wait_for(first.result(), 5)
        await asyncio.wait_for(second.result(), 5)
    finally:
        await router.stop()
    assert [[m["invocation_id"] for m in w.chat] for _, w, _ in env.starter.turns] == [
        [first.invocation_id],
        [second.invocation_id],
    ]


def _waiting(router: RouterComponent, agent: Agent) -> list[str]:
    """The IDs of the chat messages that wait in the router chat queue of
    ``agent``. A message in this queue has not reached the waker."""
    key = _chat_request(agent, "").queue_key
    lane = router._lanes.get(key)
    return [] if lane is None else [j.id for j in lane.waiting]


async def _held(env: Env, ident: str) -> None:
    """Wait until the budget holds the chat message ``ident``. The hold
    callback runs when the reason is set, so the router lane is free."""

    def held() -> bool:
        state = env.waker.chat_state(ident)
        return state is not None and state["reason"] == BUDGET_HELD

    await wait_until(held)


async def test_held_messages_still_count_toward_the_chat_queue(henv: Env) -> None:
    """The pending wake keeps a bounded number of chat messages, so a held
    message still takes a place in the chat queue. With the installation
    budget spent, the message after a full queue gets ``queue_full``."""
    env = henv
    agent = await env.agent()

    async def spent(_agent_id: str) -> Decimal | None:
        return Decimal(0)

    env.waker.parts.budget_left = spent
    env.waker.parts.operator_left = spent
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = ChatCode(env.waker)
    await router.start(_ctx(env.db, env.base))
    size = RouterConfig().assist_queue_size
    try:
        handles = []
        for n in range(size):
            handles.append(await router.submit(_flagged(agent, f"message {n}")))
            await _held(env, handles[-1].invocation_id)
        refused = await router.submit(_flagged(agent, "one too many"))
        result = await asyncio.wait_for(refused.result(), 5)
        assert (result.status, result.error_code) == ("error", "queue_full")
        assert env.starter.turns == []
        pending = await env.pending(agent)
        assert len(pending.chat) == size
        assert all(not h.done() for h in handles)
    finally:
        await router.stop()


async def test_a_budget_stop_marks_a_waiting_message_as_held(henv: Env) -> None:
    """A message that waits for a running turn gets the budget reason when
    the budget stops that turn."""
    env = henv
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    env.starter.outcome = TurnOutcome(ok=False, error="spent", held=True)
    await env.waker.chat(agent.id, {"invocation_id": "inv-0", "text": "first"})
    await wait_until(lambda: bool(env.starter.turns))
    held: list[str] = []
    await env.waker.send_chat(
        agent.id, "inv-1", "hello", on_held=lambda: held.append("inv-1")
    )
    assert held == []
    env.starter.gate.set()
    await env.waker.idle()
    assert held == ["inv-1"]
    state = env.waker.chat_state("inv-1")
    assert state is not None
    assert (state["state"], state["reason"]) == ("pending", BUDGET_HELD)


async def test_a_turn_that_takes_a_held_message_holds_the_chat_queue(
    henv: Env,
) -> None:
    """Review S1: a held message holds the router chat queue again when a
    turn takes it. So the next message waits in the router and cannot join
    that turn before its next model request (``deliver``)."""
    env = henv
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = ChatCode(env.waker)
    await router.start(_ctx(env.db, env.base))
    try:
        a = await router.submit(_chat_request(agent, "A"))
        await _held(env, a.invocation_id)
        meter.set_agent_budgets({agent.id: 5.0})
        starter.gate = asyncio.Event()
        await env.waker.tick()
        await wait_until(lambda: bool(starter.turns))
        [(_, _, turn_id)] = starter.turns
        c = await router.submit(_chat_request(agent, "C"))
        assert _waiting(router, agent) == [c.invocation_id]
        assert env.waker.chat_state(c.invocation_id) is None
        # The real runner calls ``deliver`` before each model request.
        assert await env.waker.deliver(agent.id, turn_id) is None
        starter.gate.set()
        await asyncio.wait_for(a.result(), 5)
        await asyncio.wait_for(c.result(), 5)
    finally:
        await router.stop()
    assert [[m["invocation_id"] for m in w.chat] for _, w, _ in starter.turns] == [
        [a.invocation_id],
        [c.invocation_id],
    ]


async def test_a_budget_stop_after_a_hold_frees_the_chat_queue_again(
    henv: Env,
) -> None:
    """Review S1: a held message runs when the budget is free, and the
    budget stops its turn. The message is held again and frees the router
    chat queue again. A later flagged message gets an operator turn."""
    env = henv
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = ChatCode(env.waker)
    await router.start(_ctx(env.db, env.base))
    try:
        a = await router.submit(_chat_request(agent, "A"))
        await _held(env, a.invocation_id)
        meter.set_agent_budgets({agent.id: 5.0})
        starter.gate = asyncio.Event()
        await env.waker.tick()
        await wait_until(lambda: bool(starter.turns))
        # The budget is spent again: the metered call of the turn fails, and
        # the turn ends as held.
        meter.set_agent_budgets({agent.id: 0.10})
        starter.gate.set()
        await env.waker.idle()
        await _held(env, a.invocation_id)
        starter.gate = None
        flagged = await router.submit(_flagged(agent, "a person asks"))
        result = await asyncio.wait_for(flagged.result(), 5)
        assert (result.status, result.path) == ("ok", "conversation")
        assert not a.done()
    finally:
        await router.stop()
    assert [[m["invocation_id"] for m in w.chat] for _, w, _ in starter.turns] == [
        [a.invocation_id],
        [flagged.invocation_id],
    ]
    assert starter.operators == [None, OperatorTurn(agent.id)]


async def test_the_hold_signals_run_on_each_change(henv: Env) -> None:
    """A message calls ``on_held`` each time the budget holds it, and
    ``on_taken`` each time a turn takes it while held."""
    env = henv
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    signals: list[str] = []
    await env.waker.send_chat(
        agent.id,
        "inv-1",
        "hello",
        on_held=lambda: signals.append("held"),
        on_taken=lambda: signals.append("taken"),
    )
    assert signals == ["held"]
    # A second hold reason while held calls nothing.
    assert await env.turn() == []
    assert signals == ["held"]
    meter.set_agent_budgets({agent.id: 5.0})
    starter.gate = asyncio.Event()
    await env.waker.tick()
    await wait_until(lambda: bool(starter.turns))
    assert signals == ["held", "taken"]
    meter.set_agent_budgets({agent.id: 0.10})
    starter.gate.set()
    await env.waker.idle()
    assert signals == ["held", "taken", "held"]


async def test_held_unflagged_messages_do_not_refuse_a_flagged_message(
    henv: Env,
) -> None:
    """A full chat queue of unflagged messages that the agent budget holds
    refuses the next unflagged message, but not a flagged message: it
    starts an operator turn."""
    env = henv
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = ChatCode(env.waker)
    await router.start(_ctx(env.db, env.base))
    size = RouterConfig().assist_queue_size
    try:
        for n in range(size):
            handle = await router.submit(_chat_request(agent, f"message {n}"))
            await _held(env, handle.invocation_id)
        refused = await router.submit(_chat_request(agent, "one too many"))
        result = await asyncio.wait_for(refused.result(), 5)
        assert (result.status, result.error_code) == ("error", "queue_full")
        flagged = await router.submit(_flagged(agent, "a person asks"))
        result = await asyncio.wait_for(flagged.result(), 5)
        assert (result.status, result.path) == ("ok", "conversation")
    finally:
        await router.stop()
    [(_, wake, _)] = starter.turns
    assert [m["invocation_id"] for m in wake.chat] == [flagged.invocation_id]
