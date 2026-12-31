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
import sqlite3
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
from hagent_app.scheduler import SchedulerComponent, contains_secret
from hagent_app.scheduler import component as scheduler_component
from hagent_app.scheduler import store as sched_store
from hagent_app.scheduler.specs import SPEC_CHECKS
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.gate import Gate, Pause
from helpers.home import populate
from helpers.jump_clock import jump_clock
from helpers.scheduling import keep_limits, set_limits
from helpers.wait import WAIT_SECONDS, polls, wait_until

HEX = "0123456789abcdef" * 2
READ_HALL = {
    "tools__self": True,
    "tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}},
}
CONTROL_HALL = {
    "tools__self": True,
    "tools__ha": {"level": "control", "scope": {"entities": ["light.hall"]}},
}


@pytest.fixture(autouse=True)
def limits(monkeypatch: pytest.MonkeyPatch) -> None:
    keep_limits(monkeypatch)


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
        set_limits(changes)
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
        if tool in {"self.create", "self.list"}:
            return await self._state_call(agent, tool, args)
        current = await self.agents.get(agent.id)
        ctx = ToolContext(current, invocation_id="inv-1")
        return await self.tools.executor().execute(ctx, tool, args)

    async def _state_call(
        self, agent: Agent, tool: str, args: Mapping[str, Any]
    ) -> ToolResult:
        """The scheduler state store, in the form of a tool result.

        TASK-255.3 removed the self tools of the pipeline harness. The
        declarations of a code agent reach the same store after the same
        spec check (``code/declarations.py``), so these tests run the check,
        call the store and keep the old form of the result."""
        state = self.scheduler.state_store
        try:
            if tool == "self.create":
                current = await self.agents.get(agent.id)
                env = self.tools.executor().env
                spec = SPEC_CHECKS["trigger"](ToolContext(current), env, args["spec"])
                data: Any = await state.create(agent.id, args["kind"], spec)
            else:
                data = await state.list_items(agent.id, args["kind"])
        except (StoreError, ScopeDeniedError) as err:
            return ToolResult(ok=False, error_code=err.code, error=err.message)
        return ToolResult(ok=True, data=data)

    async def create(self, agent: Agent, kind: str, spec: Mapping[str, Any]) -> str:
        """Create a trigger. ``kind`` ``schedule`` or ``subscription`` takes
        a spec in the form before TASK-160 and converts it (``_trigger``)."""
        # TASK-255.3 removed the tool self.create: the declarations of a code
        # agent create its triggers through the scheduler component.
        item = await self.scheduler.create_item(
            agent.id, "trigger", _trigger(kind, spec)
        )
        return str(item["item_id"])

    async def runs(self, agent: Agent) -> list[dict[str, Any]]:
        return await self.ctx.db.run(lambda c: sched_store.list_runs(c, agent.id))

    async def events(self, agent: Agent) -> list[dict[str, Any]]:
        return await self.ctx.db.run(lambda c: sched_store.list_events(c, agent.id))

    def job(self, job_id: str) -> Any:
        scheduler = self.scheduler._scheduler
        assert scheduler is not None
        return scheduler.get_job(job_id)


def _trigger(kind: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """A trigger spec from a schedule or subscription spec of before
    TASK-160 (as migration 20261205122555 converts a stored item)."""
    out = dict(spec)
    if kind == "schedule":
        out.pop("type", None)
        review = out.pop("review", False)
        out["type"] = "time"
        out.setdefault("deliver", "code")
        if review:
            # The review mark stays (task-59): code delivery with
            # data.review, so a review handler still matches.
            out["review"] = True
    elif kind == "subscription":
        if out.get("event_type", "state_changed") == "state_changed":
            out.pop("event_type", None)
        out["type"] = "event"
    return out


@asynccontextmanager
async def scheduler_env(
    ha: FakeHA,
    tmp_path: Path,
    *,
    clock: Clock | None = None,
    router: FakeRouter | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> AsyncIterator[Env]:
    config = Config(
        ha_url=ha.url,
        ha_token=ha.token,
        data_dir=tmp_path,
        port=0,
        # The app holds an event until it knows the result of the call that
        # can be its cause. A short limit would end the hold on a slow host.
        options={"scheduler": {"timezone": "UTC", "own_write_hold_seconds": 3600}},
    )
    events = ChangeEvents()
    tools = ToolsComponent(events)
    router = router or FakeRouter()
    clock = clock or Clock()
    scheduler = SchedulerComponent(router, tools, events, clock=clock)
    if sleep is not None:
        scheduler.sleep = sleep
    tools.calls = scheduler.calls
    client = HAClient(ha.url, ha.token, backoff_initial=0.05, backoff_max=0.1)
    app = App(config, [tools, scheduler], client=client)
    ctx = await app.start()
    try:
        registry = tools.registry
        assert registry is not None
        await wait_until(lambda: ctx.states.ready and not registry.stale)
        yield Env(
            ha,
            ctx,
            tools,
            scheduler,
            router,
            AgentService(ctx.db, events),
            clock,
        )
    finally:
        await app.stop()


async def eventually(check: Callable[[], Awaitable[bool]]) -> None:
    """Poll the async ``check`` until it is true, as ``wait_until`` does."""
    async with asyncio.timeout(WAIT_SECONDS):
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
        before = await env.call(agent, "self.list", {"kind": "trigger"})
        assert before.ok
        next_runs = {
            i["item_id"]: i["next_run_at"] for i in before.data if i["type"] == "time"
        }
        assert next_runs[timer] is not None
        assert next_runs[cron] is not None
        assert next_runs[cron].endswith("04:00:00+00:00")

    async with scheduler_env(home, tmp_path) as env:
        row = await env.ctx.db.run(
            lambda c: c.execute(
                "SELECT deleted FROM retention_runs WHERE job='scheduler'"
            ).fetchone()
        )
        assert json.loads(row[0]) == {"scheduler_runs": 0, "scheduler_events": 0}
        after = await env.call(agent, "self.list", {"kind": "trigger"})
        times = {
            i["item_id"]: i["next_run_at"] for i in after.data if i["type"] == "time"
        }
        assert times == next_runs
        assert [i["item_id"] for i in after.data if i["type"] == "event"] == [sub]
        # The restored subscription receives events again.
        await home.set_state("light.hall", "off")
        await wait_until(lambda: len(env.router.of("event")) == 1)
        request = env.router.of("event")[0]
        assert request.caller == {"subscription_id": sub, "trigger_id": sub}
        assert request.data["changes"][0]["entity_id"] == "light.hall"


async def test_a_timer_fires_through_apscheduler(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        timer = await env.create(
            agent,
            "schedule",
            {"type": "timer", "delay_seconds": 1, "note": "check", "data": {"a": 1}},
        )
        await wait_until(lambda: len(env.router.requests) == 1)
        request = env.router.requests[0]
        assert request.source == "schedule"
        assert request.caller == {"schedule_id": timer, "trigger_id": timer}
        assert request.data["schedule"]["note"] == "check"
        assert request.data["trigger"]["type"] == "time"
        assert request.data["trigger"]["deliver"] == "code"
        assert request.data["data"] == {"a": 1}
        # A timer runs once; the app then deletes it. It drops the job before
        # it deletes the row, so the test waits for the row too.
        await wait_until(lambda: env.job(f"item:{timer}") is None)
        for _ in polls():
            listed = await env.call(agent, "self.list", {"kind": "trigger"})
            if listed.data == []:
                break
            await asyncio.sleep(0.01)
        assert listed.data == []
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted"]


# ------------------------------------------------------------- AC 2


async def test_two_crons_in_the_same_minute_both_run(
    home: FakeHA, tmp_path: Path
) -> None:
    """Task-51.3: the second run waits for scheduling.min_interval_seconds.

    A further fire of the waiting item joins it (one waiting run for each
    item, with the count of due times). The waiting run keeps its item ID,
    due time and note, and scheduler_runs records it as deferred.
    """
    async with scheduler_env(home, tmp_path) as env:
        # The rare crons have no regular due time during this wait.
        env.clock.fixed = datetime.now(UTC)
        due = env.clock.fixed.replace(second=0, microsecond=0)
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

        env.clock.fixed += timedelta(seconds=61)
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


async def _true(value: bool) -> bool:
    return value


async def test_debounce_merges_changes_and_the_definition_is_a_floor(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=60, **READ_HALL)
        sub = await env.create(
            agent, "subscription", {"entity_ids": ["light.hall"], "debounce_seconds": 0}
        )
        listed = await env.call(agent, "self.list", {"kind": "trigger"})
        assert listed.data[0]["debounce_seconds"] == 60
        for value in ("off", "on", "off"):
            await home.set_state("light.hall", value)
        await wait_until(lambda: len(env.scheduler._subs[sub].pending) == 3)
        assert env.router.requests == []
        with jump_clock(monkeypatch):
            await asyncio.sleep(130)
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
        await wait_until(lambda: len(env.router.requests) == 1)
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
        await wait_until(lambda: len(env.router.requests) == 1)
        request = env.router.requests[0]
        assert request.agent_id == watcher.id
        assert request.data["changes"][0]["origin"] == "agent"
        assert request.data["changes"][0]["own"] is False
        rows = await env.events(watcher)
        assert rows[0]["origin_agent_id"] == writer.id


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

        await eventually(denied)
        assert env.router.requests == []
        rows = await env.events(agent)
        assert rows[0]["detail"] == "out_of_scope"


async def _doubt_kitchen(env: Env, home: FakeHA) -> Any:
    """An agent with a trigger on the kitchen light, which is in doubt."""
    kitchen = {"level": "read", "scope": {"areas": ["kitchen"]}}
    agent = await env.agent(
        tools__self=True, tools__ha=kitchen, scheduling__debounce_seconds=0
    )
    await env.create(agent, "subscription", {"entity_ids": ["light.kitchen"]})
    registry = env.tools.registry_handle.registry
    assert registry is not None
    await home.registry_changed("entity", "light.kitchen")
    await wait_until(lambda: registry.state == "changing")
    return agent


async def test_a_change_waits_until_the_registries_are_loaded(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-277: a trigger does not lose a change of an entity in doubt."""
    monkeypatch.setattr(scheduler_component, "REGISTRY_CHECK_SECONDS", 0.05)
    async with scheduler_env(home, tmp_path) as env:
        with Gate(home):
            agent = await _doubt_kitchen(env, home)
            for state in ("on", "off", "on"):
                await home.set_state("light.kitchen", state)
            await asyncio.sleep(0.3)  # several checks
            assert env.router.requests == []
            assert await env.events(agent) == []
        await wait_until(lambda: bool(env.router.requests))
        [request] = env.router.requests
        assert request.data is not None
        states = [c["new_state"]["state"] for c in request.data["changes"]]
        assert states == ["on", "off", "on"]
        assert request.data["count"] == 3


@pytest.mark.parametrize("change", ["registry", "definition", "off"])
async def test_a_trigger_is_checked_just_before_its_turn(
    home: FakeHA, tmp_path: Path, change: str
) -> None:
    """The light leaves the scope after the first check of the delivery."""
    async with scheduler_env(home, tmp_path) as env:
        kitchen = {"level": "read", "scope": {"areas": ["kitchen"]}}
        agent = await env.agent(
            tools__self=True, tools__ha=kitchen, scheduling__debounce_seconds=0
        )
        await env.create(agent, "subscription", {"entity_ids": ["light.kitchen"]})
        registry = env.tools.registry_handle.registry
        assert registry is not None
        with Pause(env.scheduler, "_permitted") as pause:
            await home.set_state("light.kitchen", "on")
            async with asyncio.timeout(WAIT_SECONDS):
                await pause.waiting.wait()
            if change == "registry":
                home.entry("entity", "light.kitchen")["area_id"] = "lounge"
                await home.registry_changed("entity", "light.kitchen")
                await wait_until(lambda: not registry.current().doubt)
                loads = registry.reload_count
                assert loads >= 1
                await wait_until(lambda: registry.settled() is not None)
            elif change == "off":
                await env.agents.set_enabled(agent.id, False)
            else:
                data = json.loads(agent.definition.model_dump_json())
                data["tools"]["ha"] = {"level": "read", "scope": {"areas": ["lounge"]}}
                new = AgentDefinition.from_json(json.dumps(data))
                await env.agents.update(agent.id, new)

        async def denied() -> bool:
            return bool(await env.events(agent))

        await eventually(denied)
        [row] = await env.events(agent)
        expected = ("denied", "out_of_scope")
        if change == "off":
            expected = ("dropped", "agent_unavailable")
        assert (row["outcome"], row["detail"]) == expected
        assert env.router.requests == []


async def test_a_turned_off_agent_gets_no_events(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        await env.agents.set_enabled(agent.id, False)
        await home.set_state("light.hall", "off")

        async def dropped() -> bool:
            rows = await env.events(agent)
            return bool(rows) and rows[0]["outcome"] == "dropped"

        await eventually(dropped)
        assert env.router.requests == []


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


async def test_a_run_of_an_agent_that_does_not_load_is_a_skip(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-292.20: the history shows the run that the agent did not get. A
    trigger that runs again stays, and a one-off trigger is used."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        hourly = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 * * * *"}
        )
        once = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )

        def spoil(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute("UPDATE agent_versions SET definition = '{}'")

        await env.ctx.db.run(spoil)
        for item in (hourly, once):
            await env.scheduler.fire(f"item:{item}")
        assert env.router.requests == []
        runs = await env.runs(agent)
        assert sorted((r["item_id"], r["status"]) for r in runs) == sorted(
            [(hourly, "skipped_agent_off"), (once, "skipped_agent_off")]
        )
        items = await env.ctx.db.run(
            lambda c: sched_store.list_items(c, agent_id=agent.id)
        )
        assert [i.id for i in items] == [hourly]


# ------------------------------------------------------------- AC 6


async def test_a_conversation_trigger_of_a_machine_agent_is_a_review(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-160: a conversation delivery to an agent with no conversation (a
    machine agent; a pipeline agent before TASK-255.3) is a ``review``. The request
    text is the instructions of the trigger."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(kind="machine", **READ_HALL)
        item = await env.create(
            agent,
            "trigger",
            {
                "type": "time",
                "cron": "0 4 * * *",
                "deliver": "conversation",
                "instructions": "Check the hall light rules.",
                "data": {"a": 1},
            },
        )
        due = datetime(2026, 1, 1, 4, tzinfo=UTC)
        await env.scheduler.fire(f"item:{item}", due=due)
        assert env.router.of("schedule") == []
        [request] = env.router.of("review")
        assert request.text == "Check the hall light rules."
        assert request.caller == {"review": "trigger", "trigger_id": item}
        review = request.data["review"]
        assert review["reason"] == "trigger"
        assert review["trigger"]["id"] == item
        assert review["trigger"]["deliver"] == "conversation"
        assert review["trigger"]["due_at"] == due.isoformat()
        assert request.data["data"] == {"a": 1}
        runs = await env.runs(agent)
        assert [(r["source"], r["item_id"]) for r in runs] == [("review", item)]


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
        await wait_until(lambda: len(env.router.requests) == 2)
        for request in env.router.requests:
            assert not contains_secret(request.data)
            assert "[redacted]" in json.dumps(request.data)


# ------------------------------ an event type that HA refuses (TASK-210.31)


async def _fires(env: Env, agent: Agent, event_type: str) -> None:
    before = len(env.router.of("event"))
    await env.ha.fire_event(event_type, {"n": 1})
    await wait_until(lambda: len(env.router.of("event")) == before + 1)
    assert env.router.of("event")[-1].agent_id == agent.id


async def test_a_subscription_with_no_answer_comes_back(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A good type must not get lost when HA answers too late."""
    monkeypatch.setattr("hagent_app.scheduler.component.SYNC_RETRY_SECONDS", 0)
    async with scheduler_env(home, tmp_path) as env:
        admin = await env.agent(
            tools__self=True,
            tools__ha={"level": "admin"},
            scheduling__debounce_seconds=0,
        )
        real = env.ctx.ha.subscribe_events
        calls: list[Any] = []

        async def late(*args: Any, **kwargs: Any) -> Any:
            calls.append(args)
            if len(calls) == 1:
                raise TimeoutError
            return await real(*args, **kwargs)

        monkeypatch.setattr(env.ctx.ha, "subscribe_events", late)
        await env.create(admin, "subscription", {"event_type": "zone_event"})
        await wait_until(lambda: "zone_event" in env.scheduler._ha_subs)
        await _fires(env, admin, "zone_event")
        assert await env.events(admin)
        assert len(calls) == 2


# --------------------------------------------------------------- cron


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
