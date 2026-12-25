"""TASK-210.33 and TASK-238: an agent that does not read its inbox, and the
budget facts that let an agent go on.

The tests move the clock of the inbox. The fake Incus gives the state of the
machine.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.problems import UNREAD_AGE, inbox_problem
from hagent_app.machine.states import Mark, read_mark
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import HOLD_CHECK_INTERVAL
from hagent_app.providers.relay import _budget_text
from helpers.wait import polls, wait_until

# These names are fixtures.
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_responses import Calls, _key, _model_call, _works, calls  # noqa: F401

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
OLD, NEW = NOW - UNREAD_AGE, NOW - UNREAD_AGE + timedelta(seconds=1)
LATER = UNREAD_AGE + timedelta(minutes=1)


@pytest.mark.parametrize(
    ("waits", "ready", "warns"),
    [
        (OLD, [OLD], True),
        (OLD, [OLD, OLD, OLD], True),
        (None, [OLD], False),
        (NEW, [OLD], False),
        (OLD, [NEW], False),
        (OLD, [OLD, NEW], False),
    ],
)
def test_each_time_gives_the_agent_some_minutes(
    waits: datetime | None, ready: list[datetime], warns: bool
) -> None:
    found = inbox_problem(waits, ready, None, NOW)
    assert (found is not None) == warns


def test_the_problem_names_the_last_read_and_the_next_step() -> None:
    found = inbox_problem(OLD, [OLD], OLD, NOW)
    assert found is not None
    assert (found.code, found.since) == ("inbox_not_read", OLD.isoformat())
    # Facts first. A healthy program can be the cause too, and the UI gives the
    # next step, because the commands of the chat do not work in the Code tab.
    assert "did not read its inbox for 5 minutes" in found.message
    assert "can be busy" in found.message
    assert "/" not in found.message
    found = inbox_problem(OLD, [OLD], NOW - timedelta(hours=49), NOW)
    assert found is not None
    assert "for 49 hours" in found.message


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


async def test_an_open_long_poll_is_a_read(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.inbox.ALIVE_SECONDS", 0.05)
    env = chat_env
    agent = await _agent(env)
    inbox = env.machine.inbox
    assert inbox is not None
    here = True
    poll = asyncio.create_task(
        inbox.read(agent.id, wait=3600, limit=1, lease=600, alive=lambda: here)
    )
    await wait_until(lambda: (agent.id, "default") in inbox._polls)
    env.clock.shift += timedelta(hours=1)
    start = env.clock()
    last = datetime.fromisoformat((await _get(env, agent.id))["last_read"])
    assert last >= start
    # The reader goes. The last read is the end of its poll, not its start.
    here = False
    await poll
    assert datetime.fromisoformat((await _get(env, agent.id))["last_read"]) >= start
    await _put(env, agent.id)
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)


async def test_an_agent_that_renews_its_lease_is_healthy(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    (item,) = await env.read(agent.id, lease=600)
    # A second item waits while the agent works on the first one.
    await _put(env, agent.id)
    for _ in range(4):
        env.clock.shift += timedelta(minutes=9)
        assert not await _warns(env, agent.id)
        path = f"/inbox/{item['id']}/lease"
        status, _body = await env.call(agent.id, "POST", path, {"seconds": 600})
        assert status == 200
    # It ends the item some minutes after its last renewal. The second one waits
    # for a long time, and the agent gets some minutes to read it.
    env.clock.shift += timedelta(minutes=9)
    await env.ack(agent.id, item["id"])
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)


async def test_an_item_waits_from_the_end_of_its_lease(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    await _put(env, agent.id)
    await env.read(agent.id, limit=1, lease=600)
    env.clock.shift += timedelta(minutes=11)
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)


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


async def test_an_agent_that_is_off_gives_no_warning(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)
    await env.h.agents.set_enabled(agent.id, False)
    assert not await _warns(env, agent.id)


async def test_a_channel_that_is_not_open_gives_no_warning(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    env.clock.shift += LATER
    inbox = env.machine.inbox
    assert inbox is not None
    # The app started, and it did not open the channel yet.
    inbox._opened_at.clear()
    inbox._read_at.clear()
    assert not await _warns(env, agent.id)
    inbox.opened(agent.id)
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    found = await _get(env, agent.id)
    (problem,) = [p for p in found["problems"] if p["code"] == "inbox_not_read"]
    assert problem["since"] is None
    assert found["last_read"] is None


async def _self(env: Env, agent_id: str) -> dict[str, Any]:
    status, facts = await env.call(agent_id, "GET", "/self")
    assert status == 200
    return dict(facts["budget"])


@pytest.mark.parametrize("payer", ["agent", "all"])
async def test_a_spent_budget_hides_the_warning_and_self_names_it(
    calls: Calls, payer: str
) -> None:
    """An agent of the operator can stop its reads until the budget is free.
    ``GET /self`` tells when it is, with no cost of another agent."""
    env, upstream, providers = calls
    upstream.reply = _works
    meter = providers.meter
    agent = await _agent(env)
    key = _key(agent)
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


@pytest.mark.parametrize("last", ["renewal", "result"])
async def test_a_renewal_and_a_result_give_time_for_the_next_read(
    chat_env: Env, last: str
) -> None:
    """The agent works on an invocation while an older item waits."""
    env = chat_env
    agent = await _agent(env)
    inbox = env.machine.inbox
    assert inbox is not None
    end = env.clock() + timedelta(minutes=9, seconds=30)
    put = await inbox.put(
        agent.id, "invocation", "peer", "Peer", {"text": "Hi"}, deadline=end
    )
    assert put.item is not None
    await env.read(agent.id, limit=1, lease=600)
    await _put(env, agent.id)
    env.clock.shift += timedelta(minutes=9)
    if last == "renewal":
        await inbox.renew(agent.id, put.item.id, 600)
        # The deadline ends the item, and not the agent.
        env.clock.shift += timedelta(minutes=1)
    else:
        await inbox.result(agent.id, put.item.id, "done", lambda _item, _value: None)
    assert not await _warns(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)


async def test_an_item_after_its_deadline_does_not_wait(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    assert env.machine.inbox is not None
    end = env.clock() + UNREAD_AGE
    await env.machine.inbox.put(agent.id, "peer", "peer", "P", {}, deadline=end)
    env.clock.shift += LATER
    assert not await _warns(env, agent.id)


async def test_a_machine_that_stopped_by_itself_gives_no_warning(
    chat_env: Env,
) -> None:
    """No operator holds it, so only its state says that it does not run."""
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)

    def stopped(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute("UPDATE machine_state_marks SET running = 0")

    await env.ctx.db.run(stopped)
    assert not await env.machine.held(agent.id)
    assert not await _warns(env, agent.id)


async def test_a_change_of_the_agent_does_not_hide_the_warning(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await _put(env, agent.id)
    env.clock.shift += LATER
    assert await _warns(env, agent.id)
    # The channel is open already.
    await env.machine.converge(agent.id)
    assert await _warns(env, agent.id)


def _budget(providers: Any, usd: float) -> None:
    """Set the budget of all machine agents."""
    providers.meter.harness_budget = lambda _kind: usd


@pytest.mark.parametrize("by", ["call", "self"])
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
        assert await _model_call(env, agent.id, _key(agent)) == 402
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


async def test_the_time_counts_from_the_start_of_the_day(calls: Calls) -> None:
    """The first look comes late on the next day, so the agent had its time."""
    env, _upstream, providers = calls
    agent = await _agent(env)
    await _put(env, agent.id)
    providers.meter._clock = env.clock
    _budget(providers, 0.0000001)
    assert await _model_call(env, agent.id, _key(agent)) == 402
    env.clock.shift += timedelta(days=1, hours=1)
    assert await _warns(env, agent.id)


async def test_a_refused_call_does_not_stop_another_agent(calls: Calls) -> None:
    env, upstream, providers = calls
    upstream.reply = _works
    greedy, other = await _agent(env), await _agent(env)
    key = _key(other)
    # A small call fits, and the large one does not. It costs nothing.
    small = {"model": key, "input": "Hi", "max_output_tokens": 16}
    _budget(providers, 0.05)
    providers.meter.set_agent_budgets({greedy.id: 1000.0})
    large = {**small, "max_output_tokens": 100_000}
    path = "/llm/openai/v1/responses"
    assert (await env.call(greedy.id, "POST", path, large))[0] == 402
    assert await providers.meter.spent_budgets(other.id)
    await _put(env, other.id)
    env.clock.shift += LATER

    for agent, spent in ((greedy, True), (other, False)):
        assert (await _self(env, agent.id))["spent"] is spent
        codes = {p["code"] for p in (await _get(env, agent.id))["problems"]}
        assert ("budget_spent" in codes) is spent
    assert await _warns(env, other.id)
    assert (await env.call(other.id, "POST", path, small))[0] == 200

    # The refusal counts as long as a hold of the meter.
    env.clock.shift += HOLD_CHECK_INTERVAL
    assert (await _self(env, greedy.id))["spent"] is False

    # The spend of all agents stops each of them.
    _budget(providers, 0)
    for agent in (greedy, other):
        assert (await _self(env, agent.id))["spent"] is True


async def test_a_402_gives_no_amount_of_another_budget(calls: Calls) -> None:
    env, _upstream, providers = calls
    agent = await _agent(env)
    body = {"model": _key(agent), "input": "Hi"}

    async def refused() -> str:
        status, found = await env.call(
            agent.id, "POST", "/llm/openai/v1/responses", body
        )
        assert (status, found["error"]["code"]) == (402, "budget_spent")
        return str(found["error"]["message"])

    _budget(providers, 0.0000001)
    text = await refused()
    # The default agent knows a budget of hagent by this start.
    assert text.startswith("daily budget of all machine agents is spent")
    assert not any(c.isdigit() for c in text)
    # The operator sees the amounts.
    (problem,) = (await _get(env, agent.id))["problems"]
    assert "USD" in problem["message"]

    # Its own budget: the agent can know it.
    providers.meter.set_agent_budgets({agent.id: 0.0000001})
    assert "USD spent" in await refused()


def test_a_402_gives_no_amount_of_a_parent() -> None:
    err = BudgetExceededError("daily budget of x: 9 USD", "agent", payer="parent-id")
    text = _budget_text("child-id", err)
    assert text.startswith("daily budget of the parent agent parent-id is spent")
    assert "USD" not in text
    assert _budget_text("parent-id", err) == str(err)
