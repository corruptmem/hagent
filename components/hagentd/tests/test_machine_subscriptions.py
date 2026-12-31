"""The /subscriptions panel of a machine agent (TASK-210.28).

The tests run the real scheduler against ``FakeHA`` with the sample home, as
``test_scheduler.py`` does. The routes run on a small aiohttp app. Nothing in
the machine can create a trigger yet, so the tests create each trigger with the
state store of the scheduler.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentDefinition, AgentReader
from hagent_app.http.server import _error_middleware
from hagent_app.machine.subscriptions_api import SubscriptionsApi
from hagent_app.scheduler import store as sched_store
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.other_kind import other_kind
from helpers.scheduling import keep_limits, set_limits
from test_scheduler import Env, eventually, scheduler_env

READ_HALL = {"level": "read", "scope": {"entities": ["light.hall"]}}


@pytest.fixture
def home(fake_ha: FakeHA) -> FakeHA:
    populate(fake_ha)
    return fake_ha


@pytest.fixture
def no_debounce(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduler delivers an event at once, and not after 5 s."""
    keep_limits(monkeypatch)
    set_limits({"scheduling__debounce_seconds": 0})


@dataclass
class Box:
    env: Env
    api: TestClient[Any, Any]

    async def machine(self) -> Agent:
        data = definition(
            name=f"Watch {uuid.uuid4().hex[:6]}", kind="machine", tools__ha=READ_HALL
        )
        return await self.env.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def trigger(self, agent: Agent, spec: dict[str, Any]) -> str:
        made = await self.env.scheduler.state_store.create(agent.id, "trigger", spec)
        return str(made["id"])

    async def listed(self, agent: Agent) -> list[dict[str, Any]]:
        got = await self.api.get(f"/api/agents/{agent.id}/machine/subscriptions")
        assert got.status == 200, await got.text()
        items: list[dict[str, Any]] = (await got.json())["items"]
        return items

    async def switch(self, agent: Agent, item: str, on: bool) -> int:
        path = f"/api/agents/{agent.id}/machine/subscriptions/{item}/enabled"
        got = await self.api.put(path, json={"enabled": on})
        return got.status

    async def events(self, agent: Agent) -> list[dict[str, Any]]:
        return await self.env.ctx.db.run(lambda c: sched_store.list_events(c, agent.id))


@asynccontextmanager
async def _box(home: FakeHA, tmp_path: Path) -> AsyncIterator[Box]:
    async with scheduler_env(home, tmp_path) as env:
        ctx = env.ctx
        routes = SubscriptionsApi(
            lambda: (ctx.db, AgentReader(ctx.db)),
            lambda: env.scheduler.state_store,
            env.scheduler.next_due,
        ).routes()
        app = web.Application(middlewares=[_error_middleware])
        app.add_routes(routes)
        client: TestClient[Any, Any] = TestClient(TestServer(app))
        await client.start_server()
        try:
            yield Box(env, client)
        finally:
            await client.close()


@pytest.mark.usefixtures("no_debounce")
async def test_a_paused_event_trigger_gets_no_event_and_no_wake(
    home: FakeHA, tmp_path: Path
) -> None:
    """AC #3. A paused trigger has no HA subscription. The scheduler sees no
    event of it and starts no invocation, until the operator turns it on."""
    async with _box(home, tmp_path) as box:
        agent = await box.machine()
        item = await box.trigger(agent, {"type": "event", "entity_ids": ["light.hall"]})
        assert await box.switch(agent, item, False) == 200
        [row] = await box.listed(agent)
        assert (row["id"], row["enabled"]) == (item, False)

        await home.set_state("light.hall", "off")
        await eventually(
            lambda: _true(box.env.ha.states["light.hall"]["state"] == "off")
        )
        # The scheduler reads each event in order. An event of a trigger that is
        # on comes after the change above, so the paused trigger had its turn.
        other = await box.machine()
        await box.trigger(other, {"type": "event", "entity_ids": ["light.hall"]})
        await home.set_state("light.hall", "on")
        await eventually(lambda: _some(box.events(other)))
        assert await box.events(agent) == []
        assert box.env.router.of("schedule") == []
        assert [r.agent_id for r in box.env.router.requests] in ([], [other.id])

        assert await box.switch(agent, item, True) == 200
        await home.set_state("light.hall", "off")

        async def delivered() -> bool:
            rows = await box.events(agent)
            return any(r["outcome"] == "delivered" for r in rows)

        await eventually(delivered)
        assert agent.id in {r.agent_id for r in box.env.router.requests}
        [row] = await box.listed(agent)
        assert row["enabled"] is True
        assert row["count_24h"] == 1
        assert row["last_at"] is not None
        assert row["last_event"]["outcome"] == "delivered"
        assert row["last_event"]["entity_id"] == "light.hall"


async def test_a_paused_time_trigger_has_no_job(home: FakeHA, tmp_path: Path) -> None:
    """AC #3. A paused time trigger has no job, so it never wakes the agent."""
    async with _box(home, tmp_path) as box:
        agent = await box.machine()
        item = await box.trigger(
            agent, {"type": "time", "cron": "0 7 * * *", "deliver": "code"}
        )
        [row] = await box.listed(agent)
        assert row["next_due_at"] is not None
        assert row["trigger"]["cron"] == "0 7 * * *"
        assert (row["last_at"], row["count_24h"]) == (None, 0)

        assert await box.switch(agent, item, False) == 200
        assert box.env.job(f"item:{item}") is None
        [row] = await box.listed(agent)
        assert (row["enabled"], row["next_due_at"]) == (False, None)

        assert await box.switch(agent, item, True) == 200
        assert box.env.job(f"item:{item}") is not None


@pytest.mark.usefixtures("no_debounce")
async def test_the_operator_sets_the_inbox_of_a_trigger(
    home: FakeHA, tmp_path: Path
) -> None:
    """TASK-266.2. The next items go to the inbox. A one-off trigger keeps its
    time, and ``null`` gives ``default`` again."""
    async with _box(home, tmp_path) as box:
        agent = await box.machine()
        event = await box.trigger(
            agent, {"type": "event", "entity_ids": ["light.hall"]}
        )
        once = await box.trigger(agent, {"type": "time", "delay_seconds": 3600})
        before = {r["id"]: r for r in await box.listed(agent)}
        assert {r["inbox"] for r in before.values()} == {"default"}

        async def put(item: str, body: Any) -> tuple[int, Any]:
            path = f"/api/agents/{agent.id}/machine/subscriptions/{item}/inbox"
            got = await box.api.put(path, json=body)
            return got.status, await got.json()

        for item in (event, once):
            assert await put(item, {"inbox": "sensors"}) == (
                200,
                {"id": item, "inbox": "sensors"},
            )
        rows = {r["id"]: r for r in await box.listed(agent)}
        assert {r["inbox"] for r in rows.values()} == {"sensors"}
        assert rows[once]["next_due_at"] == before[once]["next_due_at"] is not None

        await home.set_state("light.hall", "off")
        await eventually(lambda: _true(len(box.env.router.requests) == 1))
        assert box.env.router.requests[0].inbox == "sensors"
        assert (await put(event, {"inbox": None}))[1]["inbox"] == "default"
        await home.set_state("light.hall", "on")
        await eventually(lambda: _true(len(box.env.router.requests) == 2))
        assert box.env.router.requests[1].inbox == "default"

        for item, body, status in (
            (event, {"inbox": "A b"}, 400),
            (event, {}, 400),
            ("nothing", {"inbox": "sensors"}, 404),
        ):
            assert (await put(item, body))[0] == status
        other = await box.machine()
        foreign = await box.trigger(
            other, {"type": "event", "entity_ids": ["light.hall"]}
        )
        assert (await put(foreign, {"inbox": "sensors"}))[0] == 404


async def test_the_routes_refuse_another_agent_and_bad_bodies(
    home: FakeHA, tmp_path: Path
) -> None:
    async with _box(home, tmp_path) as box:
        agent = await box.machine()
        other = await box.machine()
        item = await box.trigger(other, {"type": "event", "entity_ids": ["light.hall"]})
        # The trigger of another agent: as one that does not exist.
        assert await box.switch(agent, item, False) == 404
        assert await box.switch(agent, "nothing", False) == 404
        path = f"/api/agents/{agent.id}/machine/subscriptions/{item}/enabled"
        got = await box.api.put(path, json={"enabled": "no"})
        assert got.status == 400
        # An agent of another harness has no such panel.
        with other_kind() as kind:
            data = definition(name="Other", kind=kind, tools__ha=READ_HALL)
            made = await box.env.agents.create(
                AgentDefinition.from_json(json.dumps(data))
            )
            got = await box.api.get(f"/api/agents/{made.id}/machine/subscriptions")
            assert got.status == 404
        [row] = await box.listed(other)
        assert row["enabled"] is True


async def _true(value: bool) -> bool:
    return value


async def _some(rows: Any) -> bool:
    return bool(await rows)


# ------------------------------------------- peers and webhooks (TASK-210.44)
