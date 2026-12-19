"""Budget and reservation tests."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import make_mocked_request
from hagent_app.http.errors import ApiError
from hagent_app.inspection.queries import cost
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
from helpers.fake_providers import Reply, fixture, route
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


async def test_the_installation_list_names_each_spent_harness(
    providers_env: StartEnv,
) -> None:
    """TASK-208.6: ``installation_spent`` lists the spent budget of each
    harness, for the link and the HA repair issues. A free budget is not in the list."""
    env = await providers_env(
        agent_daily_budget_usd=5.0, installation_daily_budget_usd=0.20
    )
    meter = env.component.meter
    assert await meter.installation_spent() == []
    # USD 0.15 each: the harness budget of USD 0.20 has room for one call.
    # The refusal of the second call makes the budget spent.
    await _parallel_calls(env, ["a1"])
    assert await meter.installation_spent() == []
    assert await _parallel_calls(env, ["a1"]) == (0, 1, 0)
    [harness] = await meter.installation_spent()
    assert (harness.scope, harness.harness, harness.agent_id) == (
        "installation",
        "machine",
        None,
    )
    assert harness.spent_usd == Decimal("0.15")
    assert harness.to_data()["harness"] == "machine"


async def test_per_agent_budget_override(providers_env: StartEnv) -> None:
    env = await providers_env(agent_budgets_usd={"big": 2.0})
    meter = env.component.meter
    assert await meter.agent_budget_usd("big") == Decimal("2.0")
    assert await meter.agent_budget_usd("other") == Decimal("0.5")
    meter.set_agent_budgets({"other": 0.1})
    with pytest.raises(BudgetExceededError) as info:
        async with meter.call(_spec("other"), MILLION_INPUT):
            pass
    assert info.value.scope == "agent"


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


async def test_start_clears_reservations_of_last_run(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()

    def insert(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO budget_reservations"
            " (created_at, budget_day, agent_id, amount_pusd)"
            " VALUES ('x', '2026-11-14', 'a1', 5)"
        )

    await env.db.run(insert)
    assert await env.component.meter.clear_reservations() == 1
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


async def test_unknown_price_with_reserve_option(providers_env: StartEnv) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01, decision_models=UNPRICED)
    body = fixture("decision-openai")["response"]
    body["answers"] = [{"type": "predicate", "name": "q", "probability": 0.5}]
    env.fake.reply(route("openai", "/decisions"), Reply(json_body=body))
    request = DecisionRequest(
        DecisionModel("openai", "no-such-model"), "x", [YesNoQuestion("q", "?")]
    )
    await env.component.decisions.decide(request, agent_id="a1")
    [row] = await env.calls()
    assert row["cost_source"] == "reserved"
    assert row["cost_pusd"] == row["reserved_pusd"] == 10_000_000_000


# ------------------------------------------------- spent budgets (TASK-131)


async def test_a_refusal_keeps_a_budget_with_a_small_rest_spent(
    providers_env: StartEnv,
) -> None:
    """The rest of the agent budget is above 0 but below the reservation:
    the refusal of the meter keeps the budget spent until it is free."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)  # USD 0.15, the rest is USD 0.05
    assert await meter.spent_budgets("a1") == []
    with pytest.raises(BudgetExceededError) as info:
        async with meter.call(_spec("a1"), MILLION_INPUT):
            pass
    assert (info.value.scope, info.value.payer) == ("agent", "a1")
    [spent] = await meter.spent_budgets("a1")
    assert (spent.scope, spent.agent_id) == ("agent", "a1")
    assert spent.spent_usd == Decimal("0.15")
    assert spent.budget_usd == Decimal("0.2")
    assert spent.needed_usd == Decimal("0.15")
    assert spent.resets_at == datetime(2026, 11, 15, tzinfo=UTC)
    assert spent.to_data() == {
        "scope": "agent",
        "agent_id": "a1",
        "budget_usd": 0.2,
        "spent_usd": 0.15,
        "resets_at": "2026-11-15T00:00:00+00:00",
    }
    # Another agent pays from its own budget.
    assert await meter.spent_budgets("a2") == []
    # A higher budget frees it.
    meter.set_agent_budgets({"a1": 0.30})
    assert await meter.spent_budgets("a1") == []
    meter.set_agent_budgets({})
    assert len(await meter.spent_budgets("a1")) == 1
    # A new budget day frees it too.
    clock.now += timedelta(days=1)
    assert await meter.spent_budgets("a1") == []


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


async def test_freed_reservations_free_a_refused_budget(
    providers_env: StartEnv,
) -> None:
    """A refusal that came from the reservations of running calls ends when
    the calls end and cost less than their reservations."""
    env = await providers_env(agent_daily_budget_usd=0.20)
    meter = env.component.meter
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def hold() -> None:
        async with meter.call(_spec("a1"), MILLION_INPUT) as call:
            entered.set()
            await gate.wait()
            call.complete(TokenUsage(input_tokens=10))

    task = asyncio.create_task(hold())
    await entered.wait()
    with pytest.raises(BudgetExceededError):
        async with meter.call(_spec("a1"), MILLION_INPUT):
            pass
    assert len(await meter.spent_budgets("a1")) == 1
    gate.set()
    await task
    assert await meter.spent_budgets("a1") == []


async def test_a_budget_with_no_rest_is_spent_without_a_refusal(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(agent_daily_budget_usd=0.15)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd is None


async def test_start_clears_every_refusal(providers_env: StartEnv) -> None:
    """TASK-164: the refusals of the last run do not survive a restart, also
    those of today. A new release can change the estimate."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.10)
    meter = env.component.meter
    with pytest.raises(BudgetExceededError):
        async with meter.call(_spec("a1"), MILLION_INPUT):
            pass

    def count(conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT COUNT(*) FROM budget_holds").fetchone()[0])

    assert await env.db.run(count) == 1
    assert len(await meter.spent_budgets("a1")) == 1
    await meter.clear_reservations()
    assert await env.db.run(count) == 0
    assert await meter.spent_budgets("a1") == []


async def _refuse(meter: Meter, usage: TokenUsage) -> None:
    with pytest.raises(BudgetExceededError):
        async with meter.call(_spec("a1"), usage):
            pass


async def test_a_refusal_holds_a_budget_until_a_budget_check(
    providers_env: StartEnv,
) -> None:
    """TASK-164: a refusal that needed more than the rest holds the budget
    until a budget check deletes it. Time alone does not end it. The hold
    is due for a check ``HOLD_CHECK_INTERVAL`` after the refusal."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)  # USD 0.15, the rest is USD 0.05
    await _refuse(meter, MILLION_INPUT)
    clock.now += HOLD_CHECK_INTERVAL - timedelta(seconds=1)
    assert await meter.due_holds() == []
    clock.now += timedelta(seconds=1)
    assert [h.payer for h in await meter.due_holds()] == ["a1"]
    clock.now += timedelta(hours=3)
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd == Decimal("0.15")


async def test_a_budget_check_clears_a_hold_when_the_estimate_fits(
    providers_env: StartEnv,
) -> None:
    """TASK-164: the next call needs less than the rest: the check deletes
    the hold, and the call fits."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    await _refuse(meter, MILLION_INPUT)
    small = TokenUsage(input_tokens=100_000)
    amount, _ = meter.estimate(_spec("a1"), small)
    clock.now += HOLD_CHECK_INTERVAL
    [hold] = await meter.due_holds()
    assert await meter.settle_hold(hold, amount)
    assert await meter.spent_budgets("a1") == []
    assert await meter.due_holds() == []
    async with meter.call(_spec("a1"), small) as call:
        call.complete(small)


async def test_a_budget_check_keeps_a_hold_with_the_new_estimate(
    providers_env: StartEnv,
) -> None:
    """TASK-164: the next call still does not fit: the hold stays with the
    new estimate and the time of the check, so the next check is due one
    interval later."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    await _refuse(meter, TokenUsage(input_tokens=2_000_000))
    clock.now += HOLD_CHECK_INTERVAL
    amount, _ = meter.estimate(_spec("a1"), MILLION_INPUT)
    [hold] = await meter.due_holds()
    assert await meter.settle_hold(hold, amount) is False
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd == Decimal("0.15")

    def held_at(conn: sqlite3.Connection) -> str:
        return str(conn.execute("SELECT held_at FROM budget_holds").fetchone()[0])

    assert await env.db.run(held_at) == clock.now.isoformat()
    assert await meter.due_holds() == []
    clock.now += HOLD_CHECK_INTERVAL
    assert [h.payer for h in await meter.due_holds()] == ["a1"]
    # The old read of the hold no longer matches: the check changes nothing.
    assert await meter.settle_hold(hold, None) is None
    assert len(await meter.spent_budgets("a1")) == 1


async def test_a_budget_check_with_no_estimate_ends_the_hold(
    providers_env: StartEnv,
) -> None:
    """TASK-164: a hold that the app cannot estimate ends at its check."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    await _refuse(meter, MILLION_INPUT)
    clock.now += HOLD_CHECK_INTERVAL
    [hold] = await meter.due_holds()
    assert await meter.settle_hold(hold, None)
    assert await meter.spent_budgets("a1") == []


async def test_a_budget_check_does_not_overwrite_a_newer_refusal(
    providers_env: StartEnv,
) -> None:
    """Review N1: a refusal between the read of the due holds and the
    check sets a newer hold. The check (compare and set on ``held_at``)
    changes nothing, in both outcomes."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    await _refuse(meter, MILLION_INPUT)
    clock.now += HOLD_CHECK_INTERVAL
    [hold] = await meter.due_holds()
    clock.now += timedelta(seconds=1)
    await _refuse(meter, TokenUsage(input_tokens=2_000_000))
    assert await meter.settle_hold(hold, 1) is None
    assert await meter.settle_hold(hold, 10**15) is None
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd == Decimal("0.30")


async def test_a_budget_with_no_rest_gets_no_budget_check(
    providers_env: StartEnv,
) -> None:
    """TASK-164: a budget with no rest stays spent: nothing fits, so its
    hold is never due."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=0.15)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    await _refuse(meter, MILLION_INPUT)
    clock.now += HOLD_CHECK_INTERVAL * 4
    assert await meter.due_holds() == []
    [spent] = await meter.spent_budgets("a1")
    assert spent.needed_usd == Decimal("0.15")


def test_resets_at_uses_the_zone_offset_across_a_clock_change() -> None:
    """The next local midnight takes the offset of that midnight, not the
    offset of now (TASK-131 review): the clocks go back during the night."""
    zone = ZoneInfo("Europe/London")
    now = datetime(2026, 10, 25, 0, 30, tzinfo=zone)  # still +01:00
    fake = SimpleNamespace(_clock=lambda: now)
    reset = Meter.resets_at(fake)  # type: ignore[arg-type]
    assert reset.utcoffset() == timedelta(0)
    assert reset == datetime(2026, 10, 26, 0, 0, tzinfo=UTC)


async def test_a_refusal_names_the_budget_and_its_numbers(
    providers_env: StartEnv,
) -> None:
    # TASK-163: the refusal gives the spend, the open reservations, the
    # budget and the reservation that did not fit, so a stop with money
    # left shows its cause.
    env = await providers_env(
        agent_daily_budget_usd=1.0, installation_daily_budget_usd=0.40
    )
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    held = await meter.reserve(_spec("a2"), 100_000_000_000, priced=True)
    with pytest.raises(BudgetExceededError) as info:
        await meter.reserve(_spec("a3"), 200_000_000_000, priced=True)
    assert (info.value.scope, info.value.payer) == ("installation", "harness:machine")
    assert str(info.value) == (
        "daily budget of the machine harness is spent: 0.15 USD spent and"
        " 0.10 USD reserved of 0.40 USD; the call needs 0.20 USD"
    )
    with pytest.raises(BudgetExceededError) as info:
        await meter.reserve(_spec("a1"), 900_000_000_000, priced=True)
    assert (info.value.scope, info.value.payer) == ("agent", "a1")
    assert str(info.value) == (
        "daily budget of agent a1 is spent: 0.15 USD spent and"
        " 0.00 USD reserved of 1.00 USD; the call needs 0.90 USD"
    )
    assert held.amount_pusd == 100_000_000_000


# ------------------------------------------------------- use today (TASK-162)


def _agent_row(conn: sqlite3.Connection, agent_id: str, parent: str | None) -> None:
    now = datetime.now(UTC).isoformat()
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, kind, enabled, current_version,"
            " created_at, updated_at, parent_agent_id)"
            " VALUES (?, ?, 'machine', 1, 1, ?, ?, ?)",
            (agent_id, agent_id, now, now, parent),
        )


async def _usage(env: ProvidersEnv, agent_id: str) -> dict[str, Any]:
    request = make_mocked_request(
        "GET", f"/api/agents/{agent_id}/usage/today", match_info={"agent_id": agent_id}
    )
    response = await UsageApi(env.component).today(request)
    data: dict[str, Any] = json.loads(response.text or "{}")
    return data


async def test_the_use_of_today_sums_the_agent_and_its_sub_agents(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(
        agent_daily_budget_usd=2.0, installation_daily_budget_usd=5.0
    )
    parent, child, other = "a" * 32, "b" * 32, "c" * 32
    rows: list[tuple[str, str | None]] = [
        (parent, None),
        (child, parent),
        (other, None),
    ]

    def insert(conn: sqlite3.Connection) -> None:
        for agent_id, up in rows:
            _agent_row(conn, agent_id, up)

    await env.db.run(insert)
    meter = env.component.meter
    usage = TokenUsage(
        input_tokens=1_000_000,
        cache_read_tokens=400_000,
        output_tokens=2000,
        reasoning_tokens=500,
    )
    for agent_id in (parent, child, other):
        async with meter.call(_spec(agent_id), usage) as call:
            call.complete(usage)
    data = await _usage(env, parent)
    assert data["agent_id"] == parent
    assert data["day"] == meter.today()
    assert data["usage"] == {
        "model_calls": 2,
        "input_tokens": 2_000_000,
        "cache_read_tokens": 800_000,
        "output_tokens": 4000,
        "reasoning_tokens": 1000,
    }
    state = await meter.budget_state(parent)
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


async def test_the_use_of_an_unknown_agent_is_404(providers_env: StartEnv) -> None:
    env = await providers_env()
    with pytest.raises(ApiError) as err:
        await _usage(env, "d" * 32)
    assert err.value.code == "agent_not_found"
    assert err.value.status == 404


async def test_the_use_of_today_leaves_out_yesterday(
    providers_env: StartEnv,
) -> None:
    """docs/api.md: the use counts today only. A call of yesterday is not in
    the use or in the budgets."""
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=2.0)
    agent_id = "a" * 32
    await env.db.run(lambda c: _agent_row(c, agent_id, None))
    meter = env.component.meter
    usage = TokenUsage(input_tokens=1000, output_tokens=10)
    async with meter.call(_spec(agent_id), usage) as call:
        call.complete(usage)
    clock.now += timedelta(days=1)
    data = await _usage(env, agent_id)
    assert data["day"] == clock.now.date().isoformat()
    assert data["usage"]["model_calls"] == 0
    assert data["usage"]["input_tokens"] == 0
    assert data["agent"]["spent_usd"] == 0.0
    assert data["harness"]["spent_usd"] == 0.0


async def test_the_use_of_a_deleted_agent_is_404(providers_env: StartEnv) -> None:
    env = await providers_env()
    agent_id = "e" * 32

    def insert(conn: sqlite3.Connection) -> None:
        _agent_row(conn, agent_id, None)
        with conn:
            conn.execute(
                "UPDATE agents SET deleted_at = ? WHERE id = ?",
                (datetime.now(UTC).isoformat(), agent_id),
            )

    await env.db.run(insert)
    with pytest.raises(ApiError) as err:
        await _usage(env, agent_id)
    assert err.value.code == "agent_not_found"
    assert err.value.status == 404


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


async def test_the_sources_add_up_to_the_spend_and_to_the_report(
    providers_env: StartEnv,
) -> None:
    """docs/api.md "Spend of an agent this week": the budget, the days and the
    sources are sums of the same calls. A deleted sub-agent counts in all of
    them. The Report tab reads the calls of the agent alone, so it has the
    spend without the source "sub-agents"."""
    env = await providers_env(
        clock=Clock(), agent_daily_budget_usd=5.0, installation_daily_budget_usd=9.0
    )
    parent, child, alone = "a" * 32, "b" * 32, "c" * 32
    gone = "d" * 32

    def agents(conn: sqlite3.Connection) -> None:
        for agent_id, up in (
            (parent, None),
            (child, parent),
            (gone, child),
            (alone, None),
        ):
            _agent_row(conn, agent_id, up)

    await env.db.run(agents)
    meter = env.component.meter
    for agent_id in (parent, child, gone, alone):
        await _call(meter, _spec(agent_id), 1_000_000)
        await _call(meter, _spec(agent_id), 333_333)
        await _call(meter, _spec(agent_id, "gpt-4o"), 100_000)
        embedding = CallSpec(
            agent_id, "openai", "embedding", "text-embedding-3-small", "openai"
        )
        await _call(meter, embedding, 1_000_000)

    def delete(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "UPDATE agents SET deleted_at = '2026-01-01' WHERE id = ?", (gone,)
            )

    await env.db.run(delete)
    for agent_id in (parent, alone):
        data = await _week(env, agent_id)
        spent = float((await meter.budget_state(agent_id)).spent_usd)
        assert spent > 0
        assert data["day"] == meter.today()
        assert len(data["days"]) == 7
        assert data["days"][-1]["day"] == meter.today()
        assert data["days"][-1]["cost_usd"] == spent
        assert [d["calls"] for d in data["days"][:-1]] == [0] * 6
        assert sum(s["cost_usd"] for s in data["sources"]) == pytest.approx(spent)
        kinds = {(s["kind"], s["name"]): s["calls"] for s in data["sources"]}
        below: dict[tuple[str, str | None], int] = (
            {("sub_agents", None): 8} if agent_id == parent else {}
        )
        assert kinds == {
            ("model", "openai/gpt-4o-mini"): 2,
            ("model", "openai/gpt-4o"): 1,
            ("embeddings", None): 1,
            **below,
        }
        assert data["sub_agents"] is (agent_id == parent)
        report = await env.db.run(
            partial(cost, since_day=data["days"][0]["day"], agent_id=agent_id)
        )
        below_usd = sum(
            s["cost_usd"] for s in data["sources"] if s["kind"] == "sub_agents"
        )
        assert (below_usd > 0) is (agent_id == parent)
        assert report["total"]["cost_usd"] == pytest.approx(spent - below_usd)
        assert [d["day"] for d in report["by_day"]] == [data["day"]]


async def test_a_deleted_sub_agent_counts_while_the_week_has_its_spend(
    providers_env: StartEnv,
) -> None:
    clock = Clock()
    env = await providers_env(clock=clock, agent_daily_budget_usd=5.0)
    parent, gone = "a" * 32, "b" * 32

    def agents(conn: sqlite3.Connection) -> None:
        _agent_row(conn, parent, None)
        _agent_row(conn, gone, parent)

    def delete(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "UPDATE agents SET deleted_at = '2026-01-01' WHERE id = ?", (gone,)
            )

    await env.db.run(agents)
    assert (await _week(env, parent))["sub_agents"] is True
    await _call(env.component.meter, _spec(gone), 1_000_000)
    await env.db.run(delete)
    assert (await _week(env, parent))["sub_agents"] is True
    clock.now += timedelta(days=7)
    assert (await _week(env, parent))["sub_agents"] is False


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
    await env.db.run(lambda c: _agent_row(c, agent_id, None))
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


async def test_the_week_of_an_unknown_agent_is_404(providers_env: StartEnv) -> None:
    env = await providers_env()
    with pytest.raises(ApiError) as err:
        await _week(env, "e" * 32)
    assert (err.value.status, err.value.code) == (404, "agent_not_found")


async def test_a_budget_below_the_spend_of_today_refuses_the_next_call(
    providers_env: StartEnv,
) -> None:
    """The text of the /budget panel: a call that runs ends, and the next one
    is refused until the next day or a higher budget."""
    env = await providers_env(clock=Clock(), agent_daily_budget_usd=5.0)
    agent_id = "a" * 32
    await env.db.run(lambda c: _agent_row(c, agent_id, None))
    meter = env.component.meter
    budget: list[float] = [5.0]

    async def lookup(_agent_id: str) -> float:
        return budget[0]

    meter.budget_lookup = lookup
    async with meter.call(_spec(agent_id), MILLION_INPUT) as call:
        budget[0] = 0.01
        call.complete(MILLION_INPUT)
    assert (await meter.budget_state(agent_id)).spent_usd == Decimal("0.15")
    with pytest.raises(BudgetExceededError):
        await _call(meter, _spec(agent_id), 1000)
    budget[0] = 5.0
    await _call(meter, _spec(agent_id), 1000)


# ------------------------------------------- budgets of all agents (TASK-182)


async def _all_usage(env: ProvidersEnv) -> dict[str, Any]:
    request = make_mocked_request("GET", "/api/usage/today")
    response = await UsageApi(env.component).all_today(request)
    data: dict[str, Any] = json.loads(response.text or "{}")
    return data


async def test_the_budgets_of_all_agents_agree_with_the_budget_check(
    providers_env: StartEnv,
) -> None:
    """docs/api.md "Budgets of all agents today": one entry per live agent,
    each equal to the budget state that the budget check uses."""
    env = await providers_env(
        agent_daily_budget_usd=2.0, installation_daily_budget_usd=5.0
    )
    parent, child, other, gone = "a" * 32, "b" * 32, "c" * 32, "d" * 32

    def insert(conn: sqlite3.Connection) -> None:
        for agent_id, up in ((parent, None), (child, parent), (other, None)):
            _agent_row(conn, agent_id, up)
        _agent_row(conn, gone, None)
        with conn:
            conn.execute(
                "UPDATE agents SET deleted_at = ? WHERE id = ?",
                (datetime.now(UTC).isoformat(), gone),
            )

    await env.db.run(insert)
    meter = env.component.meter
    usage = TokenUsage(input_tokens=1_000_000)
    for agent_id in (parent, child):
        async with meter.call(_spec(agent_id), usage) as call:
            call.complete(usage)
    held = await meter.reserve(_spec(other), 100_000_000_000, priced=True)

    data = await _all_usage(env)
    assert data["day"] == meter.today()
    assert data["resets_at"] == meter.resets_at(meter._clock()).isoformat()
    by_id = {a["agent_id"]: a for a in data["agents"]}
    assert set(by_id) == {parent, child, other}
    for agent_id, entry in by_id.items():
        state = await meter.budget_state(agent_id)
        assert entry == {
            "agent_id": agent_id,
            "kind": "machine",
            "spent_usd": float(state.spent_usd),
            "reserved_usd": float(state.reserved_usd),
            "budget_usd": 2.0,
        }
    assert by_id[parent]["spent_usd"] == 2 * by_id[child]["spent_usd"] > 0
    assert by_id[other]["reserved_usd"] == 0.1
    whole = await meter.budget_state("harness:machine")
    assert data["harnesses"]["machine"] == {
        "spent_usd": float(whole.spent_usd),
        "reserved_usd": 0.1,
        "budget_usd": 5.0,
    }
    assert data["harnesses"]["code"]["spent_usd"] == 0.0
    assert "no_agent" not in data
    assert held.amount_pusd == 100_000_000_000


async def test_the_budgets_of_all_agents_with_no_agents(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(installation_daily_budget_usd=5.0)
    data = await _all_usage(env)
    assert data["agents"] == []


async def test_the_budgets_route_gives_the_credit_balance(
    providers_env: StartEnv,
) -> None:
    """TASK-186: ``credit`` is the OpenRouter balance of the credit watcher.
    Before the first read it is unknown, and never low."""
    env = await providers_env(installation_daily_budget_usd=5.0)
    watcher = env.component.credits
    assert watcher is not None
    data = await _all_usage(env)
    assert data["credit"] == watcher.status()
    if data["credit"] is not None:
        assert data["credit"]["balance_usd"] is None
        assert data["credit"]["low"] is False
    assert data["harnesses"]["machine"]["budget_usd"] == 5.0


# ------------------------------ the calls of no agent (TASK-231.6)


def _type_spec(kind: str) -> CallSpec:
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


async def test_a_refused_call_of_no_agent_does_not_hold_the_budget_of_its_type(
    providers_env: StartEnv,
) -> None:
    """A large upload that does not fit must not stop the agents of the type.
    A spent type does not stop the other type."""
    env = await providers_env(
        agent_daily_budget_usd=5.0, installation_daily_budget_usd=0.05
    )
    meter = env.component.meter
    large = TokenUsage(input_tokens=3_000_000)
    with pytest.raises(BudgetExceededError) as info:
        async with meter.call(_type_spec("machine"), large):
            pass
    assert (info.value.scope, info.value.payer) == ("installation", "harness:machine")
    assert "daily budget of the machine harness" in str(info.value)
    assert await env.calls() == []
    # "a1" has no agents row, so it counts as a machine agent.
    assert await meter.spent_budgets("a1") == []
    assert await meter.installation_spent() == []
    async with meter.call(_type_spec("code"), MILLION_INPUT) as call:
        call.complete(TokenUsage(input_tokens=3_000_000))
    # The list names the spent type, also with no code agent (TASK-231.6).
    assert [b.harness for b in await meter.installation_spent()] == ["code"]


async def _refused_text(env: ProvidersEnv, purpose: str = "embedding") -> None:
    """A text of the agent "a1" that costs more than the rest of a budget."""
    with pytest.raises(BudgetExceededError):
        await env.component.embeddings.embed(
            "openai",
            "text-embedding-3-small",
            ["x" * 9_000_000],
            agent_id="a1",
            harness="machine",
            purpose=purpose,
        )


@pytest.mark.parametrize(("agent", "kind"), [(5.0, 0.05), (0.05, 5.0)])
async def test_a_refused_text_of_the_queue_holds_no_budget(
    providers_env: StartEnv, agent: float, kind: float
) -> None:
    """TASK-235: the text of one agent does not fit the budget of its type, or
    its own budget. The turns of the agents can still start."""
    env = await providers_env(
        agent_daily_budget_usd=agent, installation_daily_budget_usd=kind
    )
    meter = env.component.meter
    await _refused_text(env)
    assert await env.calls() == []
    for other in ("a1", "a2"):
        assert await meter.spent_budgets(other) == []
    # A search query is a part of a turn, so its refusal holds the budget.
    await _refused_text(env, "recall")
    assert await meter.spent_budgets("a1") != []


async def test_the_tries_of_the_queue_do_not_delay_the_check_of_a_hold(
    providers_env: StartEnv,
) -> None:
    """TASK-235: the queue tries a refused text again each minute. The check of
    a hold still comes after ``HOLD_CHECK_INTERVAL``."""
    clock = Clock()
    env = await providers_env(
        agent_daily_budget_usd=5.0, installation_daily_budget_usd=0.05, clock=clock
    )
    meter = env.component.meter
    with pytest.raises(BudgetExceededError):
        await meter.reserve(_spec("a2"), 60_000_000_000, priced=True)
    for _ in range(int(HOLD_CHECK_INTERVAL.total_seconds() // 60)):
        clock.now += timedelta(minutes=1)
        await _refused_text(env)
    [hold] = await meter.due_holds()
    assert hold.payer == "harness:machine"
    assert await meter.settle_hold(hold, None)
    assert await meter.spent_budgets("a2") == []


async def test_a_call_of_an_agent_records_no_type(providers_env: StartEnv) -> None:
    """The type of an agent follows from the agent, so a wrong argument
    cannot move its cost to another type."""
    env = await providers_env()
    meter = env.component.meter
    spec = CallSpec(
        "a1",
        "openai",
        "embedding",
        "text-embedding-3-small",
        "openai",
        harness="code",
    )
    async with meter.call(spec, MILLION_INPUT) as call:
        call.complete(MILLION_INPUT)
    [row] = await env.calls()
    assert (row["agent_id"], row["harness"]) == ("a1", None)
    assert (await meter.budget_state("harness:code")).spent_usd == 0


async def test_a_call_with_no_agent_and_no_type_sends_no_request(
    providers_env: StartEnv,
) -> None:
    """No paid call is without a budget."""
    env = await providers_env()
    with pytest.raises(ValueError, match="agent type that pays"):
        await env.component.embeddings.embed(
            "openai", "text-embedding-3-small", ["text"], agent_id=None
        )
    assert env.fake.seen == []
    assert await env.calls() == []
    assert await env.reservations() == 0


async def test_a_refusal_says_if_open_reservations_cause_it(
    providers_env: StartEnv,
) -> None:
    """The embedding queue waits for the end of a running turn, but not for
    the next budget day (TASK-231.6). What an agent can still spend does not
    count the reservations."""
    env = await providers_env(agent_daily_budget_usd=0.20)
    meter = env.component.meter
    async with meter.call(_spec("a1"), MILLION_INPUT) as call:
        with pytest.raises(BudgetExceededError) as info:
            await meter.reserve(_spec("a1"), 150_000_000_000, priced=True)
        assert info.value.reserved
        assert await env.component.agent_budget_left("a1") == Decimal("0.20")
        call.complete(MILLION_INPUT)
    with pytest.raises(BudgetExceededError) as info:
        await meter.reserve(_spec("a1"), 150_000_000_000, priced=True)
    assert not info.value.reserved
    assert await env.component.agent_budget_left("a1") == Decimal("0.05")
