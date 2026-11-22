"""Tests of the flexible review schedule (task-43, design section 14).

The scheduler tests run the real tools component and the real scheduler
against ``FakeHA`` (``test_scheduler.scheduler_env``). A fake router records
each submitted invocation, and ``Clock`` is the clock seam. The end-to-end
test runs the real router, the real turn runner with a scripted model, the
real tool executor and the real scheduler: it proves that the brief reaches
the prompt and that a ``self.set_next_review`` call in a review turn is not
overwritten. No test needs a live HA instance or a provider.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router import store as router_store
from hagent_app.scheduler import SchedulerComponent
from hagent_app.scheduler import store as sched_store
from hagent_app.tools import ToolEnv
from hagent_app.tools.executor import ToolExecutor
from hagent_app.tools.stores import StoreError
from hagent_app.turns import TurnHistory, TurnRunner
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.tools import Harness, harness
from helpers.wait import wait_until
from pydantic import ValidationError
from test_router_test_api import RealTurns
from test_scheduler import Clock, Env, scheduler_env
from test_turns import Models, Script, text, tool

HOUR = 3600
DAY = 86_400
FLEX = {
    "tools__self": True,
    "review": {
        "mode": "flexible",
        "default_interval_seconds": DAY,
        "min_interval_seconds": HOUR,
        "max_interval_seconds": 3 * DAY,
    },
}


@pytest.fixture
def home(fake_ha: FakeHA) -> FakeHA:
    populate(fake_ha)
    return fake_ha


def _fixed_clock() -> Clock:
    clock = Clock()
    clock.fixed = datetime.now(UTC).replace(microsecond=0)
    return clock


def _at(clock: Clock, seconds: float) -> str:
    assert clock.fixed is not None
    return (clock.fixed + timedelta(seconds=seconds)).isoformat()


async def _pending(env: Env, agent: Agent) -> sched_store.NextReview | None:
    return await env.ctx.db.run(lambda c: sched_store.get_next_review(c, agent.id))


async def _set(env: Env, agent: Agent, **args: Any) -> Any:
    result = await env.call(agent, "self.set_next_review", args)
    assert result.ok, result.error
    return result.data


# ------------------------------------------------------------------ AC 1


def test_the_review_section_validates_the_intervals() -> None:
    data = definition(review={"mode": "flexible"})
    loaded = AgentDefinition.from_json(json.dumps(data)).review
    assert loaded.mode == "flexible"
    assert loaded.min_interval_seconds <= loaded.default_interval_seconds
    assert loaded.default_interval_seconds <= loaded.max_interval_seconds
    bad = definition(
        review={
            "mode": "flexible",
            "default_interval_seconds": HOUR,
            "min_interval_seconds": 2 * HOUR,
        }
    )
    with pytest.raises(ValidationError, match="min_interval_seconds <="):
        AgentDefinition.from_json(json.dumps(bad))
    too_small = definition(review={"min_interval_seconds": 60})
    with pytest.raises(ValidationError):
        AgentDefinition.from_json(json.dumps(too_small))
    # An existing cron definition loads unchanged, in mode cron.
    old = AgentDefinition.from_json(json.dumps(definition())).review
    assert (old.mode, old.cron, old.flexible) == ("cron", "0 4 * * *", False)


# ------------------------------------------------------------------ AC 2


async def test_a_flexible_agent_has_one_pending_review_after_the_default(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await wait_until(lambda: env.job(f"review:{agent.id}") is not None)
        job = env.job(f"review:{agent.id}")
        assert job.next_run_time.isoformat() == _at(clock, DAY)
        pending = await _pending(env, agent)
        assert pending is not None
        assert (pending.reason, pending.brief()) == ("default", None)
        # A fire consumes it: the next review is due one default later.
        assert clock.fixed is not None
        clock.fixed += timedelta(days=1)
        await env.scheduler.fire(f"review:{agent.id}")
        [request] = env.router.of("review")
        review = request.data["review"]
        assert review["reason"] == "scheduled"
        assert review["schedule"] == "flexible"
        assert "brief" not in review
        assert review["next_review_at"] == _at(clock, DAY)
        assert env.job(f"review:{agent.id}").next_run_time.isoformat() == _at(
            clock, DAY
        )
        runs = await env.runs(agent)
        assert [(r["source"], r["item_id"], r["status"]) for r in runs] == [
            ("review", None, "submitted")
        ]


async def test_each_review_turn_resets_the_next_review_and_takes_the_brief(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await _set(env, agent, delay_seconds=2 * HOUR, note="watch", data={"n": 1})
        current = await env.agents.get(agent.id)
        assert current is not None
        # The review after a change of instructions runs at once and
        # resets the next review (the router calls the hook).
        changed = await env.scheduler.review_started(
            current,
            {"review": {"reason": "instructions_changed", "epoch": 2}},
            "inv-a",
        )
        assert changed == {
            "review": {
                "reason": "instructions_changed",
                "epoch": 2,
                "next_review_at": _at(clock, DAY),
                "brief": {
                    "written_by": "you, with self.set_next_review",
                    "note": "watch",
                    "data": {"n": 1},
                },
            }
        }
        pending = await _pending(env, agent)
        assert pending is not None
        assert (pending.due_at, pending.reason, pending.brief()) == (
            _at(clock, DAY),
            "default",
            None,
        )
        assert env.job(f"review:{agent.id}").next_run_time.isoformat() == _at(
            clock, DAY
        )
        # An extra review timer of the self tools also resets it.
        extra = await env.scheduler.review_started(
            current, {"schedule": {"id": "x", "type": "timer"}}, "inv-b"
        )
        assert extra is not None
        assert extra["review"]["reason"] == "extra_review"
        # Mode cron: the hook changes nothing.
        cron_agent = await env.agent(tools__self=True)
        assert await env.scheduler.review_started(cron_agent, {}, "inv-c") is None


async def test_a_fired_review_keeps_the_brief_until_its_turn_starts(
    home: FakeHA, tmp_path: Path
) -> None:
    """Review M2: the fire moves the due time; the turn takes the brief."""
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await _set(env, agent, delay_seconds=2 * HOUR, note="watch")
        # The router refuses the review (for example, the agent is off).
        env.router.refuse = "agent_off"
        await env.scheduler.fire(f"review:{agent.id}")
        [request] = env.router.of("review")
        assert "brief" not in request.data["review"]
        pending = await _pending(env, agent)
        assert pending is not None
        assert pending.due_at == _at(clock, DAY)
        assert pending.brief() == {"note": "watch"}
        # The next fired review that starts takes the brief, and keeps the
        # due time that its fire set.
        env.router.refuse = None
        assert clock.fixed is not None
        clock.fixed += timedelta(days=1)
        await env.scheduler.fire(f"review:{agent.id}")
        current = await env.agents.get(agent.id)
        assert current is not None
        data = dict(env.router.of("review")[-1].data)
        taken = await env.scheduler.review_started(current, data, "inv-1")
        assert taken is not None
        assert taken["review"]["brief"]["note"] == "watch"
        # The first fire reset the reason to the default interval.
        assert taken["review"]["reason"] == "scheduled"
        pending = await _pending(env, agent)
        assert pending is not None
        assert pending.due_at == _at(clock, DAY)
        assert pending.brief() is None
        # Review L2: a replay of the same invocation changes nothing.
        assert await env.scheduler.review_started(current, data, "inv-1") is None
        assert await _pending(env, agent) == pending


async def test_an_extra_review_timer_still_works_in_flexible_mode(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **FLEX)
        await env.create(
            agent,
            "schedule",
            {"type": "timer", "delay_seconds": 1, "review": True, "note": "n"},
        )
        # The last review is more than the minimum review interval ago.
        clock.offset = timedelta(hours=2)
        await wait_until(lambda: len(env.router.requests) == 1, 5.0)
        request = env.router.requests[0]
        assert request.source == "review"
        assert request.data["schedule"]["note"] == "n"
        # The flexible review job is still there.
        assert env.job(f"review:{agent.id}") is not None


# ------------------------------------------------------------------ AC 3


async def test_set_next_review_clamps_or_refuses_outside_the_bounds(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        inside = await _set(env, agent, delay_seconds=2 * HOUR, note="boiler")
        assert inside["next_review_at"] == _at(clock, 2 * HOUR)
        assert inside["clamped"] is None
        assert inside["brief"] == {"note": "boiler"}
        assert env.job(f"review:{agent.id}").next_run_time.isoformat() == _at(
            clock, 2 * HOUR
        )
        low = await _set(env, agent, delay_seconds=60)
        assert (low["next_review_at"], low["clamped"]) == (_at(clock, HOUR), "min")
        assert low["requested_at"] == _at(clock, 60)
        high = await _set(env, agent, at=_at(clock, 10 * DAY))
        assert (high["next_review_at"], high["clamped"]) == (
            _at(clock, 3 * DAY),
            "max",
        )
        assert (high["earliest"], high["latest"]) == (
            _at(clock, HOUR),
            _at(clock, 3 * DAY),
        )
        refused = await env.call(
            agent,
            "self.set_next_review",
            {"delay_seconds": 60, "out_of_bounds": "refuse", "note": "x"},
        )
        assert refused.error_code == "out_of_bounds"
        # A refusal keeps the pending review.
        pending = await _pending(env, agent)
        assert pending is not None
        assert (pending.due_at, pending.reason) == (_at(clock, 3 * DAY), "agent")
        # The store checks the mode again (defence in depth).
        cron_agent = await env.agent(tools__self=True)
        with pytest.raises(StoreError, match="not flexible"):
            await env.scheduler.set_next_review(
                cron_agent.id,
                delay_seconds=HOUR,
                at=None,
                note=None,
                data=None,
                out_of_bounds="clamp",
            )
        # Review N4: a time that cannot be converted fails cleanly.
        odd = await env.call(
            agent, "self.set_next_review", {"at": "0001-01-01T00:00:00+05:00"}
        )
        assert odd.error_code == "invalid_time", odd.error


async def test_the_agent_cannot_put_its_reviews_off_for_ever(
    home: FakeHA, tmp_path: Path
) -> None:
    """Review M1: the latest time also counts from the last review."""
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        start = _at(clock, 0)
        await _set(env, agent, delay_seconds=3 * DAY)
        assert clock.fixed is not None
        clock.fixed += timedelta(days=2)
        # Now plus the maximum is 5 days after the last review: too late.
        later = await _set(env, agent, delay_seconds=3 * DAY)
        assert later["clamped"] == "max"
        assert later["latest"] == _at(clock, DAY)
        assert later["next_review_at"] == _at(clock, DAY)
        refused = await env.call(
            agent,
            "self.set_next_review",
            {"delay_seconds": 2 * DAY, "out_of_bounds": "refuse"},
        )
        assert refused.error_code == "out_of_bounds"
        read = await env.call(agent, "self.get_next_review", {})
        assert read.data["last_review_at"] == start
        assert read.data["latest_at"] == _at(clock, DAY)
        # A smaller maximum also moves an agent time to last review + max.
        agent = await env.update(agent, review__max_interval_seconds=2 * DAY)

        async def moved() -> bool:
            pending = await _pending(env, agent)
            return pending is not None and pending.due_at == _at(clock, 0)

        await _eventually(moved)


async def test_an_extra_review_respects_the_minimum_review_interval(
    home: FakeHA, tmp_path: Path
) -> None:
    """Review L1: in mode flexible, a review timer that comes less than
    review.min_interval_seconds after the last review is skipped."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=60, **FLEX)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 120, "review": True}
        )
        await env.scheduler.fire(f"item:{timer}")
        assert env.router.requests == []
        runs = await env.runs(agent)
        assert [(r["status"], r["source"]) for r in runs] == [
            ("skipped_min_interval", "review")
        ]
        # A plain schedule timer of the same agent is not a review: it runs.
        plain = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 120}
        )
        await env.scheduler.fire(f"item:{plain}")
        assert [r.source for r in env.router.requests] == ["schedule"]


async def test_rows_of_agents_that_are_not_live_go_on_start(
    home: FakeHA, tmp_path: Path
) -> None:
    """Review N3."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**FLEX)
        await wait_until(lambda: env.job(f"review:{agent.id}") is not None)
        await env.scheduler.stop()
        await env.agents.delete(agent.id, "delete")
        assert await _pending(env, agent) is not None
    async with scheduler_env(home, tmp_path) as env:
        assert await _pending(env, agent) is None


# ------------------------------------------------------------------ AC 4


async def test_the_agent_reads_its_next_review_and_brief(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await _set(env, agent, delay_seconds=5 * HOUR, note="n", data={"a": [1]})
        read = await env.call(agent, "self.get_next_review", {})
        assert read.ok, read.error
        assert read.data == {
            "agent_id": agent.id,
            "enabled": True,
            "mode": "flexible",
            "default_interval_seconds": DAY,
            "min_interval_seconds": HOUR,
            "max_interval_seconds": 3 * DAY,
            "next_review_at": _at(clock, 5 * HOUR),
            "reason": "agent",
            "set_at": _at(clock, 0),
            "last_review_at": _at(clock, 0),
            "latest_at": _at(clock, 3 * DAY),
            "brief": {"note": "n", "data": {"a": [1]}},
        }
        cron_agent = await env.agent(tools__self=True, review__cron="30 3 * * *")
        await wait_until(lambda: env.job(f"review:{cron_agent.id}") is not None)
        cron = await env.call(cron_agent, "self.get_next_review", {})
        assert cron.data["mode"] == "cron"
        assert cron.data["cron"] == "30 3 * * *"
        assert cron.data["next_review_at"].endswith("03:30:00+00:00")
        # The agent-set review fires with the reason and the brief.
        await env.scheduler.fire(f"review:{agent.id}")
        review = env.router.of("review")[-1].data["review"]
        assert review["reason"] == "agent_set"
        # The brief waits in the row until the review turn starts.
        assert "brief" not in review
        pending = await _pending(env, agent)
        assert pending is not None
        assert pending.brief() == {"note": "n", "data": {"a": [1]}}


# ----------------------------------------------- restart and missed runs


async def test_the_pending_review_survives_a_restart(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await _set(env, agent, delay_seconds=6 * HOUR, note="keep", data={"k": 2})
    assert clock.fixed is not None
    clock.fixed += timedelta(hours=1)
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        job = env.job(f"review:{agent.id}")
        assert job is not None
        assert job.next_run_time.isoformat() == _at(clock, 5 * HOUR)
        read = await env.call(agent, "self.get_next_review", {})
        assert read.data["reason"] == "agent"
        assert read.data["brief"] == {"note": "keep", "data": {"k": 2}}
        assert env.router.requests == []


@pytest.mark.parametrize(
    ("late", "fires"),
    [(timedelta(minutes=1), True), (timedelta(minutes=20), False)],
)
async def test_a_missed_flexible_review_follows_the_missed_run_policy(
    home: FakeHA, tmp_path: Path, late: timedelta, fires: bool
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await _set(env, agent, delay_seconds=2 * HOUR, note="late")
    due = _at(clock, 2 * HOUR)
    assert clock.fixed is not None
    clock.fixed = clock.fixed + timedelta(hours=2) + late
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        runs = await env.runs(agent)
        pending = await _pending(env, agent)
        assert pending is not None
        # Both ways, the next review is due one default after the start.
        assert pending.due_at == _at(clock, DAY)
        assert pending.reason == "default"
        assert env.job(f"review:{agent.id}").next_run_time.isoformat() == _at(
            clock, DAY
        )
        if fires:
            [request] = env.router.of("review")
            assert request.data["review"]["due_at"] == due
            assert [r["status"] for r in runs] == ["submitted"]
            # The fake router runs no turn, so the brief still waits.
            assert pending.brief() == {"note": "late"}
        else:
            assert env.router.requests == []
            assert [(r["status"], r["due_at"]) for r in runs] == [
                ("skipped_missed", due)
            ]
            # The brief waits for the next review.
            assert pending.brief() == {"note": "late"}


# ---------------------------------------------------- definition changes


async def test_a_definition_change_keeps_or_moves_the_pending_review(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = _fixed_clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**FLEX)
        await _set(env, agent, delay_seconds=2 * DAY, note="n")

        async def due() -> str | None:
            pending = await _pending(env, agent)
            return None if pending is None else pending.due_at

        # A change of another field moves nothing.
        agent = await env.update(agent, budget__max_tool_calls=30)
        await asyncio.sleep(0.05)
        assert await due() == _at(clock, 2 * DAY)
        # A smaller maximum moves an agent-set time inside the new bounds.
        agent = await env.update(agent, review__max_interval_seconds=DAY)

        async def moved() -> bool:
            return await due() == _at(clock, DAY)

        await _eventually(moved)
        # Mode cron: the pending review goes and the cron job comes back.
        agent = await env.update(agent, review__mode="cron")

        async def gone() -> bool:
            return await due() is None

        await _eventually(gone)
        await wait_until(
            lambda: env.job(f"review:{agent.id}").name.startswith("review 0 4")
        )
        # Reviews off: no job.
        agent = await env.update(agent, review__enabled=False)
        await wait_until(lambda: env.job(f"review:{agent.id}") is None)


async def _eventually(check: Any, limit: float = 4.0) -> None:
    async with asyncio.timeout(limit):
        while not await check():  # noqa: ASYNC110 - polls the database
            await asyncio.sleep(0.01)


async def test_deleting_an_agent_deletes_its_pending_review(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**FLEX)
        await wait_until(lambda: env.job(f"review:{agent.id}") is not None)
        await env.agents.delete(agent.id, "delete")
        await wait_until(lambda: env.job(f"review:{agent.id}") is None)

        async def gone() -> bool:
            return await _pending(env, agent) is None

        await _eventually(gone)


# ------------------------------------------- end to end through the router


@dataclass
class E2E:
    h: Harness
    chat: Script
    router: RouterComponent
    scheduler: SchedulerComponent


@pytest.fixture
async def e2e(tmp_path: Path) -> AsyncIterator[E2E]:
    async with harness(tmp_path) as h:
        chat = Script()
        history = TurnHistory(h.db)
        router_box: list[RouterComponent] = []

        class Box:
            async def submit(self, request: InvocationRequest) -> Any:
                return await router_box[0].submit(request)

        scheduler = SchedulerComponent(Box())
        env = ToolEnv(
            ha=h.client,
            states=h.states,
            registry=h.registry,
            agent_state=scheduler.state_store,
            reviews=scheduler,
        )
        executor = ToolExecutor(env, h.audit)
        runner = TurnRunner(lambda: executor, history, Models(chat))
        router = RouterComponent(RealTurns(runner, history))
        router.review_hook = scheduler.review_started
        router_box.append(router)
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={"scheduler": {"timezone": "UTC"}},
        )
        ctx = AppContext(config, h.db, h.client, h.states, "test-review-e2e")
        await router.start(ctx)
        await scheduler.start(ctx)
        try:
            yield E2E(h, chat, router, scheduler)
        finally:
            await scheduler.stop()
            await router.stop()
            await runner.close()


async def test_the_brief_reaches_the_prompt_and_a_set_in_the_review_stays(
    e2e: E2E,
) -> None:
    agent = await e2e.h.agent(**FLEX)
    await e2e.scheduler.set_next_review(
        agent.id,
        delay_seconds=2 * HOUR,
        at=None,
        note="watch the boiler",
        data={"limit": 21},
        out_of_bounds="clamp",
    )
    # The review turn moves the next review again, with a new brief.
    e2e.chat.replies = [
        tool("self.set_next_review", {"delay_seconds": 5 * HOUR, "note": "after"}),
        text("Reviewed."),
    ]
    await e2e.scheduler.fire(f"review:{agent.id}")
    await wait_until(lambda: len(e2e.chat.calls) == 2, 5.0)
    prompt = e2e.chat.calls[0].user_prompt
    assert "watch the boiler" in prompt
    # Review N6: the prompt marks the brief as written by the agent itself.
    assert "you, with self.set_next_review" in prompt
    assert '"limit":21' in prompt
    assert '"reason":"agent_set"' in prompt

    async def agent_set() -> bool:
        view = await e2e.scheduler.next_review(agent.id)
        return bool(view.get("brief") == {"note": "after"})

    await _eventually(agent_set)
    # Review L2: the invocation row keeps the review data of the hook, so
    # Inspect shows it and a replay of the job does not take the brief again.
    runs = await e2e.h.db.run(lambda c: sched_store.list_runs(c, agent.id))
    invocation_id = runs[-1]["invocation_id"]
    row = await e2e.h.db.run(lambda c: router_store.get(c, invocation_id))
    assert row is not None
    stored = row["request"]["data"]["review"]
    assert stored["brief"]["note"] == "watch the boiler"
    assert stored["reason"] == "agent_set"
    view = await e2e.scheduler.next_review(agent.id)
    assert view["reason"] == "agent"
    due = datetime.fromisoformat(view["next_review_at"])
    expected = datetime.now(UTC) + timedelta(hours=5)
    assert abs((due - expected).total_seconds()) < 60

    # A manual review (or a review after an instruction change) takes the
    # brief, shows its reason, and resets the next review to the default.
    e2e.chat.replies = [text("Reviewed again.")]
    result = await e2e.router.invoke(
        InvocationRequest(agent.id, "review", data={"review": {"reason": "manual"}})
    )
    assert result.status == "ok", result
    prompt = e2e.chat.calls[2].user_prompt
    assert '"reason":"manual"' in prompt
    assert '"note":"after"' in prompt
    assert '"next_review_at"' in prompt
    view = await e2e.scheduler.next_review(agent.id)
    assert (view["reason"], view["brief"]) == ("default", None)
    due = datetime.fromisoformat(view["next_review_at"])
    assert abs((due - (datetime.now(UTC) + timedelta(days=1))).total_seconds()) < 60

    # A test invocation (a dry run) never consumes the pending review.
    e2e.chat.replies = [text("Test.")]
    await e2e.router.test(agent.id, text="Is all well?")
    assert await e2e.scheduler.next_review(agent.id) == view
