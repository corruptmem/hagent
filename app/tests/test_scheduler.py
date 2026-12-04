"""Tests of the scheduler (task-15): schedules, wake-ups and subscriptions.

The tests run the real tools component and the real scheduler against
``FakeHA`` with the sample home. A fake router records each submitted
invocation. ``Clock`` is the clock seam: the tests move it to simulate an
app that was stopped while a schedule was due. No test needs a live HA
instance or a provider.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.service import AgentService
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.ha import HAClient
from hagent_app.http.events import ChangeEvents
from hagent_app.router import InvocationRequest, InvocationResult, RouterNotRunningError
from hagent_app.scheduler import SchedulerComponent, contains_secret, redact
from hagent_app.scheduler import store as sched_store
from hagent_app.scheduler.cron import cron_trigger, min_gap_seconds
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.wait import wait_until

HEX = "0123456789abcdef" * 2
READ_HALL = {
    "tools__self": True,
    "tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}},
}
CONTROL_HALL = {
    "tools__self": True,
    "tools__ha": {"level": "control", "scope": {"entities": ["light.hall"]}},
}

# ------------------------------------------------------------------ fakes


class Clock:
    """The clock seam: real time plus an offset, or a fixed time."""

    def __init__(self) -> None:
        self.offset = timedelta()
        self.fixed: datetime | None = None

    def __call__(self) -> datetime:
        if self.fixed is not None:
            return self.fixed
        return datetime.now(UTC) + self.offset


@dataclass
class FakeHandle:
    invocation_id: str
    future: asyncio.Future[InvocationResult]

    async def result(self) -> InvocationResult:
        return await self.future


@dataclass
class FakeRouter:
    """Records each request. ``refuse`` sets an error code for the result.

    ``deliver`` sends a result to the result listeners, as the router does
    when an invocation ends.
    """

    requests: list[InvocationRequest] = field(default_factory=list)
    refuse: str | None = None
    down: bool = False
    listeners: list[Callable[[InvocationResult], None]] = field(default_factory=list)

    def add_result_listener(self, listener: Callable[[InvocationResult], None]) -> None:
        self.listeners.append(listener)

    def deliver(self, result: InvocationResult) -> None:
        for listener in self.listeners:
            listener(result)

    async def submit(self, request: InvocationRequest) -> FakeHandle:
        if self.down:
            msg = "the router is not running"
            raise RouterNotRunningError(msg)
        self.requests.append(request)
        invocation_id = uuid.uuid4().hex
        future: asyncio.Future[InvocationResult] = (
            asyncio.get_running_loop().create_future()
        )
        future.set_result(
            InvocationResult(
                invocation_id,
                request.agent_id,
                "error" if self.refuse else "ok",
                error_code=self.refuse,
            )
        )
        return FakeHandle(invocation_id, future)

    def of(self, source: str) -> list[InvocationRequest]:
        return [r for r in self.requests if r.source == source]


@dataclass
class Env:
    ha: FakeHA
    ctx: AppContext
    tools: ToolsComponent
    scheduler: SchedulerComponent
    router: FakeRouter
    agents: AgentService
    clock: Clock

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("name", f"Agent {uuid.uuid4().hex[:6]}")
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def update(self, agent: Agent, **changes: Any) -> Agent:
        """Save the current definition with changes (``__`` names a nested key)."""
        current = await self.agents.get(agent.id)
        data = json.loads(current.definition.model_dump_json(by_alias=True))
        for key, value in changes.items():
            target = data
            *parents, last = key.split("__")
            for part in parents:
                target = target.setdefault(part, {})
            target[last] = value
        return await self.agents.update(
            agent.id, AgentDefinition.from_json(json.dumps(data))
        )

    async def call(
        self, agent: Agent, tool: str, args: Mapping[str, Any]
    ) -> ToolResult:
        current = await self.agents.get(agent.id)
        ctx = ToolContext(current, invocation_id="inv-1")
        return await self.tools.executor().execute(ctx, tool, args)

    async def create(self, agent: Agent, kind: str, spec: Mapping[str, Any]) -> str:
        result = await self.call(agent, "self.create", {"kind": kind, "spec": spec})
        assert result.ok, result.error
        return str(result.data["item_id"])

    async def runs(self, agent: Agent) -> list[dict[str, Any]]:
        return await self.ctx.db.run(lambda c: sched_store.list_runs(c, agent.id))

    async def events(self, agent: Agent) -> list[dict[str, Any]]:
        return await self.ctx.db.run(lambda c: sched_store.list_events(c, agent.id))

    def job(self, job_id: str) -> Any:
        scheduler = self.scheduler._scheduler
        assert scheduler is not None
        return scheduler.get_job(job_id)


@asynccontextmanager
async def scheduler_env(
    ha: FakeHA,
    tmp_path: Path,
    *,
    clock: Clock | None = None,
    router: FakeRouter | None = None,
) -> AsyncIterator[Env]:
    config = Config(
        ha_url=ha.url,
        ha_token=ha.token,
        data_dir=tmp_path,
        port=0,
        options={"scheduler": {"timezone": "UTC", "own_write_hold_seconds": 1.0}},
    )
    events = ChangeEvents()
    tools = ToolsComponent(events)
    router = router or FakeRouter()
    clock = clock or Clock()
    scheduler = SchedulerComponent(router, tools, events, clock=clock)
    tools.agent_state = scheduler.state_store
    tools.calls = scheduler.calls
    client = HAClient(ha.url, ha.token, backoff_initial=0.05, backoff_max=0.1)
    app = App(config, [tools, scheduler], client=client)
    ctx = await app.start()
    try:
        registry = tools.registry
        assert registry is not None
        await wait_until(lambda: ctx.states.ready and not registry.stale)
        yield Env(
            ha, ctx, tools, scheduler, router, AgentService(ctx.db, events), clock
        )
    finally:
        await app.stop()


async def eventually(check: Callable[[], Awaitable[bool]], limit: float = 10.0) -> None:
    """Poll the async ``check`` until it is true. Fail after ``limit`` seconds.

    The limit is 10 s, as in ``helpers.wait``: parallel runs share the CPU.
    """
    async with asyncio.timeout(limit):
        while not await check():  # noqa: ASYNC110 - polls the database
            await asyncio.sleep(0.01)


@pytest.fixture
def home(fake_ha: FakeHA) -> FakeHA:
    populate(fake_ha)
    return fake_ha


# ------------------------------------------------------------- AC 1


async def test_schedules_and_subscriptions_persist_across_a_restart(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 3600}
        )
        cron = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 * * *"}
        )
        sub = await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        before = await env.call(agent, "self.list", {"kind": "schedule"})
        assert before.ok
        next_runs = {i["item_id"]: i["next_run_at"] for i in before.data}
        assert next_runs[timer] is not None
        assert next_runs[cron] is not None
        assert next_runs[cron].endswith("04:00:00+00:00")

    async with scheduler_env(home, tmp_path) as env:
        after = await env.call(agent, "self.list", {"kind": "schedule"})
        assert {i["item_id"]: i["next_run_at"] for i in after.data} == next_runs
        subs = await env.call(agent, "self.list", {"kind": "subscription"})
        assert [i["item_id"] for i in subs.data] == [sub]
        # The restored subscription receives events again.
        await home.set_state("light.hall", "off")
        await wait_until(lambda: len(env.router.of("event")) == 1, 4.0)
        request = env.router.of("event")[0]
        assert request.caller == {"subscription_id": sub}
        assert request.data["changes"][0]["entity_id"] == "light.hall"


async def test_a_timer_fires_through_apscheduler(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        timer = await env.create(
            agent,
            "schedule",
            {"type": "timer", "delay_seconds": 1, "note": "check", "data": {"a": 1}},
        )
        await wait_until(lambda: len(env.router.requests) == 1, 5.0)
        request = env.router.requests[0]
        assert request.source == "schedule"
        assert request.caller == {"schedule_id": timer}
        assert request.data["schedule"]["note"] == "check"
        assert request.data["data"] == {"a": 1}
        # A timer runs once; the app then deletes it.
        await wait_until(lambda: env.job(f"item:{timer}") is None)
        listed = await env.call(agent, "self.list", {"kind": "schedule"})
        assert listed.data == []
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted"]


async def test_a_review_timer_is_a_schedule_invocation_with_review_data(
    home: FakeHA, tmp_path: Path
) -> None:
    """``review: true`` only adds ``data.review`` (task-59)."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 1, "review": True}
        )
        await wait_until(lambda: len(env.router.requests) == 1, 5.0)
        request = env.router.requests[0]
        assert request.source == "schedule"
        assert request.data["review"] == {"reason": "schedule"}
        assert request.data["schedule"]["type"] == "timer"
        assert request.review == "schedule"


# ------------------------------------------------------------- AC 2


async def test_max_schedules_counts_schedules_and_subscriptions(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__max_schedules=2, **READ_HALL)
        await env.create(agent, "schedule", {"type": "cron", "cron": "0 4 * * *"})
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        result = await env.call(
            agent,
            "self.create",
            {"kind": "schedule", "spec": {"type": "cron", "cron": "0 5 * * *"}},
        )
        assert result.error_code == "limit_reached"
        listed = await env.call(agent, "self.list", {"kind": "schedule"})
        assert len(listed.data) == 1


@pytest.mark.parametrize(
    ("spec", "code"),
    [
        ({"type": "cron", "cron": "* * * * *"}, "min_interval"),
        ({"type": "cron", "cron": "0,1 * * * *"}, "min_interval"),
        ({"type": "cron", "cron": "0 0 30 2 *"}, "never_fires"),
        ({"type": "timer", "delay_seconds": 60}, "min_interval"),
    ],
)
async def test_min_interval_is_enforced_on_create(
    home: FakeHA, tmp_path: Path, spec: dict[str, Any], code: str
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=120, **READ_HALL)
        result = await env.call(
            agent, "self.create", {"kind": "schedule", "spec": spec}
        )
        assert result.error_code == code
        ok = await env.call(
            agent,
            "self.create",
            {"kind": "schedule", "spec": {"type": "cron", "cron": "*/5 * * * *"}},
        )
        assert ok.ok, ok.error


async def test_a_timer_at_a_time_too_soon_is_refused(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        soon = (datetime.now(UTC) + timedelta(seconds=10)).isoformat()
        result = await env.call(
            agent,
            "self.create",
            {"kind": "schedule", "spec": {"type": "timer", "at": soon}},
        )
        assert result.error_code == "min_interval"


async def test_two_crons_in_the_same_minute_both_run(
    home: FakeHA, tmp_path: Path
) -> None:
    """Task-51.3: the second run waits for scheduling.min_interval_seconds.

    A further fire of the waiting item joins it (one waiting run for each
    item, with the count of due times). The waiting run keeps its item ID,
    due time and note, and scheduler_runs records it as deferred.
    """
    async with scheduler_env(home, tmp_path) as env:
        # Real time plus an offset: APScheduler computes the next regular
        # due times in real time. The crons are rare, so that no regular
        # due time comes within the wait.
        due = datetime.now(UTC).replace(second=0, microsecond=0)
        waits: list[float] = []
        release = asyncio.Event()

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            await release.wait()

        env.scheduler.sleep = sleep
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        quarter = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 1 1 *"}
        )
        review = await env.create(
            agent,
            "schedule",
            {"type": "cron", "cron": "0 4 2 1 *", "note": "deep review"},
        )
        await env.scheduler.fire(f"item:{quarter}", due=due)
        await env.scheduler.fire(f"item:{review}", due=due)
        await env.scheduler.fire(f"item:{review}", due=due)
        assert len(env.router.requests) == 1
        await eventually(lambda: _true(len(waits) == 1))
        assert 60 <= waits[0] <= 62
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted", "deferred"]

        env.clock.offset += timedelta(seconds=61)
        release.set()
        await eventually(lambda: _true(len(env.router.requests) == 2))
        second = env.router.requests[1]
        assert second.data["schedule"]["id"] == review
        assert second.data["schedule"]["note"] == "deep review"
        assert second.data["schedule"]["due_at"] == due.isoformat()
        # The two fires of the review item count as two due times.
        assert second.data["schedule"]["missed_count"] == 2
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted", "deferred", "submitted"]


async def test_waiting_runs_go_in_the_order_of_their_due_times(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        start = datetime.now(UTC)

        async def sleep(seconds: float) -> None:
            env.clock.offset += timedelta(seconds=seconds)

        env.scheduler.sleep = sleep
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        a, b, c = [
            await env.create(agent, "schedule", {"type": "cron", "cron": "0 4 1 1 *"})
            for _ in range(3)
        ]
        await env.scheduler.fire(f"item:{a}", due=start)
        # c is due before b, but fires after it.
        await env.scheduler.fire(f"item:{b}", due=start + timedelta(seconds=2))
        await env.scheduler.fire(f"item:{c}", due=start + timedelta(seconds=1))
        await eventually(lambda: _true(len(env.router.requests) == 3))
        order = [r.data["schedule"]["id"] for r in env.router.requests]
        assert order == [a, c, b]


async def test_a_run_whose_next_regular_run_comes_first_does_not_wait(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        # Real time: the job of a minute cron is due within 60 seconds.
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        first = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 * * *"}
        )
        minutely = await env.create(
            agent, "schedule", {"type": "cron", "cron": "* * * * *"}
        )
        await env.scheduler.fire(f"item:{first}")
        await env.scheduler.fire(f"item:{minutely}")
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted", "skipped_min_interval"]
        assert len(env.router.requests) == 1


async def test_a_waiting_timer_is_kept_until_it_runs(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:

        async def sleep(seconds: float) -> None:
            env.clock.offset += timedelta(seconds=seconds)

        env.scheduler.sleep = sleep
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        first = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )
        second = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 601}
        )
        await env.scheduler.fire(f"item:{first}")
        await env.scheduler.fire(f"item:{second}")
        # It waits, and its item stays until the waiting run fires.
        await eventually(lambda: _true(len(env.router.requests) == 2))
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted", "deferred", "submitted"]
        # Each timer runs once, then goes.
        assert await env.scheduler.get_item(second) is None


async def _true(value: bool) -> bool:
    return value


async def test_debounce_merges_changes_and_the_definition_is_a_floor(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0.4, **READ_HALL)
        sub = await env.create(
            agent, "subscription", {"entity_ids": ["light.hall"], "debounce_seconds": 0}
        )
        listed = await env.call(agent, "self.list", {"kind": "subscription"})
        assert listed.data[0]["debounce_seconds"] == 0.4
        for value in ("off", "on", "off"):
            await home.set_state("light.hall", value)
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        await asyncio.sleep(0.6)
        assert len(env.router.requests) == 1
        data = env.router.requests[0].data
        assert data["subscription"]["id"] == sub
        assert data["count"] == 3
        assert [c["new_state"]["state"] for c in data["changes"]] == [
            "off",
            "on",
            "off",
        ]
        rows = await env.events(agent)
        assert len(rows) == 3
        assert {r["outcome"] for r in rows} == {"delivered"}
        assert len({r["invocation_id"] for r in rows}) == 1


async def test_a_report_with_the_same_value_triggers_no_subscription(
    home: FakeHA, tmp_path: Path
) -> None:
    """Task-41: last_reported moves, but a report is not a change."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        before = env.ctx.states.get("light.hall")
        assert before is not None
        await asyncio.sleep(0.01)
        await home.set_state("light.hall", before.state, dict(before.attributes))
        await env.ctx.states.refresh_reported()
        # A state_reported event from another source changes nothing either.
        reported = env.ctx.states.get("light.hall")
        assert reported is not None
        assert reported.last_reported > before.last_reported
        await home.fire_event(
            "state_reported",
            {"entity_id": "light.hall", "new_state": dict(home.states["light.hall"])},
        )
        await asyncio.sleep(0.3)
        assert env.router.requests == []
        assert await env.events(agent) == []
        # A real change still arrives, alone.
        await home.set_state("light.hall", "on" if before.state == "off" else "off")
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        assert env.router.requests[0].data["count"] == 1


async def test_a_delivered_state_has_the_three_times(
    home: FakeHA, tmp_path: Path
) -> None:
    """Task-141: old_state and new_state carry the times of a state read."""
    times = ("last_changed", "last_updated", "last_reported")
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        # Give the entity a full HA state first, then take its times.
        await home.set_state("light.hall", "off", {"brightness": 10})
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        env.router.requests.clear()
        before = dict(home.states["light.hall"])
        await asyncio.sleep(0.01)
        # An attribute-only update: last_changed stays, last_updated moves.
        attributes = {**before["attributes"], "brightness": 99}
        await home.set_state("light.hall", before["state"], attributes)
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        change = env.router.requests[0].data["changes"][0]
        old, new = change["old_state"], change["new_state"]
        assert {k: old[k] for k in times} == {k: before[k] for k in times}
        assert set(new) == {"state", "attributes", *times}
        after = home.states["light.hall"]
        assert {k: new[k] for k in times} == {k: after[k] for k in times}
        assert new["last_changed"] == before["last_changed"]
        assert new["last_updated"] > before["last_updated"]
        # A removed entity has no new state.
        await home.remove_state("light.hall")
        await wait_until(lambda: len(env.router.requests) == 2, 4.0)
        gone = env.router.requests[1].data["changes"][0]
        assert gone["new_state"] is None
        assert gone["old_state"]["last_reported"] == after["last_reported"]


async def test_a_delivered_state_without_last_reported_uses_last_updated(
    home: FakeHA, tmp_path: Path
) -> None:
    """HA before 2024.3 sends no last_reported, as in the state cache."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        stamp = datetime.now(UTC).isoformat()
        await home.fire_event(
            "state_changed",
            {
                "entity_id": "light.hall",
                "old_state": None,
                "new_state": {
                    "entity_id": "light.hall",
                    "state": "on",
                    "attributes": {},
                    "last_changed": stamp,
                    "last_updated": stamp,
                },
            },
        )
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        change = env.router.requests[0].data["changes"][0]
        assert change["old_state"] is None
        assert change["new_state"] == {
            "state": "on",
            "attributes": {},
            "last_changed": stamp,
            "last_updated": stamp,
            "last_reported": stamp,
        }


async def test_a_longer_spec_debounce_wins(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0.1, **READ_HALL)
        await env.create(
            agent,
            "subscription",
            {"entity_ids": ["light.hall"], "debounce_seconds": 30},
        )
        listed = await env.call(agent, "self.list", {"kind": "subscription"})
        assert listed.data[0]["debounce_seconds"] == 30


# --------------------------------------------------------- AC 3 and 4


async def test_own_writes_are_ignored_and_history_marks_the_origin(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **CONTROL_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        home.states["light.hall"]["state"] = "off"
        result = await env.call(
            agent,
            "ha.call_service",
            {
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.hall"},
            },
        )
        assert result.ok, result.error
        own_context = result.data["context_id"]
        tracker = env.scheduler.tracker
        assert tracker is not None
        await wait_until(lambda: tracker.held == 0)
        await asyncio.sleep(0.2)
        assert env.router.requests == []
        # A person changes the light: the agent receives it as external.
        await home.set_state("light.hall", "off")
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        change = env.router.requests[0].data["changes"][0]
        assert change["origin"] == "external"
        assert change["own"] is False
        rows = await env.events(agent)
        assert [(r["outcome"], r["origin"]) for r in rows] == [
            ("own_write", "agent"),
            ("delivered", "external"),
        ]
        assert rows[0]["origin_agent_id"] == agent.id
        assert rows[0]["context_id"] == own_context
        assert rows[1]["origin_agent_id"] is None


async def test_include_own_writes_delivers_them_marked_as_agent(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **CONTROL_HALL)
        await env.create(
            agent,
            "subscription",
            {"entity_ids": ["light.hall"], "include_own_writes": True},
        )
        home.states["light.hall"]["state"] = "off"
        await env.call(
            agent,
            "ha.call_service",
            {
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.hall"},
            },
        )
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        change = env.router.requests[0].data["changes"][0]
        assert change["origin"] == "agent"
        assert change["own"] is True


async def test_a_write_by_another_agent_is_not_an_own_write(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        watcher = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        writer = await env.agent(**CONTROL_HALL)
        await env.create(watcher, "subscription", {"entity_ids": ["light.hall"]})
        home.states["light.hall"]["state"] = "off"
        await env.call(
            writer,
            "ha.call_service",
            {
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.hall"},
            },
        )
        await wait_until(lambda: len(env.router.requests) == 1, 4.0)
        request = env.router.requests[0]
        assert request.agent_id == watcher.id
        assert request.data["changes"][0]["origin"] == "agent"
        assert request.data["changes"][0]["own"] is False
        rows = await env.events(watcher)
        assert rows[0]["origin_agent_id"] == writer.id


async def test_a_failed_service_call_never_blocks_the_tracker(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**CONTROL_HALL)

        async def fail(*args: Any, **kwargs: Any) -> Any:
            msg = "boom"
            raise ConnectionError(msg)

        monkeypatch.setattr(env.ctx.ha, "call_service", fail)
        result = await env.call(
            agent,
            "ha.call_service",
            {
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.hall"},
            },
        )
        assert not result.ok
        assert env.scheduler.tracker is not None
        assert env.scheduler.tracker.in_flight == 0


# ------------------------------------------------- delivery-time checks


async def test_a_subscription_outside_the_current_scope_is_not_delivered(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        wide = {"level": "read", "scope": {"entities": ["light.hall", "light.kitchen"]}}
        agent = await env.agent(
            tools__self=True, tools__ha=wide, scheduling__debounce_seconds=0
        )
        await env.create(agent, "subscription", {"entity_ids": ["light.kitchen"]})
        # The user narrows the scope. The subscription stays, but delivers nothing.
        await env.update(
            agent,
            tools__self=True,
            scheduling__debounce_seconds=0,
            **{"tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}}},
        )
        await home.set_state("light.kitchen", "off")
        await wait_until(lambda: env.ha.states["light.kitchen"]["state"] == "off")

        async def denied() -> bool:
            rows = await env.events(agent)
            return bool(rows) and rows[0]["outcome"] == "denied"

        await eventually(denied, 4)
        assert env.router.requests == []
        rows = await env.events(agent)
        assert rows[0]["detail"] == "out_of_scope"


async def test_a_turned_off_agent_gets_no_events(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        await env.agents.set_enabled(agent.id, False)
        await home.set_state("light.hall", "off")

        async def dropped() -> bool:
            rows = await env.events(agent)
            return bool(rows) and rows[0]["outcome"] == "dropped"

        await eventually(dropped, 4)
        assert env.router.requests == []


async def test_deleting_an_agent_removes_its_jobs_and_subscriptions(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        await env.update(agent, wake_up__min_interval_seconds=3600)
        await wait_until(lambda: env.job(f"wake:{agent.id}") is not None)
        await env.agents.delete(agent.id, "delete")
        await wait_until(lambda: env.job(f"wake:{agent.id}") is None)
        await wait_until(lambda: env.job(f"item:{timer}") is None)
        items = await env.ctx.db.run(
            lambda c: sched_store.list_items(c, agent_id=agent.id)
        )
        assert items == []


# ------------------------------------------------------------- AC 5


async def _restart_with(
    home: FakeHA, tmp_path: Path, clock: Clock
) -> tuple[FakeRouter, list[dict[str, Any]], list[str], dict[str, Any]]:
    """Start the app again with ``clock``. Return requests, runs and job IDs."""
    router = FakeRouter()
    async with scheduler_env(home, tmp_path, clock=clock, router=router) as env:
        agents = await env.agents.list_agents()
        runs = [r for a in agents for r in await env.runs(a)]
        scheduler = env.scheduler._scheduler
        assert scheduler is not None
        jobs = {job.id: job.next_run_time for job in scheduler.get_jobs()}
        await asyncio.sleep(0)
        return router, runs, sorted(jobs), jobs


async def _timer(
    home: FakeHA, tmp_path: Path, clock: Clock
) -> tuple[Agent, str, datetime]:
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 120}
        )
        item = await env.scheduler.get_item(timer)
        assert item is not None
        assert item.run_at is not None
        return agent, timer, datetime.fromisoformat(item.run_at)


@pytest.mark.parametrize(
    ("late", "fires"),
    [
        (timedelta(minutes=3), True),
        (timedelta(seconds=599), True),
        (timedelta(seconds=600), False),
        (timedelta(minutes=20), False),
    ],
)
async def test_missed_timer_runs_once_if_less_than_ten_minutes_late(
    home: FakeHA, tmp_path: Path, late: timedelta, fires: bool
) -> None:
    clock = Clock()
    _, timer, run_at = await _timer(home, tmp_path, clock)
    clock.fixed = run_at + late
    router, runs, job_ids, _ = await _restart_with(home, tmp_path, clock)
    assert f"item:{timer}" not in job_ids
    if fires:
        assert [r.source for r in router.requests] == ["schedule"]
        assert router.requests[0].data["schedule"]["due_at"] == run_at.isoformat()
        assert [r["status"] for r in runs] == ["submitted"]
    else:
        assert router.requests == []
        assert [r["status"] for r in runs] == ["skipped_missed"]
        assert runs[0]["due_at"] == run_at.isoformat()
    # Both ways, the timer is gone.
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        assert await env.scheduler.get_item(timer) is None


async def test_missed_cron_runs_coalesce_into_one_run(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**READ_HALL)
        cron = await env.create(
            agent, "schedule", {"type": "cron", "cron": "*/5 * * * *"}
        )
        first = env.job(f"item:{cron}").next_run_time
    clock.fixed = first + timedelta(minutes=12)
    router, runs, _, jobs = await _restart_with(home, tmp_path, clock)
    assert len(router.requests) == 1
    schedule = router.requests[0].data["schedule"]
    assert schedule["missed_count"] == 3
    assert (
        schedule["due_at"]
        == (first + timedelta(minutes=10)).astimezone(UTC).isoformat()
    )
    assert runs[0]["missed_count"] == 3
    assert jobs[f"item:{cron}"] == first + timedelta(minutes=15)


async def test_a_missed_cron_run_too_late_is_skipped_and_recorded(
    home: FakeHA, tmp_path: Path
) -> None:
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**READ_HALL)
        cron = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 * * *"}
        )
        first = env.job(f"item:{cron}").next_run_time
    clock.fixed = first + timedelta(minutes=15)
    router, runs, _, jobs = await _restart_with(home, tmp_path, clock)
    assert router.requests == []
    assert [(r["status"], r["item_id"]) for r in runs] == [("skipped_missed", cron)]
    assert jobs[f"item:{cron}"] == first + timedelta(days=1)


async def test_a_router_that_is_down_is_recorded(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )
        env.router.down = True
        await env.scheduler.fire(f"item:{timer}")
        runs = await env.runs(agent)
        assert [(r["status"], r["result_code"]) for r in runs] == [
            ("skipped_unavailable", "RouterNotRunningError")
        ]


async def test_a_refused_invocation_is_recorded(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )
        env.router.refuse = "agent_off"
        await env.scheduler.fire(f"item:{timer}")

        async def refused() -> bool:
            runs = await env.runs(agent)
            return bool(runs[0]["status"] == "refused")

        await eventually(refused, 2)
        assert (await env.runs(agent))[0]["result_code"] == "agent_off"


async def test_a_schedule_of_a_turned_off_agent_is_skipped(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-78: no router submit, one skipped run, and a normal run when on."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        hourly = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 * * * *"}
        )
        await env.agents.set_enabled(agent.id, False)
        await env.scheduler.fire(f"item:{hourly}")
        assert env.router.requests == []
        runs = await env.runs(agent)
        assert [(r["status"], r["invocation_id"]) for r in runs] == [
            ("skipped_agent_off", None)
        ]
        # The skip does not count for the minimum interval: the next due
        # run after the agent is on again fires normally.
        await env.agents.set_enabled(agent.id, True)
        await env.scheduler.fire(f"item:{hourly}")
        [request] = env.router.requests
        assert request.data["schedule"]["id"] == hourly
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["skipped_agent_off", "submitted"]


async def test_a_waiting_run_of_an_agent_that_is_turned_off_goes(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-78: a deferred run is recorded as skipped, and the wait ends."""
    async with scheduler_env(home, tmp_path) as env:

        async def sleep(seconds: float) -> None:
            env.clock.offset += timedelta(seconds=seconds)

        env.scheduler.sleep = sleep
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        first, second = [
            await env.create(agent, "schedule", {"type": "cron", "cron": "0 4 1 1 *"})
            for _ in range(2)
        ]
        await env.scheduler.fire(f"item:{first}")
        await env.agents.set_enabled(agent.id, False)
        await env.scheduler.fire(f"item:{second}")

        async def skipped() -> bool:
            runs = await env.runs(agent)
            return [r["status"] for r in runs] == ["submitted", "skipped_agent_off"]

        await eventually(skipped)
        assert len(env.router.requests) == 1

        # A run that already waits when the agent is turned off goes too.
        await env.agents.set_enabled(agent.id, True)
        env.clock.offset += timedelta(seconds=61)
        await env.scheduler.fire(f"item:{first}")
        release = asyncio.Event()

        async def hold(seconds: float) -> None:
            await release.wait()
            env.clock.offset += timedelta(seconds=seconds)

        env.scheduler.sleep = hold
        await env.scheduler.fire(f"item:{second}")
        await env.agents.set_enabled(agent.id, False)
        release.set()

        async def released() -> bool:
            runs = await env.runs(agent)
            return [r["status"] for r in runs][-2:] == [
                "deferred",
                "skipped_agent_off",
            ] and agent.id not in env.scheduler._waiting

        await eventually(released)
        assert len(env.router.requests) == 2


# ------------------------------------------------------------- AC 6


async def test_a_bad_schedule_item_never_stops_the_others(
    home: FakeHA, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Review fix: an item whose trigger fails is skipped and logged."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        good = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 * * *"}
        )

        def plant(conn: Any) -> None:
            sched_store.insert_item(
                conn,
                agent_id=agent.id,
                kind="schedule",
                spec={"type": "cron", "cron": "*/60 * * * *", "review": True},
                run_at=None,
                limit=100,
                now=datetime.now(UTC).isoformat(),
            )

        await env.ctx.db.run(plant)
    async with scheduler_env(home, tmp_path) as env:
        assert env.job(f"item:{good}") is not None
        assert "its trigger fails" in caplog.text


def _wake_due(env: Env, agent: Agent) -> datetime:
    job = env.job(f"wake:{agent.id}")
    assert job is not None
    due: datetime = job.next_run_time
    return due


async def test_the_wake_up_follows_the_last_fallback_invocation(
    home: FakeHA, tmp_path: Path
) -> None:
    """Task-51.1 AC 3: the minimum wake-up replaces the review schedule."""
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(wake_up__min_interval_seconds=3600, **READ_HALL)
        await wait_until(lambda: env.job(f"wake:{agent.id}") is not None)
        created = datetime.fromisoformat(agent.created_at)
        assert abs((_wake_due(env, agent) - created).total_seconds() - 3600) < 1
        # A rule answer is not a fallback invocation: the job stays.
        before = _wake_due(env, agent)
        clock.offset = timedelta(minutes=30)
        env.router.deliver(InvocationResult("i1", agent.id, "ok", path="rule"))
        assert _wake_due(env, agent) == before
        # A dry run does not count either.
        env.router.deliver(
            InvocationResult("i2", agent.id, "ok", path="agent_turn", dry_run=True)
        )
        assert _wake_due(env, agent) == before
        # A fallback turn moves the wake-up to its time plus the interval.
        env.router.deliver(InvocationResult("i3", agent.id, "ok", path="agent_turn"))
        moved = _wake_due(env, agent)
        assert abs((moved - (clock() + timedelta(hours=1))).total_seconds()) < 1
        # A fire before the interval since the last fallback submits nothing.
        await env.scheduler.fire(f"wake:{agent.id}")
        assert env.router.of("review") == []
        # After the interval with no fallback invocation, the fire invokes
        # the fallback once, with the reason wake_up.
        clock.offset = timedelta(hours=2)
        await env.scheduler.fire(f"wake:{agent.id}")
        [request] = env.router.of("review")
        assert request.caller == {"review": "wake_up"}
        assert request.data["review"]["reason"] == "wake_up"
        assert request.data["review"]["min_interval_seconds"] == 3600
        assert request.data["review"]["last_fallback_at"] is not None
        # The fire counts: the next wake-up is an interval later.
        due = _wake_due(env, agent)
        assert abs((due - (clock() + timedelta(hours=1))).total_seconds()) < 1
        runs = await env.runs(agent)
        assert [(r["source"], r["item_id"]) for r in runs] == [("review", None)]


async def test_a_wake_up_of_a_turned_off_agent_is_skipped(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-78: no router submit, one skipped run each interval, normal when on."""
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(wake_up__min_interval_seconds=3600, **READ_HALL)
        await wait_until(lambda: env.job(f"wake:{agent.id}") is not None)
        await env.agents.set_enabled(agent.id, False)
        # A fixed clock: the due time check below needs no wall-time bound.
        start = datetime.now(UTC)
        clock.fixed = start + timedelta(hours=2)
        await env.scheduler.fire(f"wake:{agent.id}")
        assert env.router.requests == []
        runs = await env.runs(agent)
        assert [(r["status"], r["source"], r["item_id"]) for r in runs] == [
            ("skipped_agent_off", "review", None)
        ]
        # The skip counts as a wake-up: the next one is an interval later,
        # and a fire before that records nothing.
        due = _wake_due(env, agent)
        assert due == start + timedelta(hours=3)
        await env.scheduler.fire(f"wake:{agent.id}")
        assert len(await env.runs(agent)) == 1
        # Turned on again, the next due wake-up invokes the fallback.
        await env.agents.set_enabled(agent.id, True)
        clock.fixed = start + timedelta(hours=3, seconds=1)
        await env.scheduler.fire(f"wake:{agent.id}")
        [request] = env.router.of("review")
        assert request.caller == {"review": "wake_up"}
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["skipped_agent_off", "submitted"]


async def test_an_overdue_wake_up_fires_on_start(home: FakeHA, tmp_path: Path) -> None:
    """The last fallback time comes from the database after a restart."""
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(wake_up__min_interval_seconds=3600, **READ_HALL)
        await wait_until(lambda: env.job(f"wake:{agent.id}") is not None)
    # The app stays stopped for two hours. No fallback ran.
    clock.offset = timedelta(hours=2)
    router, runs, _, jobs = await _restart_with(home, tmp_path, clock)
    assert [r.source for r in router.requests] == ["review"]
    assert router.requests[0].caller == {"review": "wake_up"}
    assert [(r["source"], r["item_id"]) for r in runs] == [("review", None)]
    # The fire counts as the last fallback time; the next is an hour later.
    assert (
        abs((jobs[f"wake:{agent.id}"] - (clock() + timedelta(hours=1))).total_seconds())
        < 1
    )
    # A second start soon after does not fire again: the run counts.
    clock.offset = timedelta(hours=2, minutes=10)
    router, _, _, _ = await _restart_with(home, tmp_path, clock)
    assert router.requests == []


async def test_a_definition_change_moves_or_removes_the_wake_up_job(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        # The default core has no wake-up: the app supplies no interval.
        assert env.job(f"wake:{agent.id}") is None
        await env.update(agent, wake_up__min_interval_seconds=3600)
        await wait_until(lambda: env.job(f"wake:{agent.id}") is not None)
        first = _wake_due(env, agent)
        await env.update(agent, wake_up__min_interval_seconds=7200)
        await wait_until(lambda: _wake_due(env, agent) != first)
        assert abs((_wake_due(env, agent) - first).total_seconds() - 3600) < 1
        await env.update(agent, wake_up__min_interval_seconds=None)
        await wait_until(lambda: env.job(f"wake:{agent.id}") is None)


async def test_a_code_agent_has_no_wake_up_job(home: FakeHA, tmp_path: Path) -> None:
    """The router refuses the source review for a code agent, so the
    scheduler makes no wake-up job for it, also after a definition change."""
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        # The test makes the code agent as with the setting code_agents on.
        env.agents._code_agents = lambda: True
        pipeline = await env.agent(wake_up__min_interval_seconds=3600, **READ_HALL)
        code = await env.agent(
            kind="code", wake_up__min_interval_seconds=3600, **READ_HALL
        )
        await wait_until(lambda: env.job(f"wake:{pipeline.id}") is not None)
        assert env.job(f"wake:{code.id}") is None
        first = _wake_due(env, pipeline)
        await env.update(code, wake_up__min_interval_seconds=7200)
        await env.update(pipeline, wake_up__min_interval_seconds=7200)
        # The pipeline job moves, so the scheduler applied both updates.
        await wait_until(lambda: _wake_due(env, pipeline) != first)
        assert env.job(f"wake:{code.id}") is None
        # A fire of a job that an older version stored submits nothing.
        clock.offset = timedelta(hours=3)
        await env.scheduler.fire(f"wake:{code.id}")
        assert env.router.of("review") == []


# ---------------------------------------------------------- redaction


async def test_no_delivered_payload_holds_an_approval_secret(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        admin = await env.agent(
            tools__self=True,
            tools__ha={"level": "admin"},
            scheduling__debounce_seconds=0,
        )
        await env.create(
            admin, "subscription", {"event_type": "mobile_app_notification_action"}
        )
        await env.create(admin, "subscription", {"entity_ids": ["light.hall"]})
        await home.fire_event(
            "mobile_app_notification_action",
            {
                "action": f"HAGENT_ACCEPT_{HEX}",
                "tag": f"hagent-approval-{HEX}",
                "nested": {f"HAGENT_REJECT_{HEX}": [f"see hagent-approval-{HEX}"]},
            },
        )
        await home.set_state(
            "light.hall",
            "off",
            {"note": f"x HAGENT_REJECT_{HEX} y", f"hagent-approval-{HEX}": 1},
        )
        await wait_until(lambda: len(env.router.requests) == 2, 4.0)
        for request in env.router.requests:
            assert not contains_secret(request.data)
            assert "[redacted]" in json.dumps(request.data)


async def test_call_service_events_are_never_subscribed(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        admin = await env.agent(tools__self=True, tools__ha={"level": "admin"})
        result = await env.call(
            admin,
            "self.create",
            {"kind": "subscription", "spec": {"event_type": "call_service"}},
        )
        assert result.error_code == "event_not_permitted"
        # A row that bypassed the tools (for example an old database) is
        # ignored too.
        await env.ctx.db.run(
            lambda c: sched_store.insert_item(
                c,
                agent_id=admin.id,
                kind="subscription",
                spec={"event_type": "call_service"},
                run_at=None,
                limit=20,
                now=datetime.now(UTC).isoformat(),
            )
        )
    home.commands.clear()
    async with scheduler_env(home, tmp_path) as env:
        types = [c.get("event_type") for c in home.commands_of("subscribe_events")]
        assert "call_service" not in types


def test_redact_replaces_keys_and_values_at_every_depth() -> None:
    data = {
        "a": f"HAGENT_ACCEPT_{HEX}",
        f"hagent-approval-{HEX}": [{"b": f"x HAGENT_REJECT_{HEX}"}],
        "c": 3,
    }
    assert contains_secret(data)
    clean = redact(data)
    assert not contains_secret(clean)
    assert clean["c"] == 3
    assert clean["a"] == "[redacted]"


# --------------------------------------------------------------- cron


@pytest.mark.parametrize(
    ("cron", "days"),
    [
        ("0 4 * * 0", {"Sunday"}),
        ("0 4 * * 7", {"Sunday"}),
        ("0 4 * * 1-5", {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"}),
        ("0 4 * * */3", {"Sunday", "Wednesday", "Saturday"}),
    ],
)
def test_cron_day_of_week_uses_the_standard_numbers(cron: str, days: set[str]) -> None:
    trigger = cron_trigger(cron, UTC)
    start = datetime(2026, 11, 15, tzinfo=UTC)
    seen = set()
    previous = None
    current = start
    for _ in range(14):
        fire = trigger.get_next_fire_time(previous, current)
        assert fire is not None
        seen.add(fire.strftime("%A"))
        previous, current = fire, fire + timedelta(seconds=1)
    assert seen == days


def test_min_gap_finds_the_smallest_gap() -> None:
    now = datetime(2026, 11, 15, tzinfo=UTC)
    assert min_gap_seconds(cron_trigger("0,1 * * * *", UTC), now) == 60
    assert min_gap_seconds(cron_trigger("0 4 * * *", UTC), now) == 86400


async def test_rule_calls_without_a_rule_store_never_fail_the_check(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        calls: list[tuple[str, dict[str, Any]]] = [
            ("self.set_enabled", {"kind": "rule", "item_id": "r1", "enabled": False}),
            ("self.delete", {"kind": "rule", "item_id": "r1"}),
        ]
        for tool, args in calls:
            result = await env.call(agent, tool, args)
            assert result.error_code == "not_owner"
        listed = await env.call(agent, "self.list", {"kind": "rule"})
        assert listed.error_code == "not_supported"


async def test_the_prompt_view_of_an_item_holds_no_changing_time(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        cron = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 * * *", "note": "daily"}
        )
        listed = await env.call(agent, "self.list", {"kind": "schedule"})
        item = listed.data[0]
        assert item["id"] == cron
        assert item["description"] == "cron 0 4 * * *: daily"


async def test_a_timer_missed_at_runtime_is_deleted(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )
        scheduler = env.scheduler._scheduler
        assert scheduler is not None
        due = env.job(f"item:{timer}").next_run_time
        scheduler.remove_job(f"item:{timer}")  # APScheduler drops a missed date job.
        await env.scheduler._missed_at_runtime(f"item:{timer}", due)
        assert await env.scheduler.get_item(timer) is None
        assert [r["status"] for r in await env.runs(agent)] == ["skipped_missed"]
