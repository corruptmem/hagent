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
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from apscheduler.job import Job
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.service import AgentService
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.ha import HAClient
from hagent_app.http.events import ChangeEvents
from hagent_app.router import InvocationRequest, InvocationResult, RouterNotRunningError
from hagent_app.scheduler import SchedulerComponent, contains_secret, redact
from hagent_app.scheduler import component as scheduler_component
from hagent_app.scheduler import store as sched_store
from hagent_app.scheduler.cron import cron_trigger, min_gap_seconds
from hagent_app.scheduler.specs import SPEC_CHECKS, TimeTriggerSpec, trigger_dump
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.fake_ha import FakeCommandError, FakeHA
from helpers.gate import Gate, Pause
from helpers.home import populate
from helpers.jump_clock import jump_clock
from helpers.scheduling import keep_limits, set_limits
from helpers.wait import WAIT_SECONDS, polls, wait_until
from pydantic import ValidationError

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


async def test_a_review_mark_keeps_the_schedule_source_and_data_review(
    home: FakeHA, tmp_path: Path
) -> None:
    """A time trigger with code delivery and ``review: true`` fires as
    before TASK-160 (task-59): the source ``schedule``, ``data.review``
    with the reason ``schedule`` and the mark of the scheduler in the
    caller data, so a handler that matches ``data.review`` answers it."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 1, "review": True}
        )
        await wait_until(lambda: len(env.router.requests) == 1)
        request = env.router.requests[0]
        assert request.source == "schedule"
        assert request.data["review"] == {"reason": "schedule"}
        assert request.caller == {
            "schedule_id": timer,
            "trigger_id": timer,
            "review": "schedule",
        }
        assert request.review == "schedule"
        assert request.data["trigger"]["review"] is True
        assert request.data["trigger"]["deliver"] == "code"


async def test_a_review_mark_needs_code_delivery(home: FakeHA, tmp_path: Path) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        refused = await env.call(
            agent,
            "self.create",
            {
                "kind": "trigger",
                "spec": {
                    "type": "time",
                    "cron": "0 4 * * *",
                    "deliver": "conversation",
                    "review": True,
                },
            },
        )
        assert refused.error_code == "invalid_spec"
        assert "review applies to code delivery only" in (refused.error or "")
        # review: false is the same trigger as no review field.
        made = await env.call(
            agent,
            "self.create",
            {
                "kind": "trigger",
                "spec": {"type": "time", "cron": "0 4 * * *", "review": False},
            },
        )
        assert made.ok, made.error
        [listed] = (await env.call(agent, "self.list", {"kind": "trigger"})).data
        assert "review" not in listed["spec"]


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
            {
                "kind": "trigger",
                "spec": _trigger("schedule", {"type": "cron", "cron": "0 5 * * *"}),
            },
        )
        assert result.error_code == "limit_reached"
        listed = await env.call(agent, "self.list", {"kind": "trigger"})
        assert len(listed.data) == 2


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
            agent,
            "self.create",
            {"kind": "trigger", "spec": _trigger("schedule", spec)},
        )
        assert result.error_code == code
        ok = await env.call(
            agent,
            "self.create",
            {
                "kind": "trigger",
                "spec": _trigger("schedule", {"type": "cron", "cron": "*/5 * * * *"}),
            },
        )
        assert ok.ok, ok.error


async def test_a_timer_at_a_time_too_soon_is_refused(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        env.clock.fixed = datetime.now(UTC)
        soon = (env.clock() + timedelta(seconds=10)).isoformat()
        result = await env.call(
            agent,
            "self.create",
            {
                "kind": "trigger",
                "spec": _trigger("schedule", {"type": "timer", "at": soon}),
            },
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


async def test_the_minimum_interval_is_only_for_default(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-266.2: a trigger with another inbox waits for no turn of the
    model, and its run does not delay one."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=60, **READ_HALL)
        cron = {"type": "cron", "cron": "0 4 1 1 *"}
        a, b = [
            await env.create(agent, "schedule", {**cron, "inbox": "sensors"})
            for _ in range(2)
        ]
        model = await env.create(agent, "schedule", cron)
        for item in (a, model, b):
            await env.scheduler.fire(f"item:{item}")
        assert [(r.data["schedule"]["id"], r.inbox) for r in env.router.requests] == [
            (a, "sensors"),
            (model, "default"),
            (b, "sensors"),
        ]
        assert {r["status"] for r in await env.runs(agent)} == {"submitted"}


async def test_a_conversation_event_of_another_inbox_takes_no_slot(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(
            kind="machine",
            scheduling__min_interval_seconds=60,
            scheduling__debounce_seconds=0,
            **READ_HALL,
        )
        turn = {"deliver": "conversation", "instructions": "Look at the hall."}
        await env.create(
            agent,
            "subscription",
            {"entity_ids": ["light.hall"], "inbox": "sensors", **turn},
        )
        model = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 1 1 *"}
        )
        await home.set_state("light.hall", "off")
        await eventually(lambda: _true(len(env.router.requests) == 1))
        await env.scheduler.fire(f"item:{model}")
        # The run of ``default`` takes the slot. The event does not wait.
        await home.set_state("light.hall", "on")
        await eventually(lambda: _true(len(env.router.requests) == 3))
        inboxes = [r.inbox for r in env.router.requests]
        assert inboxes == ["sensors", "default", "sensors"]
        assert {r["status"] for r in await env.runs(agent)} == {"submitted"}


@pytest.mark.parametrize("deliver", ["code", "conversation"])
async def test_each_kind_of_trigger_carries_its_inbox(
    home: FakeHA, tmp_path: Path, deliver: str
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(
            kind="machine", scheduling__debounce_seconds=0, **READ_HALL
        )
        extra = {"deliver": deliver, "inbox": "sensors"}
        if deliver == "conversation":
            extra["instructions"] = "Look at the hall."
        timer = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 1 1 *", **extra}
        )
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"], **extra})
        await env.scheduler.fire(f"item:{timer}")
        await home.set_state("light.hall", "off")
        await eventually(lambda: _true(len(env.router.requests) == 2))
        assert [r.inbox for r in env.router.requests] == ["sensors", "sensors"]


def test_a_trigger_spec_checks_its_inbox() -> None:
    base = {"type": "time", "cron": "0 4 * * *"}
    with pytest.raises(ValidationError, match="1 to 64 characters"):
        TimeTriggerSpec.model_validate({**base, "inbox": "A b"})
    # Two forms of one trigger compare equal.
    plain, named = (
        trigger_dump(TimeTriggerSpec.model_validate({**base, **extra}))
        for extra in ({}, {"inbox": "default"})
    )
    assert plain == named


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
        await wait_until(lambda: len(env.router.requests) == 1)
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
        await wait_until(lambda: len(env.router.requests) == 1)
        env.router.requests.clear()
        before = dict(home.states["light.hall"])
        await asyncio.sleep(0.01)
        # An attribute-only update: last_changed stays, last_updated moves.
        attributes = {**before["attributes"], "brightness": 99}
        await home.set_state("light.hall", before["state"], attributes)
        await wait_until(lambda: len(env.router.requests) == 1)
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
        await wait_until(lambda: len(env.router.requests) == 2)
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
        await wait_until(lambda: len(env.router.requests) == 1)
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
        listed = await env.call(agent, "self.list", {"kind": "trigger"})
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
        await wait_until(lambda: len(env.router.requests) == 1)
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
        await wait_until(lambda: len(env.router.requests) == 1)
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


async def test_a_change_does_not_wait_without_an_end(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler_component, "REGISTRY_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(scheduler_component, "REGISTRY_WAIT_SECONDS", 0.2)
    async with scheduler_env(home, tmp_path) as env:
        with Gate(home):
            agent = await _doubt_kitchen(env, home)
            await home.set_state("light.kitchen", "on")

            async def denied() -> bool:
                return bool(await env.events(agent))

            await eventually(denied)
            [row] = await env.events(agent)
            assert (row["outcome"], row["detail"]) == ("denied", "registry_changing")
        assert env.router.requests == []


async def test_a_denial_does_not_use_up_the_wait_of_the_next_change(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler_component, "REGISTRY_CHECK_SECONDS", 0.05)
    async with scheduler_env(home, tmp_path) as env:
        now = 1000.0
        env.scheduler._monotonic = lambda: now
        registry = env.tools.registry_handle.registry
        assert registry is not None
        light = home.entry("entity", "light.kitchen")
        with Gate(home):
            agent = await _doubt_kitchen(env, home)
            light["area_id"] = "lounge"
            await home.registry_changed("entity", "light.kitchen")
            await home.set_state("light.kitchen", "on")
            [sub] = env.scheduler._subs.values()
            await wait_until(lambda: sub.unsure_since == now)

        async def denied() -> bool:
            return bool(await env.events(agent))

        await eventually(denied)
        [row] = await env.events(agent)
        assert (row["outcome"], row["detail"]) == ("denied", "out_of_scope")
        now += 310
        await wait_until(lambda: registry.settled() is not None)
        with Gate(home):
            light["area_id"] = "kitchen"
            await home.registry_changed("entity", "light.kitchen")
            await wait_until(lambda: registry.state == "changing")
            await home.set_state("light.kitchen", "off")
            await wait_until(lambda: sub.unsure_since == now)
            assert len(await env.events(agent)) == 1
        await wait_until(lambda: bool(env.router.requests))
        assert len(await env.events(agent)) >= 1
        assert env.router.requests[0].data is not None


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


async def test_a_turn_off_during_the_last_read_counts(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app reads the agent as on, and then the operator turns it off. This
    adds no version."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **READ_HALL)
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        [sub] = env.scheduler._subs.values()
        real = env.scheduler._reader

        class Reader:
            async def get(self, agent_id: str) -> Any:
                return await real.get(agent_id)

        slow = Reader()
        monkeypatch.setattr(type(env.scheduler), "_reader", slow)
        with Pause(slow, "get") as pause:
            work = asyncio.create_task(env.scheduler._permitted(sub))
            async with asyncio.timeout(WAIT_SECONDS):
                await pause.waiting.wait()
            await env.agents.set_enabled(agent.id, False)
            pause.open.set()
            assert await work == (None, "")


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


async def test_deleting_an_agent_removes_its_jobs_and_subscriptions(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        timer = await env.create(
            agent, "schedule", {"type": "timer", "delay_seconds": 600}
        )
        await env.create(agent, "subscription", {"entity_ids": ["light.hall"]})
        await env.agents.delete(agent.id)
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


async def test_two_due_timers_at_start(home: FakeHA, tmp_path: Path) -> None:
    clock = Clock()
    start = datetime.now(UTC)
    clock.fixed = start
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**READ_HALL)
        timers = [
            await env.create(
                agent, "schedule", {"type": "timer", "delay_seconds": delay}
            )
            for delay in (120, 121)
        ]

    release = asyncio.Event()

    async def sleep(_seconds: float) -> None:
        await release.wait()

    clock.fixed = start + timedelta(minutes=3)
    async with scheduler_env(home, tmp_path, clock=clock, sleep=sleep) as env:
        runs = await env.runs(agent)
        assert [r["status"] for r in runs] == ["submitted", "deferred"]
        assert await env.scheduler.get_item(timers[1]) is not None
        assert env.job(f"item:{timers[1]}") is None
        clock.fixed += timedelta(seconds=61)
        release.set()

        async def finished() -> bool:
            return await env.scheduler.get_item(timers[1]) is None

        await eventually(finished)
        assert [r.data["schedule"]["id"] for r in env.router.requests] == timers
        assert [r["status"] for r in await env.runs(agent)] == [
            "submitted",
            "deferred",
            "submitted",
        ]


@pytest.mark.parametrize(("elapsed", "expected"), [(150, 31), (210, 43), (240, 49)])
def test_missed_cron_counts_both_hours(
    monkeypatch: pytest.MonkeyPatch, elapsed: int, expected: int
) -> None:
    zone = ZoneInfo("Europe/Berlin")
    job = Job(None, trigger=cron_trigger("*/5 * * * *", zone))
    due = datetime(2026, 10, 25, tzinfo=zone)
    # Both occurrences of 02:30, then 03:00. Count both ends of the window.
    end = due.astimezone(UTC) + timedelta(minutes=elapsed)
    now = end.astimezone(zone)
    # Bound the work even on a regression.
    monkeypatch.setattr(scheduler_component, "_CATCH_UP_LIMIT", 100)
    samples = []
    for _ in range(3):
        before = time.thread_time()
        latest, upcoming, count = SchedulerComponent._missed(job, due, now)
        samples.append(time.thread_time() - before)
        assert count == expected
        assert latest.astimezone(UTC) == end
        assert upcoming is not None
        assert upcoming.astimezone(UTC) == end + timedelta(minutes=5)
    assert min(samples) < 0.050, samples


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

        await eventually(refused)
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
                kind="trigger",
                spec={"type": "time", "cron": "*/60 * * * *", "deliver": "code"},
                run_at=None,
                limit=100,
                now=datetime.now(UTC).isoformat(),
            )

        await env.ctx.db.run(plant)
    async with scheduler_env(home, tmp_path) as env:
        assert env.job(f"item:{good}") is not None
        assert "its trigger fails" in caplog.text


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


async def test_a_conversation_trigger_of_a_turned_off_agent_is_skipped(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-78 applies to both deliveries: no submit, one skipped run."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(kind="machine", **READ_HALL)
        item = await env.create(
            agent,
            "trigger",
            {"type": "time", "cron": "0 4 * * *", "deliver": "conversation"},
        )
        await env.agents.set_enabled(agent.id, False)
        await env.scheduler.fire(f"item:{item}")
        assert env.router.requests == []
        runs = await env.runs(agent)
        assert [(r["status"], r["source"]) for r in runs] == [
            ("skipped_agent_off", "review")
        ]
        await env.agents.set_enabled(agent.id, True)
        await env.scheduler.fire(f"item:{item}")
        [request] = env.router.of("review")
        assert request.caller["review"] == "trigger"


@pytest.mark.parametrize(
    "stopped",
    [
        # The due time at 1 h is 5 minutes late: inside the grace period.
        timedelta(hours=1, minutes=5),
        # The due time at 1 h is 30 minutes late: outside it.
        timedelta(hours=1, minutes=30),
        # Three due times missed, the last 2 h late.
        timedelta(hours=5),
    ],
)
async def test_an_overdue_conversation_trigger_fires_once_late(
    home: FakeHA, tmp_path: Path, stopped: timedelta
) -> None:
    """A conversation trigger that was due while the app was stopped fires
    once at the start, whatever the delay, with the missed due times merged.
    (The minimum wake-up before TASK-160 always fired when overdue.)"""
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(kind="machine", **READ_HALL)
        item = await env.create(
            agent,
            "trigger",
            {"type": "time", "every_seconds": 3600, "deliver": "conversation"},
        )
    clock.offset = stopped
    router, runs, _, _ = await _restart_with(home, tmp_path, clock)
    assert [r.source for r in router.requests] == ["review"]
    assert router.requests[0].caller == {"review": "trigger", "trigger_id": item}
    block = router.requests[0].data["review"]["trigger"]
    assert block["missed_count"] == int(stopped.total_seconds() // 3600)
    assert block["every_seconds"] == 3600
    assert [(r["source"], r["item_id"], r["status"]) for r in runs] == [
        ("review", item, "submitted")
    ]


async def test_an_overdue_code_trigger_keeps_the_grace_period(
    home: FakeHA, tmp_path: Path
) -> None:
    """A code delivery that is 30 minutes late at the start is skipped."""
    clock = Clock()
    async with scheduler_env(home, tmp_path, clock=clock) as env:
        agent = await env.agent(**READ_HALL)
        item = await env.create(
            agent, "trigger", {"type": "time", "every_seconds": 3600}
        )
    clock.offset = timedelta(hours=1, minutes=30)
    router, runs, _, _ = await _restart_with(home, tmp_path, clock)
    assert router.requests == []
    assert [(r["status"], r["item_id"]) for r in runs] == [("skipped_missed", item)]


async def test_an_old_wake_up_job_is_dropped(home: FakeHA, tmp_path: Path) -> None:
    """A ``wake:`` job of the release before TASK-160 never fires."""
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        await env.scheduler.fire(f"wake:{agent.id}")
        assert env.router.requests == []
        assert env.job(f"wake:{agent.id}") is None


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


async def test_call_service_events_are_never_subscribed(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        admin = await env.agent(tools__self=True, tools__ha={"level": "admin"})
        result = await env.call(
            admin,
            "self.create",
            {
                "kind": "trigger",
                "spec": _trigger("subscription", {"event_type": "call_service"}),
            },
        )
        assert result.error_code == "event_not_permitted"
        # A row that bypassed the tools (for example an old database) is
        # ignored too.
        await env.ctx.db.run(
            lambda c: sched_store.insert_item(
                c,
                agent_id=admin.id,
                kind="trigger",
                spec={"type": "event", "event_type": "call_service"},
                run_at=None,
                limit=20,
                now=datetime.now(UTC).isoformat(),
            )
        )
    home.commands.clear()
    async with scheduler_env(home, tmp_path) as env:
        types = [c.get("event_type") for c in home.commands_of("subscribe_events")]
        assert "call_service" not in types


# ------------------------------ an event type that HA refuses (TASK-210.31)


async def _event_row(env: Env, agent: Agent, event_type: str) -> str:
    """Insert an event trigger as an older app stored it."""
    item = await env.ctx.db.run(
        lambda c: sched_store.insert_item(
            c,
            agent_id=agent.id,
            kind="trigger",
            spec={"type": "event", "event_type": event_type, "debounce_seconds": 0},
            run_at=None,
            limit=20,
            now=datetime.now(UTC).isoformat(),
        )
    )
    return item.id


async def _fires(env: Env, agent: Agent, event_type: str) -> None:
    before = len(env.router.of("event"))
    await env.ha.fire_event(event_type, {"n": 1})
    await wait_until(lambda: len(env.router.of("event")) == before + 1)
    assert env.router.of("event")[-1].agent_id == agent.id


@pytest.mark.parametrize("ha_first", [True, False])
async def test_a_refused_event_type_does_not_stop_the_app_start(
    home: FakeHA, tmp_path: Path, caplog: pytest.LogCaptureFixture, ha_first: bool
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        admin = await env.agent(
            tools__self=True,
            tools__ha={"level": "admin"},
            scheduling__debounce_seconds=0,
        )
        bad = await _event_row(env, admin, "state_reported")
        good = await _event_row(env, admin, "zone_event")
        if ha_first:
            # The client is connected before the scheduler starts.
            await env.scheduler.stop()
            await env.scheduler.start(env.ctx)
            await _check_refused(env, admin, bad, good)
            return
    await home.restart()
    up = asyncio.get_running_loop().call_later(0.3, home.up)
    try:
        async with scheduler_env(home, tmp_path) as env:
            await _check_refused(env, admin, bad, good)
    finally:
        up.cancel()
    assert "HA refuses the subscription to state_reported events" in caplog.text


async def _check_refused(env: Env, admin: Agent, bad: str, good: str) -> None:
    async def recorded() -> bool:
        return bool(await env.events(admin))

    await eventually(recorded)
    [event] = await env.events(admin)
    assert (event["subscription_id"], event["outcome"]) == (bad, "denied")
    assert event["detail"].startswith("ha_refused: home_assistant_error: Event filter")
    listed = await env.call(admin, "self.list", {"kind": "trigger"})
    errors = {i["item_id"]: i.get("error") for i in listed.data}
    assert errors[good] is None
    assert errors[bad].startswith("HA refuses this event type: ")
    assert all(i["enabled"] for i in listed.data)
    await _fires(env, admin, "zone_event")
    # The next connect tries once more. The same reason makes no new record.
    sent = len(env.ha.commands_of("subscribe_events"))
    count = env.ctx.ha.connect_count
    await env.ha.restart()
    env.ha.up()
    await wait_until(lambda: env.ctx.ha.connect_count == count + 1)
    await wait_until(
        lambda: any(
            c.get("event_type") == "state_reported"
            for c in env.ha.commands_of("subscribe_events")[sent:]
        )
    )
    await _fires(env, admin, "zone_event")
    events = await env.events(admin)
    assert [e["outcome"] for e in events].count("denied") == 1


async def test_a_type_that_ha_refuses_later_shows_in_the_new_trigger(
    home: FakeHA, tmp_path: Path
) -> None:
    """The app user lost its administrator right: HA then refuses a type that
    worked. The trigger works again when the right is back."""
    async with scheduler_env(home, tmp_path) as env:
        admin = await env.agent(
            tools__self=True,
            tools__ha={"level": "admin"},
            scheduling__debounce_seconds=0,
        )
        first = await env.create(admin, "subscription", {"event_type": "zone_event"})

        def refuse(_ha: FakeHA, msg: dict[str, Any]) -> None:
            if msg.get("event_type") == "zone_event":
                raise FakeCommandError("unauthorized", "Unauthorized")

        home.handlers["subscribe_events"] = refuse
        await home.restart()
        home.up()

        async def recorded() -> bool:
            return bool(await env.events(admin))

        await eventually(recorded)
        second = await env.call(
            admin,
            "self.create",
            {
                "kind": "trigger",
                "spec": _trigger("subscription", {"event_type": "zone_event"}),
            },
        )
        assert second.ok
        assert "unauthorized" in second.data["error"]
        events = await env.events(admin)
        assert {e["subscription_id"] for e in events} == {
            first,
            second.data["item_id"],
        }
        del home.handlers["subscribe_events"]
        await home.restart()
        home.up()
        await wait_until(lambda: "zone_event" in env.scheduler._ha_subs)
        listed = await env.call(admin, "self.list", {"kind": "trigger"})
        assert [i.get("error") for i in listed.data] == [None, None]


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


async def test_the_prompt_view_of_an_item_holds_no_changing_time(
    home: FakeHA, tmp_path: Path
) -> None:
    async with scheduler_env(home, tmp_path) as env:
        agent = await env.agent(**READ_HALL)
        cron = await env.create(
            agent, "schedule", {"type": "cron", "cron": "0 4 * * *", "note": "daily"}
        )
        listed = await env.call(agent, "self.list", {"kind": "trigger"})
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
