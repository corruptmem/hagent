"""Event triggers on the derived radio events (TASK-254.3).

The tests run the real tools component and the real scheduler against
``FakeHA``. A fake radio store sends ``RadioEvent`` lists to the listener of
the scheduler, as ``RadioStore`` does after each write. The addresses and
identities are made up.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.service import AgentService
from hagent_app.app import App
from hagent_app.config import Config
from hagent_app.ha import HAClient
from hagent_app.http.events import ChangeEvents
from hagent_app.radio.store import RadioEvent
from hagent_app.scheduler import SchedulerComponent
from hagent_app.scheduler import store as sched_store
from hagent_app.scheduler.specs import RADIO_EVENT_TYPE, SPEC_CHECKS
from hagent_app.storage import Database
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.jump_clock import jump_clock
from helpers.scheduling import keep_limits, set_limits
from helpers.wait import polls, wait_until
from test_scheduler import FakeRouter

IDENTITY = "phone_a"
RADIO = {"tools__radio": True}
SPECS = "hagent_app.scheduler.specs"


@pytest.fixture(autouse=True)
def limits(monkeypatch: pytest.MonkeyPatch) -> None:
    keep_limits(monkeypatch)


@pytest.fixture
def no_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """No 60 s floor for unfiltered device triggers, so a test can wait
    for the delivery."""
    monkeypatch.setattr(f"{SPECS}.RADIO_UNFILTERED_DEBOUNCE_SECONDS", 0.0)


@dataclass
class FakeRadio:
    """The event side of the radio store."""

    listeners: list[Callable[[Sequence[RadioEvent]], None]] = field(
        default_factory=list
    )

    def subscribe_events(
        self, listener: Callable[[Sequence[RadioEvent]], None]
    ) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def emit(self, *events: RadioEvent) -> None:
        for listener in list(self.listeners):
            listener(list(events))


@dataclass
class Env:
    tools: ToolsComponent
    scheduler: SchedulerComponent
    router: FakeRouter
    agents: AgentService
    radio: FakeRadio
    db: Database

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("name", f"Agent {uuid.uuid4().hex[:6]}")
        set_limits(changes)
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def trigger(self, agent: Agent, **spec: Any) -> ToolResult:
        """Create an event trigger, as the declarations of a code agent do.

        TASK-255.3 removed the tool ``self.create``. The declarations of a
        code agent (``code/declarations.py``) run the same spec check and
        write to the same state store. The result keeps the form of a tool
        result."""
        current = await self.agents.get(agent.id)
        env = self.tools.executor().env
        try:
            checked = SPEC_CHECKS["trigger"](
                ToolContext(current), env, {"type": "event", **spec}
            )
            data = await self.scheduler.state_store.create(agent.id, "trigger", checked)
        except (StoreError, ScopeDeniedError) as err:
            return ToolResult(ok=False, error_code=err.code, error=err.message)
        return ToolResult(ok=True, data=data)


@pytest.fixture
def home(fake_ha: FakeHA) -> FakeHA:
    populate(fake_ha)
    return fake_ha


@asynccontextmanager
async def radio_env(ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    config = Config(
        ha_url=ha.url,
        ha_token=ha.token,
        data_dir=tmp_path,
        port=0,
        options={"scheduler": {"timezone": "UTC"}},
    )
    events = ChangeEvents()
    tools = ToolsComponent(events)
    router = FakeRouter()
    scheduler = SchedulerComponent(router, tools, events)
    radio = FakeRadio()
    scheduler.radio = radio
    client = HAClient(ha.url, ha.token, backoff_initial=0.05, backoff_max=0.1)
    app = App(config, [tools, scheduler], client=client)
    ctx = await app.start()
    try:
        registry = tools.registry
        assert registry is not None
        await wait_until(lambda: ctx.states.ready and not registry.stale)
        yield Env(tools, scheduler, router, AgentService(ctx.db, events), radio, ctx.db)
    finally:
        await app.stop()
    assert radio.listeners == []


def _new(n: int) -> RadioEvent:
    return RadioEvent("device_new", 1_766_052_000.0 + n, f"AA:BB:CC:00:02:{n:02X}")


@pytest.mark.usefixtures("no_floor")
async def test_a_burst_of_adverts_gives_one_fire(
    home: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with radio_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **RADIO)
        created = await env.trigger(
            agent, radio_events=["device_new"], debounce_seconds=0.5
        )
        assert created.ok, created.error
        # 40 writes of the store in quick succession, each with new devices:
        # a burst of adverts from 80 addresses.
        with jump_clock(monkeypatch):
            for n in range(40):
                env.radio.emit(_new(2 * n), _new(2 * n + 1))
                await asyncio.sleep(0.005)
            await wait_until(lambda: len(env.router.requests) >= 1)
            await asyncio.sleep(0.8)
        [request] = env.router.requests
        assert request.source == "event"
        assert request.data["count"] == 80
        assert request.data["subscription"]["event_type"] == RADIO_EVENT_TYPE
        assert request.data["trigger"]["radio_events"] == ["device_new"]
        last = request.data["events"][-1]["data"]
        assert last["kind"] == "device_new"
        assert last["address"] == "AA:BB:CC:00:02:4F"
        # The delivery shows the newest events only.
        assert len(request.data["events"]) <= 10


async def test_a_radio_trigger_needs_the_radio_group(
    home: FakeHA, tmp_path: Path
) -> None:
    async with radio_env(home, tmp_path) as env:
        agent = await env.agent()
        result = await env.trigger(agent, radio_events=["device_new"])
        assert result.error_code == "tool_off"


@pytest.mark.parametrize(
    "spec",
    [
        {"radio_events": ["device_new"], "event_type": "zha_event"},
        {"radio_events": []},
        {"radio_events": ["device_new", "device_new"]},
        {"radio_events": ["advert"]},
        {"entity_ids": ["light.hall"], "identity": IDENTITY},
        {"radio_events": ["device_new"], "include_own_writes": True},
        {"radio_events": ["device_new", "device_gone"], "first": True},
        {"radio_events": ["device_new"], "reasons": ["silent"]},
        {"radio_events": ["device_gone"], "reasons": ["silent", "silent"]},
        {"radio_events": ["device_gone"], "reasons": ["link"]},
        {"entity_ids": ["light.hall"], "first": True},
    ],
)
async def test_a_bad_radio_spec_is_refused(
    home: FakeHA, tmp_path: Path, spec: dict[str, Any]
) -> None:
    async with radio_env(home, tmp_path) as env:
        agent = await env.agent(tools__ha__admin=True, **RADIO)
        result = await env.trigger(agent, **spec)
        assert result.error_code == "invalid_spec", result.error


@pytest.mark.usefixtures("no_floor")
async def test_a_trigger_after_the_scope_goes_is_denied(
    home: FakeHA, tmp_path: Path
) -> None:
    async with radio_env(home, tmp_path) as env:
        agent = await env.agent(scheduling__debounce_seconds=0, **RADIO)
        created = await env.trigger(
            agent, radio_events=["device_gone"], debounce_seconds=0.05
        )
        assert created.ok, created.error
        data = json.loads(agent.definition.model_dump_json(by_alias=True))
        data["tools"]["radio"] = False
        await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
        env.radio.emit(RadioEvent("device_gone", 1_766_052_000.0, "AA:BB:CC:00:04:01"))

        async def recorded() -> list[dict[str, Any]]:
            return await env.db.run(lambda c: sched_store.list_events(c, agent.id))

        for _ in polls():
            if await recorded():
                break
            await asyncio.sleep(0.02)
        [row] = await recorded()
        assert (row["outcome"], row["detail"]) == ("denied", "tool_off")
        assert row["event_type"] == RADIO_EVENT_TYPE
        assert env.router.requests == []
