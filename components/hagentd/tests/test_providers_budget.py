"""Budget and reservation tests."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import make_mocked_request
from hagent_app.providers import (
    BudgetExceededError,
    CallSpec,
    DecisionModel,
    DecisionRequest,
    PriceUnknownError,
    TokenUsage,
    YesNoQuestion,
)
from hagent_app.providers.api import UsageApi
from hagent_app.providers.meter import HOLD_CHECK_INTERVAL, Meter
from helpers.agents import definition
from helpers.fake_providers import Reply, route
from helpers.providers_env import ProvidersEnv
from helpers.wait import wait_until

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

# gpt-4o-mini input costs USD 0.15 per million tokens.
MILLION_INPUT = TokenUsage(input_tokens=1_000_000)


def _spec(agent_id: str | None, model: str = "gpt-4o-mini") -> CallSpec:
    """With no agent, the code agents pay (TASK-231.6)."""
    harness = "code" if agent_id is None else None
    return CallSpec(agent_id, "openai", "chat", model, "openai", harness=harness)


class Clock:
    """A clock that tests can move."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


async def _parallel_calls(
    env: ProvidersEnv, agents: list[str | None]
) -> tuple[int, int, int]:
    """Start one held call per agent. Return (entered, refused, peak held)."""
    meter = env.component.meter
    gate = asyncio.Event()
    entered = 0

    async def one(agent_id: str | None) -> None:
        nonlocal entered
        async with meter.call(_spec(agent_id), MILLION_INPUT) as call:
            entered += 1
            await gate.wait()
            call.complete(MILLION_INPUT)

    tasks = [asyncio.create_task(one(a)) for a in agents]
    await wait_until(lambda: sum(t.done() for t in tasks) + entered == len(agents))
    held = await env.reservations()
    gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    refused = sum(isinstance(r, BudgetExceededError) for r in results)
    assert all(r is None or isinstance(r, BudgetExceededError) for r in results)
    return entered, refused, held


async def test_parallel_calls_cannot_overspend_agent_budget(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(agent_daily_budget_usd=0.50)
    entered, refused, held = await _parallel_calls(env, ["a1"] * 10)
    # Each call reserves USD 0.15, so three fit in USD 0.50.
    assert (entered, refused, held) == (3, 7, 3)
    state = await env.component.meter.budget_state("a1")
    assert state.spent_usd == Decimal("0.45")
    assert state.reserved_usd == 0
    assert state.remaining_usd == Decimal("0.05")
    assert await env.reservations() == 0


async def test_the_harness_budget_covers_its_agents_and_its_calls_of_no_agent(
    providers_env: StartEnv,
) -> None:
    """TASK-208.4: the agents of one harness share its budget. A call of no
    agent pays from the budget of the harness that it names. Both budgets
    start from the option."""
    env = await providers_env(
        agent_daily_budget_usd=0.50, installation_daily_budget_usd=0.40
    )
    entered, refused, _ = await _parallel_calls(env, ["a1", "a2", None, "a3"])
    # Two agent calls fit the machine budget; the call of no agent fits the
    # code budget.
    assert (entered, refused) == (3, 1)
    with pytest.raises(BudgetExceededError) as info:
        await env.component.meter.reserve(_spec("a4"), 200_000_000_000, priced=True)
    assert (info.value.scope, info.value.payer) == ("installation", "harness:machine")
    meter = env.component.meter
    state = await meter.budget_state("harness:machine")
    assert state.spent_usd == Decimal("0.30")
    assert (await meter.budget_state("harness:code")).spent_usd == Decimal("0.15")


async def test_a_refusal_tells_if_no_day_can_pay_the_call(
    providers_env: StartEnv,
) -> None:
    """TASK-313: to the last pico-USD, and not for a budget that is only spent today."""
    env = await providers_env(agent_daily_budget_usd=0.50)
    meter, whole = env.component.meter, 500_000_000_000
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    for amount, never in ((whole, False), (whole + 1, True)):
        with pytest.raises(BudgetExceededError) as info:
            await meter.reserve(_spec("a1"), amount, priced=True)
        assert info.value.never is never


async def test_real_cost_above_reservation_counts(providers_env: StartEnv) -> None:
    env = await providers_env(agent_daily_budget_usd=0.50)
    meter = env.component.meter
    async with meter.call(_spec("a1"), TokenUsage(input_tokens=10)) as call:
        call.complete(TokenUsage(input_tokens=3_000_000))  # USD 0.45
    with pytest.raises(BudgetExceededError):
        async with meter.call(_spec("a1"), MILLION_INPUT):
            pass


async def test_budget_resets_on_the_next_local_day(providers_env: StartEnv) -> None:
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    with pytest.raises(BudgetExceededError):
        async with meter.call(_spec("a1"), MILLION_INPUT):
            pass
    clock.now += timedelta(days=1)
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    days = [row["budget_day"] for row in await env.calls()]
    assert days == ["2026-11-14", "2026-11-15"]


async def test_failed_call_releases_its_reservation(providers_env: StartEnv) -> None:
    env = await providers_env()
    meter = env.component.meter
    with pytest.raises(RuntimeError, match="boom"):
        async with meter.call(_spec("a1"), MILLION_INPUT):
            assert await env.reservations() == 1
            raise RuntimeError("boom")
    assert await env.reservations() == 0
    [row] = await env.calls()
    assert row["status"] == "error"
    assert row["error"] == "RuntimeError: boom"


async def test_cancelled_call_releases_its_reservation(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    meter = env.component.meter
    started = asyncio.Event()

    async def hold() -> None:
        async with meter.call(_spec("a1"), MILLION_INPUT):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(hold())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await env.reservations() == 0


# A decision model of the options: the app knows it (TASK-157), but it has
# no price.
UNPRICED = [{"provider": "openai", "model": "no-such-model"}]


async def test_unknown_price_refuses_call_before_http(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(decision_models=UNPRICED)
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    request = DecisionRequest(
        DecisionModel("openai", "no-such-model"), "x", [YesNoQuestion("q", "?")]
    )
    with pytest.raises(PriceUnknownError):
        await env.component.decisions.decide(request, agent_id="a1")
    assert env.fake.seen == []


# ------------------------------------------------- spent budgets (TASK-131)


async def test_a_spent_harness_budget_stops_every_agent_of_the_harness(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(
        agent_daily_budget_usd=1.0, installation_daily_budget_usd=0.20
    )
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    with pytest.raises(BudgetExceededError) as info:
        async with meter.call(_spec("a2"), MILLION_INPUT):
            pass
    assert (info.value.scope, info.value.payer) == ("installation", "harness:machine")
    for agent_id in ("a1", "a2", "a3"):
        [spent] = await meter.spent_budgets(agent_id)
        assert (spent.scope, spent.agent_id) == ("installation", None)
        assert spent.harness == "machine"
        assert "agent_id" not in spent.to_data()


async def _refuse(meter: Meter, usage: TokenUsage) -> None:
    with pytest.raises(BudgetExceededError):
        async with meter.call(_spec("a1"), usage):
            pass


async def test_a_refusal_holds_a_budget_for_the_hold_interval(
    providers_env: StartEnv,
) -> None:
    """TASK-164: a refusal that needed more than the rest holds the budget
    for ``HOLD_CHECK_INTERVAL``. After that, the rest of the budget counts
    again, so one large refused call does not stop the agent for the rest
    of the day."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)  # USD 0.15, the rest is USD 0.05
    await _refuse(meter, MILLION_INPUT)
    clock.now += HOLD_CHECK_INTERVAL - timedelta(seconds=1)
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd == Decimal("0.15")
    clock.now += timedelta(seconds=1)
    assert await meter.spent_budgets("a1") == []
    # The large call still does not fit, and its refusal holds again.
    await _refuse(meter, MILLION_INPUT)
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd == Decimal("0.15")


# ------------------------------------------------------- use today (TASK-162)


def _agent_row(conn: sqlite3.Connection, agent_id: str) -> None:
    now = datetime.now(UTC).isoformat()
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, kind, enabled, current_version,"
            " created_at, updated_at)"
            " VALUES (?, ?, 'machine', 1, 1, ?, ?)",
            (agent_id, agent_id, now, now),
        )


async def _usage(env: ProvidersEnv, agent_id: str) -> dict[str, Any]:
    request = make_mocked_request(
        "GET", f"/api/agents/{agent_id}/usage/today", match_info={"agent_id": agent_id}
    )
    response = await UsageApi(env.component).today(request)
    data: dict[str, Any] = json.loads(response.text or "{}")
    return data


async def test_the_use_of_today_sums_the_calls_of_the_agent(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(
        agent_daily_budget_usd=2.0, installation_daily_budget_usd=5.0
    )
    agent, other = "a" * 32, "c" * 32

    def insert(conn: sqlite3.Connection) -> None:
        for agent_id in (agent, other):
            _agent_row(conn, agent_id)

    await env.db.run(insert)
    meter = env.component.meter
    usage = TokenUsage(
        input_tokens=1_000_000,
        cache_read_tokens=400_000,
        output_tokens=2000,
        reasoning_tokens=500,
    )
    for agent_id in (agent, agent, other):
        async with meter.call(_spec(agent_id), usage) as call:
            call.complete(usage)
    data = await _usage(env, agent)
    assert data["agent_id"] == agent
    assert data["day"] == meter.today()
    assert data["usage"] == {
        "model_calls": 2,
        "input_tokens": 2_000_000,
        "cache_read_tokens": 800_000,
        "output_tokens": 4000,
        "reasoning_tokens": 1000,
    }
    state = await meter.budget_state(agent)
    assert data["agent"] == {
        "spent_usd": float(state.spent_usd),
        "reserved_usd": 0.0,
        "budget_usd": 2.0,
    }
    assert data["agent"]["spent_usd"] > 0
    whole = await meter.budget_state("harness:machine")
    assert data["harness"]["kind"] == "machine"
    assert data["harness"]["spent_usd"] == float(whole.spent_usd)
    assert data["harness"]["budget_usd"] == 5.0
    assert data["harness"]["spent_usd"] > data["agent"]["spent_usd"]


# ----------------------------------------- the spend of a week (TASK-210.23)


async def _week(env: ProvidersEnv, agent_id: str) -> dict[str, Any]:
    request = make_mocked_request(
        "GET", f"/api/agents/{agent_id}/usage/week", match_info={"agent_id": agent_id}
    )
    response = await UsageApi(env.component).week(request)
    data: dict[str, Any] = json.loads(response.text or "{}")
    return data


async def _call(meter: Meter, spec: CallSpec, tokens: int) -> None:
    usage = TokenUsage(input_tokens=tokens)
    async with meter.call(spec, usage) as call:
        call.complete(usage)


async def test_the_days_of_the_week_have_the_border_of_the_budget(
    providers_env: StartEnv,
) -> None:
    """A clock change is inside the week: 1 November 2026 has 25 hours in New
    York. The HA calls count from the same midnight."""
    zone = ZoneInfo("America/New_York")
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=5.0)
    agent_id = "a" * 32
    meter = env.component.meter
    await env.db.run(lambda c: _agent_row(c, agent_id))
    for day, hour, minute in ((25, 23, 59), (26, 0, 0), (31, 23, 59)):
        clock.now = datetime(2026, 10, day, hour, minute, tzinfo=zone)
        await _call(meter, _spec(agent_id), 1_000_000)
    clock.now = datetime(2026, 11, 1, 23, 30, tzinfo=zone)
    await _call(meter, _spec(agent_id), 2_000_000)

    def ha(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "INSERT INTO agent_versions (agent_id, version, definition,"
                " change, created_at) VALUES (?, 1, ?, 'create', '2026-01-01')",
                (agent_id, json.dumps(definition())),
            )
            for at, tool in (
                # One minute before and after the midnight of New York.
                ("2026-11-01T03:59:00.000000+00:00", "ha.get_state"),
                ("2026-11-01T04:01:00.000000+00:00", "ha.get_state"),
                ("2026-11-02T04:29:00.000000+00:00", "ha.call_service"),
                ("2026-11-02T04:29:00.000000+00:00", "view.tools/call"),
            ):
                conn.execute(
                    "INSERT INTO tool_audit (created_at, agent_id, agent_version,"
                    " tool, level, request, decision, status)"
                    " VALUES (?, ?, 1, ?, 'read', '{}', 'allowed', 'ok')",
                    (at, agent_id, tool),
                )

    await env.db.run(ha)
    data = await _week(env, agent_id)
    assert [d["day"][5:] for d in data["days"]] == [
        "10-26",
        "10-27",
        "10-28",
        "10-29",
        "10-30",
        "10-31",
        "11-01",
    ]
    assert [d["calls"] for d in data["days"]] == [1, 0, 0, 0, 0, 1, 1]
    assert data["days"][-1]["cost_usd"] == float(
        (await meter.budget_state(agent_id)).spent_usd
    )
    assert data["sources"][-1] == {
        "kind": "home_assistant",
        "name": None,
        "calls": 2,
        "cost_usd": 0.0,
    }


# ------------------------------------------- budgets of all agents (TASK-182)


# ------------------------------ the calls of no agent (TASK-231.6)


def _type_spec(kind: str | None) -> CallSpec:
    model = "text-embedding-3-small"
    return CallSpec(None, "openai", "embedding", model, "openai", harness=kind)


async def test_a_call_of_no_agent_pays_from_the_budget_of_its_type(
    providers_env: StartEnv,
) -> None:
    """text-embedding-3-small costs USD 0.02 per million tokens."""
    env = await providers_env(
        agent_daily_budget_usd=5.0, installation_daily_budget_usd=0.05
    )
    meter = env.component.meter
    async with meter.call(_type_spec("code"), MILLION_INPUT) as call:
        # The reservation counts for the type while the call runs.
        state = await meter.budget_state("harness:code")
        assert state.reserved_usd == Decimal("0.02")
        call.complete(MILLION_INPUT)
    [row] = await env.calls()
    assert (row["agent_id"], row["harness"]) == (None, "code")
    assert (await meter.budget_state("harness:code")).spent_usd == Decimal("0.02")
    assert (await meter.budget_state("harness:machine")).spent_usd == 0


async def test_cancel_during_cost_commit(
    providers_env: StartEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await providers_env()
    meter = env.component.meter
    started = asyncio.Event()
    resume = asyncio.Event()
    original = env.db.run

    async def pause(fn: Any) -> Any:
        started.set()
        await resume.wait()
        return await original(fn)

    async def success() -> None:
        async with meter.call(_spec("a1"), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
            monkeypatch.setattr(env.db, "run", pause)

    task = asyncio.create_task(success())
    await started.wait()
    task.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await env.reservations() == 0
    (row,) = await env.calls()
    assert row["status"] == "ok" and row["cost_pusd"] > 0


async def test_a_call_with_no_agent_and_no_type_sends_no_request(
    providers_env: StartEnv,
) -> None:
    """No paid call is without a budget."""
    env = await providers_env()
    with pytest.raises(ValueError, match="agent type that pays"):
        async with env.component.meter.call(_type_spec(None), MILLION_INPUT):
            pass
    assert env.fake.seen == []
    assert await env.calls() == []
    assert await env.reservations() == 0
