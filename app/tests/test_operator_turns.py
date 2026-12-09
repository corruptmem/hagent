"""Tests of operator turns (TASK-142).

An operator turn is a turn that a person starts: a chat message or a manual
compaction. It runs while the daily budget of the agent is spent. The
installation budget still stops it. Each call stays metered. Turns that the
agent or the app starts stay blocked by a spent agent budget.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code import CodeComponent
from hagent_app.code.message_model import wake_model
from hagent_app.code.runtime import CodeRuntime
from hagent_app.code.waker import (
    OPERATOR_RUNS,
    TurnOutcome,
    WakeParts,
    Waker,
)
from hagent_app.code.wakes import Wake
from hagent_app.http.events import ChangeEvent
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import (
    CallSpec,
    Meter,
    OperatorTurn,
    current_operator,
)
from hagent_app.providers.prices import PriceTable, TokenUsage
from hagent_app.router.models import InvocationRequest
from hagent_app.storage import Database
from helpers.wait import wait_until
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo
from test_code_conversation import Rig, rig
from test_code_wakes import Env, Starter, env

__all__ = ["env", "rig"]

# gpt-4o-mini input costs USD 0.15 per million tokens.
_MILLION = TokenUsage(input_tokens=1_000_000)
_PUSD = 10**12


class _NoKeys:
    def key(self, _provider: Any) -> None:
        return None


def _spec(agent_id: str | None) -> CallSpec:
    return CallSpec(agent_id, "openai", "chat", "gpt-4o-mini", "openai")


async def _spend(meter: Meter, agent_id: str | None) -> None:
    async with meter.call(_spec(agent_id), _MILLION) as call:
        call.complete(_MILLION)


async def _spent_pusd(db: Database, agent_id: str | None) -> int:
    where, args = ("", ()) if agent_id is None else (" WHERE agent_id = ?", (agent_id,))
    row = await db.run(
        lambda c: c.execute(
            f"SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls{where}",  # noqa: S608 - fixed clauses
            args,
        ).fetchone()
    )
    return int(row[0])


async def _holds(db: Database) -> list[str]:
    rows = await db.run(
        lambda c: c.execute("SELECT payer FROM budget_holds ORDER BY payer").fetchall()
    )
    return [r[0] for r in rows]


# ------------------------------------------------------------ meter


def _meter(env: Env, **config: Any) -> Meter:
    return Meter(env.db, ProvidersConfig(**config), PriceTable(), _NoKeys(), env.clock)


async def _other(env: Env, meter: Meter) -> str:
    """Another agent of the same harness, with a large budget of its own:
    its spend counts toward the harness budget only (TASK-208.4)."""
    other = await env.agent(name="Other")
    meter.set_agent_budgets({other.id: 5.0})
    return other.id


async def test_an_operator_call_skips_a_spent_agent_budget(env: Env) -> None:
    """AC1: the call runs and is recorded for the agent, so it counts
    toward the spend of the agent and of the installation. The budget
    stays spent, and the meter stores no refusal for it."""
    agent = await env.agent()
    meter = _meter(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    assert await _holds(env.db) == [f"agent:{agent.id}"]
    await env.db.run(lambda c: c.execute("DELETE FROM budget_holds"))
    token = current_operator.set(OperatorTurn(agent.id))
    try:
        await _spend(meter, agent.id)
        await _spend(meter, agent.id)
    finally:
        current_operator.reset(token)
    assert await _spent_pusd(env.db, agent.id) == 2 * 15 * _PUSD // 100
    assert await _spent_pusd(env.db, None) == 2 * 15 * _PUSD // 100
    assert await _holds(env.db) == []
    state = await meter.budget_state(agent.id)
    assert state.remaining_usd < 0
    [spent] = await meter.spent_budgets(agent.id)
    assert (spent.scope, spent.agent_id) == ("agent", agent.id)
    # Without the operator turn, the budget refuses again.
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)


async def test_an_operator_call_still_meets_the_installation_budget(
    env: Env,
) -> None:
    """AC2: the installation budget stops an operator turn."""
    agent = await env.agent()
    meter = _meter(env, agent_daily_budget_usd=0.10, installation_daily_budget_usd=0.20)
    other = await _other(env, meter)
    await _spend(meter, other)
    token = current_operator.set(OperatorTurn(agent.id))
    try:
        with pytest.raises(BudgetExceededError) as caught:
            await _spend(meter, agent.id)
    finally:
        current_operator.reset(token)
    assert caught.value.scope == "installation"
    assert await _holds(env.db) == ["harness:code"]


async def test_an_operator_turn_covers_only_its_own_agent(env: Env) -> None:
    """The operator turn of one agent does not free the budget of another
    agent, also not of a sub-agent below it."""
    parent = await env.agent()
    child = await env.agent(name="child")
    await env.db.run(
        lambda c: c.execute(
            "UPDATE agents SET parent_agent_id = ? WHERE id = ?", (parent.id, child.id)
        )
    )
    meter = _meter(env, agent_daily_budget_usd=0.10)
    token = current_operator.set(OperatorTurn(parent.id))
    try:
        with pytest.raises(BudgetExceededError) as caught:
            await _spend(meter, child.id)
    finally:
        current_operator.reset(token)
    assert caught.value.payer == child.id


async def test_an_operator_call_of_a_sub_agent_skips_its_parent_budget(
    env: Env,
) -> None:
    """The operator turn of a sub-agent skips the budgets that it pays from:
    its own and its parent's. The spend still counts for the parent."""
    parent = await env.agent()
    child = await env.agent(name="child")
    await env.db.run(
        lambda c: c.execute(
            "UPDATE agents SET parent_agent_id = ? WHERE id = ?", (parent.id, child.id)
        )
    )
    meter = _meter(env, agent_daily_budget_usd=1.0)
    meter.set_agent_budgets({parent.id: 0.10})
    token = current_operator.set(OperatorTurn(child.id))
    try:
        await _spend(meter, child.id)
    finally:
        current_operator.reset(token)
    state = await meter.budget_state(parent.id)
    assert state.spent_usd == Decimal("0.15")


# ------------------------------------------------------------ waker


@dataclass
class OperatorStarter(Starter):
    """A fake runner that records the operator value of each turn and makes
    one metered call, as the conversation runner does."""

    meter: Meter | None = None
    operators: list[OperatorTurn | None] = field(default_factory=list)

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        self.operators.append(current_operator.get())
        result = await super().__call__(agent, wake, turn_id)
        if self.meter is not None:
            try:
                await _spend(self.meter, agent.id)
            except BudgetExceededError as err:
                return TurnOutcome(ok=False, error=str(err), held=True)
        return result


def _bind(env: Env, **config: Any) -> tuple[Meter, OperatorStarter]:
    """Bind a real meter to the waker as the app does (``app.py``)."""
    meter = _meter(env, **config)

    async def budget_left(agent_id: str) -> Decimal | None:
        if await meter.spent_budgets(agent_id):
            return Decimal(0)
        return (await meter.budget_state(agent_id)).remaining_usd

    async def operator_left(agent_id: str) -> Decimal | None:
        spent = await meter.spent_budgets(agent_id)
        if any(b.scope == "installation" for b in spent):
            return Decimal(0)
        return (await meter.harness_state(agent_id)).remaining_usd

    starter = OperatorStarter(meter=meter, clock=env.clock)
    env.waker.parts.budget_left = budget_left
    env.waker.parts.operator_left = operator_left
    env.waker.starter = starter
    env.starter = starter
    return meter, starter


async def test_a_chat_message_runs_while_the_agent_budget_is_spent(
    env: Env,
) -> None:
    """AC1 and AC3: the chat message starts an operator turn with only the
    chat. The request decision waits for the budget, also after the turn."""
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    await env.waker.trigger(agent.id, {"id": "r1"})
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    assert await env.turn() == []
    future = await env.waker.send_chat(
        agent.id, "inv-1", "fix your budget", operator=True
    )
    await env.waker.idle()
    [(_, wake, _)] = starter.turns
    assert wake.kinds() == ["chat"]
    assert starter.operators == [OperatorTurn(agent.id)]
    reply = await future
    assert reply.ok
    # The call of the turn counts toward the spend of the agent.
    assert await _spent_pusd(env.db, agent.id) == 15 * _PUSD // 100
    # The request decision still waits: no turn starts for it.
    env.clock.advance(minutes=30)
    assert await env.turn() == []
    pending = await env.pending(agent)
    assert pending.kinds() == ["trigger"]
    # The budget is free again: the decision gets its turn, with no
    # operator value.
    meter.set_agent_budgets({agent.id: 5.0})
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["trigger"]
    assert starter.operators[-1] is None


async def test_an_unflagged_chat_message_waits_for_a_spent_budget(env: Env) -> None:
    """B1: only a message with the typed operator flag starts an operator
    turn. A message with no flag (from a caller other than the chat route,
    or from before the upgrade) waits like any other reason."""
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    await env.waker.send_chat(agent.id, "inv-1", "no flag")
    await env.waker.chat(agent.id, {"invocation_id": "inv-old", "text": "old row"})
    await env.waker.idle()
    env.clock.advance(minutes=30)
    assert await env.turn() == []
    assert starter.turns == []
    assert starter.operators == []
    state = env.waker.chat_state("inv-1")
    assert state is not None
    assert state["state"] == "pending"
    assert "budget" in state["reason"]
    # The chat status asks for the flag (TASK-199).
    assert env.waker.chat_operator("inv-1") is False
    pending = await env.pending(agent)
    assert [m["invocation_id"] for m in pending.chat] == ["inv-1", "inv-old"]
    # A flagged message starts an operator turn with only itself.
    await env.waker.send_chat(agent.id, "inv-2", "flagged", operator=True)
    assert env.waker.chat_operator("inv-2") is True
    await env.waker.idle()
    [(_, wake, _)] = starter.turns
    assert [m["invocation_id"] for m in wake.chat] == ["inv-2"]
    assert starter.operators == [OperatorTurn(agent.id)]
    pending = await env.pending(agent)
    assert [m["invocation_id"] for m in pending.chat] == ["inv-1", "inv-old"]


async def test_an_operator_turn_takes_the_model_of_the_oldest_flagged_message(
    env: Env,
) -> None:
    """TASK-161 review S2: an older unflagged message with no model choice
    does not set the model of an operator turn. The flagged message with
    a choice starts its turn on its model and does not wait."""
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    await env.waker.send_chat(agent.id, "inv-1", "no flag")
    await env.waker.idle()
    env.clock.advance(seconds=1)
    choice = {"provider": "openai", "model": "big-model", "reasoning_effort": None}
    await env.waker.send_chat(agent.id, "inv-2", "flagged", operator=True, model=choice)
    await env.waker.idle()
    [(_, wake, _)] = starter.turns
    assert [m["invocation_id"] for m in wake.chat] == ["inv-2"]
    assert wake_model(wake) == choice
    pending = await env.pending(agent)
    assert [m["invocation_id"] for m in pending.chat] == ["inv-1"]


async def test_the_installation_budget_holds_a_chat_message(env: Env) -> None:
    """AC2: with the installation budget spent, the chat message waits."""
    agent = await env.agent()
    meter, starter = _bind(
        env, agent_daily_budget_usd=0.10, installation_daily_budget_usd=0.30
    )
    other = await _other(env, meter)
    # USD 0.30 of 0.30: no rest.
    await _spend(meter, other)
    await _spend(meter, other)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    await env.waker.send_chat(agent.id, "inv-1", "hello", operator=True)
    await env.waker.idle()
    assert starter.turns == []
    state = env.waker.chat_state("inv-1")
    assert state is not None
    assert state["state"] == "pending"
    assert "budget" in state["reason"]
    assert (await env.pending(agent)).kinds() == ["chat"]


async def test_a_resume_after_an_operator_turn_stays_blocked(env: Env) -> None:
    """AC3: an operator turn with an open goal adds a goal follow-up. The
    follow-up is no operator turn, so it waits for the budget."""
    agent = await env.agent()
    meter, starter = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    starter.planned = [TurnOutcome(goal="open", progress=True)]
    await env.waker.send_chat(agent.id, "inv-1", "start the plan", operator=True)
    await env.waker.idle()
    assert len(starter.turns) == 1
    assert (await env.pending(agent)).kinds() == ["resume"]
    for _ in range(4):
        env.clock.advance(minutes=5)
        assert await env.turn() == []
    meter.set_agent_budgets({agent.id: 5.0})
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["resume"]
    assert starter.operators == [OperatorTurn(agent.id), None]


async def test_an_installation_stop_of_an_operator_turn_resumes_blocked(
    env: Env,
) -> None:
    """AC3: the installation budget stops an operator turn during its run.
    The message goes back, and the ``resume`` waits. When only the agent
    budget stays spent, the message runs again alone: the ``resume`` keeps
    waiting for the agent budget."""
    agent = await env.agent()
    meter, starter = _bind(
        env, agent_daily_budget_usd=0.10, installation_daily_budget_usd=0.40
    )
    other = await _other(env, meter)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    await _spend(meter, other)
    # USD 0.30 of 0.40: the rest is above 0, but the next call of USD 0.15
    # does not fit. The refusal of the agent budget stays.
    await _spend(meter, other)
    await env.waker.send_chat(agent.id, "inv-1", "hello", operator=True)
    await env.waker.idle()
    assert len(starter.turns) == 1
    pending = await env.pending(agent)
    assert pending.kinds() == ["chat", "resume"]
    assert env.waker.chat_state("inv-1") is not None
    # The installation budget is spent now (its refusal holds it).
    env.clock.advance(minutes=1)
    assert await env.turn() == []
    # A higher installation budget: the message runs alone again.
    meter.set_config(
        ProvidersConfig(agent_daily_budget_usd=0.10, installation_daily_budget_usd=5)
    )
    [(_, wake, _)] = await env.turn()
    assert wake.kinds() == ["chat"]
    assert starter.operators[-1] == OperatorTurn(agent.id)
    assert (await env.pending(agent)).kinds() == ["resume"]


@dataclass
class _JoinStarter(OperatorStarter):
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    joined: list[Wake | None] = field(default_factory=list)
    waker: Waker | None = None

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        self.operators.append(current_operator.get())
        self.turns.append((agent.id, wake, turn_id))
        await self.ready.wait()
        assert self.waker is not None
        self.joined.append(await self.waker.deliver(agent.id, turn_id))
        return self.outcome


async def test_an_operator_turn_takes_only_chat_reasons_during_its_run(
    env: Env,
) -> None:
    """AC3: a reason of the agent that arrives during an operator turn does
    not join it. A second chat message joins it."""
    agent = await env.agent()
    meter, _ = _bind(env, agent_daily_budget_usd=0.10)
    with pytest.raises(BudgetExceededError):
        await _spend(meter, agent.id)
    starter = _JoinStarter(waker=env.waker)
    env.waker.starter = starter
    await env.waker.send_chat(agent.id, "inv-1", "first", operator=True)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert env.waker.running(agent.id)
    state = env.waker.chat_state("inv-1")
    assert state is not None
    assert (state["state"], state["reason"]) == ("running", OPERATOR_RUNS)
    await env.waker.trigger(agent.id, {"id": "r1"})
    await env.waker.send_chat(agent.id, "inv-2", "second", operator=True)
    starter.ready.set()
    await env.waker.idle()
    [joined] = starter.joined
    assert joined is not None
    assert joined.kinds() == ["chat"]
    assert [m["invocation_id"] for m in joined.chat] == ["inv-2"]
    assert (await env.pending(agent)).kinds() == ["trigger"]


async def test_a_turn_never_inherits_the_operator_value(env: Env) -> None:
    """A turn that a task with an operator value kicks (as the chat
    invocation does) runs with the value of its own kind: a free budget
    gives a normal turn, with no operator value."""
    agent = await env.agent()
    _, starter = _bind(env, agent_daily_budget_usd=5.0)
    await env.waker.trigger(agent.id, {"id": "r1"})
    token = current_operator.set(OperatorTurn(agent.id))
    try:
        await env.waker.send_chat(agent.id, "inv-1", "hello", operator=True)
    finally:
        current_operator.reset(token)
    await env.waker.idle()
    [(_, wake, _)] = starter.turns
    assert wake.kinds() == ["trigger", "chat"]
    assert starter.operators == [None]


async def test_without_operator_left_a_spent_budget_holds_the_chat(
    env: Env,
) -> None:
    """Without the part, the waker keeps the old rule: no turn."""
    agent = await env.agent()
    _, starter = _bind(env, agent_daily_budget_usd=0.10)
    env.waker.parts.operator_left = None

    async def spent(_agent_id: str) -> Decimal | None:
        return Decimal(0)

    env.waker.parts.budget_left = spent
    await env.waker.send_chat(agent.id, "inv-1", "hello", operator=True)
    await env.waker.idle()
    assert starter.turns == []


async def test_the_real_runner_sees_the_operator_turn(rig: Rig) -> None:
    """The conversation runner makes its model requests in the task of the
    turn, so the meter sees the operator turn of a chat message."""
    agent = await rig.agent()
    seen: list[OperatorTurn | None] = []

    def reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        seen.append(current_operator.get())
        return ModelResponse(parts=[TextPart("the budget is spent; I can talk")])

    rig.script.reply = reply

    async def spent(_agent_id: str) -> Decimal | None:
        return Decimal(0)

    async def free(_agent_id: str) -> Decimal | None:
        return Decimal(5)

    waker = Waker(
        WakeParts(
            db=rig.h.db,
            enabled=lambda: True,
            repos=lambda: rig.repos,
            budget_left=spent,
            operator_left=free,
        )
    )
    await waker.load()
    waker.starter = rig.runner
    try:
        future = await waker.send_chat(
            agent.id, "inv-1", "why do you not run?", operator=True
        )
        found = await asyncio.wait_for(future, 30)
        await waker.idle()
    finally:
        await waker.close()
    assert found.ok, found
    assert seen
    assert set(seen) == {OperatorTurn(agent.id)}


# ------------------------------------------------------------ router


def test_the_operator_flag_survives_the_queue_row() -> None:
    """A queued chat invocation keeps its flag over an app restart."""
    request = InvocationRequest(
        "a" * 32, "chat", text="hi", conversation_id="ui", operator=True
    )
    assert InvocationRequest.from_json(request.to_json()).operator is True
    plain = InvocationRequest("a" * 32, "event")
    assert InvocationRequest.from_json(plain.to_json()).operator is False


# ------------------------------------------------------------ component


def _component() -> CodeComponent:
    return CodeComponent(
        None,
        sandbox_limits=dict,
        workspace_quota_mb=lambda: None,
        workspace_max_entries=lambda: None,
    )


async def test_the_code_component_passes_the_operator_flag(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: ``CodeComponent.chat`` gives the typed flag of the invocation to
    the waker, and the waker stores it in the chat message."""
    agent = await env.agent()
    code = _component()
    code._waker = env.waker
    monkeypatch.setattr(code, "enabled", lambda: True)
    for count, (operator, ident) in enumerate(((True, "inv-1"), (False, "inv-2"))):
        request = InvocationRequest(
            agent.id, "chat", text="hi", conversation_id="ui", operator=operator
        )
        task = asyncio.ensure_future(code.chat(agent, ident, request))
        expected = count + 1

        def started(expected: int = expected) -> bool:
            return len(env.starter.turns) >= expected

        await wait_until(started)
        await env.waker.idle()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    flags = [
        (m["invocation_id"], m.get("operator"))
        for _, wake, _ in env.starter.turns
        for m in wake.chat
    ]
    assert flags == [("inv-1", True), ("inv-2", None)]


async def test_a_reload_inside_an_operator_turn_has_no_operator_value(
    env: Env,
) -> None:
    """S1: an operator turn can change the agent definition. The ``agents``
    event reaches the listener in the task of the turn. The reload task
    that it starts makes a guard judge call: that call must not skip the
    agent budget."""
    code = _component()
    seen: list[OperatorTurn | None] = []

    class _Runtime:
        parts = SimpleNamespace(build=lambda _agent_id: None)

        def enabled(self) -> bool:
            return True

        def worker(self, _agent_id: str) -> None:
            return None

        async def reload(self, _agent_id: str, _reason: str) -> None:
            # The judge call of ``_check_guarded`` runs in this task.
            seen.append(current_operator.get())

    code._runtime = _Runtime()  # type: ignore[assignment]
    token = current_operator.set(OperatorTurn("a1"))
    try:
        code._on_change(ChangeEvent("agents", "updated", "a1"))
        code._on_built("a1")
        assert current_operator.get() == OperatorTurn("a1")
    finally:
        current_operator.reset(token)
    await asyncio.gather(*code._tasks)
    assert seen == [None, None]


async def test_a_runtime_background_reload_has_no_operator_value() -> None:
    """S1: the runtime starts a ``life`` reload in the background after an
    invocation. The task does not keep the operator value."""
    seen: list[OperatorTurn | None] = []

    async def reload() -> None:
        seen.append(current_operator.get())

    holder = SimpleNamespace(_tasks=set())
    token = current_operator.set(OperatorTurn("a1"))
    try:
        CodeRuntime._spawn(holder, reload())  # type: ignore[arg-type]
    finally:
        current_operator.reset(token)
    await asyncio.gather(*holder._tasks)
    assert seen == [None]
