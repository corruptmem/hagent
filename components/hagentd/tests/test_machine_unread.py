"""TASK-210.33 and TASK-238: an agent that does not read its inbox, and the
budget facts that let an agent go on.

The tests move the clock of the inbox. The fake Incus gives the state of the
machine.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.problems import UNREAD_AGE
from hagent_app.machine.states import Mark, read_mark
from helpers.wait import polls, wait_until

# These names are fixtures.
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_responses import OTHER, Calls, _model_call, _works, calls  # noqa: F401

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
OLD, NEW = NOW - UNREAD_AGE, NOW - UNREAD_AGE + timedelta(seconds=1)
LATER = UNREAD_AGE + timedelta(minutes=1)


async def _mark(env: Env, agent_id: str) -> Mark | None:
    return await env.ctx.db.run(lambda c: read_mark(c, agent_id))


async def _agent(env: Env) -> Agent:
    """A machine agent whose machine the app saw."""
    agent = await env.machine_agent()
    await _until_mark(env, agent.id, lambda m: m.running)
    # The start of the app holds the lock until its steps are done.
    async with env.machine._agent_lock(agent.id):
        return agent


async def _until_mark(env: Env, agent_id: str, good: Callable[[Mark], bool]) -> None:
    """Look at the fake Incus until the app sees this state. A change with no
    event of Incus gets its mark at the second look."""
    assert env.machine.records is not None
    for _ in polls():
        mark = await _mark(env, agent_id)
        if mark is not None and good(mark):
            return
        await env.machine.records.look()
        await asyncio.sleep(0.01)
    pytest.fail("the app did not see this state of the machine")


async def _put(env: Env, agent_id: str) -> None:
    assert env.machine.inbox is not None
    await env.machine.inbox.put(agent_id, "peer", "peer", "Peer", {"text": "Hi"})


async def _get(env: Env, agent_id: str) -> dict[str, Any]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/problems")
    assert response.status == 200
    data: dict[str, Any] = await response.json()
    return data


async def _warns(env: Env, agent_id: str) -> bool:
    found = await _get(env, agent_id)
    return "inbox_not_read" in {p["code"] for p in found["problems"]}


async def test_an_item_that_nobody_reads_warns_until_the_next_read(
    chat_env: Env,
) -> None:
    env = chat_env
    agent, other = await _agent(env), await _agent(env)
    await env.read(agent.id)
    read = env.clock()
    env.clock.shift += timedelta(hours=1)
    # No item waits, so a quiet agent is no problem.
    assert not await _warns(env, agent.id)
    await _put(env, agent.id)
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    # The read of another agent does not count.
    await env.read(other.id)
    found = await _get(env, agent.id)
    (problem,) = [p for p in found["problems"] if p["code"] == "inbox_not_read"]
    assert found["waiting"] == 1
    assert problem["since"] == found["last_read"]
    assert abs(datetime.fromisoformat(found["last_read"]) - read) < UNREAD_AGE
    assert not await _warns(env, other.id)

    assert len(await env.read(agent.id)) == 1
    found = await _get(env, agent.id)
    assert found["waiting"] == 1
    assert datetime.fromisoformat(found["last_read"]) > read + timedelta(hours=1)
    assert not await _warns(env, agent.id)


async def test_a_machine_that_does_not_run_gives_no_warning(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)
    env.machine._moves[agent.id] = "starting"
    assert not await _warns(env, agent.id)
    del env.machine._moves[agent.id]
    assert await _warns(env, agent.id)

    # The machine starts again, also by a program on the host.
    name = machine_name(env.machine._machines().config, agent.id)
    before = await _mark(env, agent.id)
    assert before is not None
    env.fake.instances[name]["last_used_at"] = env.clock().isoformat()
    await _until_mark(env, agent.id, lambda m: m.started_at != before.started_at)
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)

    await env.machine.step(agent.id, "stop")
    await wait_until(lambda: agent.id not in env.machine._steps)
    assert await env.machine.held(agent.id)
    assert not await _warns(env, agent.id)
    # A program on the host starts it: the operator still holds it.
    await _until_mark(env, agent.id, lambda m: not m.running)
    env.fake.instances[name]["status"] = "Running"
    await _until_mark(env, agent.id, lambda m: m.running)
    env.clock.shift += LATER
    assert not await _warns(env, agent.id)


async def _self(env: Env, agent_id: str) -> dict[str, Any]:
    status, facts = await env.call(agent_id, "GET", "/self")
    assert status == 200
    return dict(facts["budget"])


@pytest.mark.parametrize("payer", ["agent"])
async def test_a_spent_budget_hides_the_warning_and_self_names_it(
    calls: Calls, payer: str
) -> None:
    """An agent of the operator can stop its reads until the budget is free.
    ``GET /self`` tells when it is, with no cost of another agent."""
    env, upstream, providers = calls
    upstream.reply = _works
    meter = providers.meter
    agent = await _agent(env)
    key = OTHER
    assert (await _self(env, agent.id))["spent"] is False

    def budget(usd: float) -> None:
        if payer == "agent":
            meter.set_agent_budgets({agent.id: usd})
        else:
            meter.harness_budget = lambda _kind: usd

    budget(0.0000001)
    assert await _model_call(env, agent.id, key) == 402
    facts = await _self(env, agent.id)
    assert facts["spent"] is True
    assert set(facts) == {"daily_usd", "spent_today_usd", "day_ends", "spent"}
    await _put(env, agent.id)
    env.clock.shift += LATER
    found = await _get(env, agent.id)
    assert [p["code"] for p in found["problems"]] == ["budget_spent"]

    # The operator raises it: the agent gets some minutes to come back.
    budget(50.0)
    raised = await _self(env, agent.id)
    assert raised["spent"] is False
    if payer == "all":
        assert {**raised, "spent": True} == facts
    assert await _model_call(env, agent.id, key) == 200
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)


def _budget(providers: Any, usd: float) -> None:
    """Set the budget of all machine agents."""
    providers.meter.harness_budget = lambda _kind: usd


@pytest.mark.parametrize("by", ["call"])
@pytest.mark.parametrize("end", ["raise", "day"])
async def test_an_agent_gets_time_after_a_spent_budget_that_nobody_saw(
    calls: Calls, by: str, end: str
) -> None:
    """The agent stops its reads at a refused call, or when ``GET /self`` says
    that the budget is spent. Nobody looks at the problems in this time."""
    env, upstream, providers = calls
    upstream.reply = _works
    agent = await _agent(env)
    await _put(env, agent.id)
    now = env.clock()
    noon = datetime(now.year, now.month, now.day, 12, tzinfo=UTC) + timedelta(days=1)
    env.clock.shift += noon - now
    providers.meter._clock = env.clock
    if by == "call":
        _budget(providers, 0.0000001)
        assert await _model_call(env, agent.id, OTHER) == 402
    else:
        _budget(providers, 0)
        assert (await _self(env, agent.id))["spent"] is True
    if end == "raise":
        env.clock.shift += LATER
        _budget(providers, 50.0)
    else:
        # Ten seconds after the start of the next day.
        env.clock.shift += timedelta(hours=12, seconds=10)
        if by == "self":
            _budget(providers, 50.0)
    assert not await _warns(env, agent.id)
    # More looks do not hide the warning.
    env.clock.shift += timedelta(minutes=3)
    assert not await _warns(env, agent.id)
    env.clock.shift += timedelta(minutes=3)
    assert await _warns(env, agent.id)
