"""Tests of operator turns (TASK-142).

An operator turn is a turn that a person starts: a chat message. It runs
while the daily budget of the agent is spent. The installation budget still
stops it. Each call stays metered.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import (
    CallSpec,
    Meter,
    OperatorTurn,
    current_operator,
)
from hagent_app.providers.prices import PriceTable, TokenUsage
from hagent_app.storage import Database
from helpers.tools import Harness, harness

# gpt-4o-mini input costs USD 0.15 per million tokens.
_MILLION = TokenUsage(input_tokens=1_000_000)
_PUSD = 10**12


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as h:
        yield h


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


def _meter(env: Harness, **config: Any) -> Meter:
    return Meter(env.db, ProvidersConfig(**config), PriceTable(), _NoKeys())


async def _other(env: Harness, meter: Meter) -> str:
    """Another agent of the same harness, with a large budget of its own:
    its spend counts toward the harness budget only (TASK-208.4)."""
    other = await env.agent(name="Other")
    meter.set_agent_budgets({other.id: 5.0})
    return other.id


async def test_an_operator_call_skips_a_spent_agent_budget(env: Harness) -> None:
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
    env: Harness,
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
    assert await _holds(env.db) == ["harness:machine"]


async def test_an_operator_turn_covers_only_its_own_agent(env: Harness) -> None:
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
    env: Harness,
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
