"""The planned shutdown and the maintenance mode (TASK-288, design-machine
section 22), on a fake Incus API. Each way that can start an agent is here. The
model calls are in ``test_maintenance_models.py``, and the host is in
``test_maintenance_host.py``."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.common.people import PERSON, Person
from hagent_app.http import HttpServer
from hagent_app.http.errors import ApiError
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine import lifecycle
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.lifecycle import machine_name
from hagent_app.maintenance import MaintenanceError, service
from hagent_app.maintenance.api import MaintenanceApi
from hagent_app.router import InvocationRequest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import NewerDatabaseError
from helpers.migrations import before
from helpers.wait import polls, wait_until
from test_machine_a2a import _pair
from test_machine_chat import Env, _chat
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_outside_service import Outside
from test_outside_service import out as out  # noqa: PLC0414 - the fixture
from test_rooms import Rooms, _linked
from test_rooms import rooms as rooms  # noqa: PLC0414 - the fixture

SECRET = "sk-secret-of-the-app"
MIGRATION = 20261230023222


async def eventually(check: Callable[[], Awaitable[bool]]) -> None:
    for _ in polls():
        if await check():
            return
        await asyncio.sleep(0.01)
    pytest.fail("the state did not come")


@dataclass
class Mode:
    """The maintenance mode of one test app. The test moves the clock."""

    env: Env
    api: TestClient[Any, Any]
    person: list[Person] = field(default_factory=list)

    async def call(
        self, method: str, path: str = "", body: Any = None, status: int = 200
    ) -> Any:
        response = await self.api.request(method, f"/api/maintenance{path}", json=body)
        found = await response.json()
        assert response.status == status, found
        return found

    async def plan(self, prepare: int = 300, **body: Any) -> Any:
        return await self.call(
            "POST", body={"prepare_seconds": prepare, **body}, status=201
        )

    async def step(self, seconds: float = 0) -> None:
        self.env.clock.shift += timedelta(seconds=seconds)
        await self.env.maintenance.step()

    async def on(self, **body: Any) -> None:
        """Go into the maintenance mode at once."""
        await self.plan(0, **body)
        await self.step()
        assert await self.state() == "maintenance"
        assert self.env.maintenance.gate.sealed

    async def end(self) -> Any:
        found = await self.call("POST", "/end")
        await asyncio.gather(*self.env.maintenance._resumes)
        return found

    async def reaches(self, state: str) -> None:
        async def there() -> bool:
            return await self.state() == state

        await eventually(there)

    async def gets(
        self, agent: Agent, check: Callable[[sqlite3.Row], bool] = lambda _: True
    ) -> list[sqlite3.Row]:
        """The items that are not about the shutdown, when one passes the check."""

        async def found() -> list[sqlite3.Row]:
            return [r for r in await self.items(agent) if r["kind"] != "shutdown"]

        async def there() -> bool:
            return any(check(r) for r in await found())

        await eventually(there)
        return await found()

    async def state(self) -> str:
        return cast("str", (await self.call("GET"))["state"])

    async def row(self, agent: Agent) -> dict[str, Any]:
        found = await self.call("GET")
        (one,) = [a for a in found["current"]["agents"] if a["agent_id"] == agent.id]
        return cast("dict[str, Any]", one)

    async def notices(self, agent: Agent) -> list[dict[str, Any]]:
        """The items of the shutdown that the agent reads now, also acked."""
        found = [i for i in await self.env.read(agent.id) if i["kind"] == "shutdown"]
        if found:
            await self.env.ack(agent.id, *[i["id"] for i in found])
        return found

    async def ready(
        self,
        agent: Agent,
        note: Any = None,
        *,
        status: int = 200,
        shutdown: Any = None,
        **more: Any,
    ) -> Any:
        """The agent is ready for the open shutdown, or for ``shutdown``."""
        if shutdown is None:
            _, seen = await self.env.call(agent.id, "GET", "/shutdown")
            shutdown = seen.get("shutdown_id", "none")
        body = {"shutdown_id": shutdown, "note": note, **more}
        got, found = await self.env.call(agent.id, "POST", "/shutdown/ready", body)
        assert got == status, found
        return found

    def runs(self, agent: Agent) -> bool:
        name = machine_name(self.env.machine._machines().config, agent.id)
        found = self.env.fake.instances.get(name, {})
        return bool(found.get("status") == "Running")

    @property
    def starts(self) -> int:
        return self.env.fake.start_requests

    async def items(self, agent: Agent) -> list[sqlite3.Row]:
        return await self.env.db(
            "SELECT * FROM machine_inbox WHERE agent_id = ? ORDER BY id", agent.id
        )


@pytest.fixture
async def mode(env: Env) -> AsyncIterator[Mode]:
    found: list[Person] = []
    http = HttpServer(host="127.0.0.1", port=0)

    @web.middleware
    async def session(request: web.Request, handler: Any) -> web.StreamResponse:
        for person in found:
            request[PERSON] = person
        return cast("web.StreamResponse", await handler(request))

    http.add_middleware(session)
    http.add_routes(MaintenanceApi(env.maintenance, lambda: [SECRET]).routes())
    api = TestClient(TestServer(http.make_app()))
    await api.start_server()
    try:
        yield Mode(env, api, found)
    finally:
        await env.maintenance.close()
        await api.close()


# ------------------------------------------------------------- the notice


async def test_each_running_agent_gets_the_notice(mode: Mode) -> None:
    env = mode.env
    ada, ben = await env.machine_agent(name="Ada"), await env.machine_agent(name="Ben")
    off = await env.machine_agent(name="Off")
    await env.h.agents.set_enabled(off.id, False)
    await wait_until(lambda: not mode.runs(off))
    assert env.machine.records is not None
    assert await env.machine.records.look()
    mode.person.append(Person("p1", "Kim"))
    found = await mode.plan(120, expected_seconds=600, reason=" A new\nversion ")
    current = found["current"]
    assert found["state"] == current["state"] == "planned"
    assert (current["by"], current["origin"]) == ("Kim", "ui")
    assert [(a["name"], a["status"], a["starts_again"]) for a in current["agents"]] == [
        ("Ada", "preparing", True),
        ("Ben", "preparing", True),
        ("Off", "off", False),
    ]
    for agent in (ada, ben):
        (item,) = await mode.notices(agent)
        assert (item["inbox"], item["cause"]) == ("default", "operator")
        data = item["data"]
        text = data.pop("text")
        assert f"hagent-cli shutdown ready --shutdown {current['id']}" in text
        assert data == {
            "event": "planned",
            "shutdown_id": current["id"],
            "stops_at": current["stops_at"],
            "prepare_seconds": 120,
            "expected_seconds": 600,
            "reason": "A new version",
        }
        assert item["deadline"] == current["stops_at"]
        # The agent also reads it with no item.
        status, seen = await env.call(agent.id, "GET", "/shutdown")
        assert status == 200
        assert (seen["state"], seen["stops_at"]) == ("planned", current["stops_at"])
        assert 110 <= seen["seconds_left"] <= 120
    assert await mode.items(off) == []
    # A look puts no second notice, and all works as normal.
    await mode.step()
    assert await mode.notices(ada) == []
    assert await mode.state() == "planned"


async def test_the_notice_comes_first_and_passes_a_full_inbox(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await env.submit(_chat(agent.id, "older"))

    async def there() -> bool:
        return bool(await mode.items(agent))

    await eventually(there)
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 1)
    await mode.plan()
    # The agent takes one item for each read.
    (first,) = await env.read(agent.id, limit=1)
    (second,) = await env.read(agent.id, limit=1)
    assert (first["kind"], second["kind"]) == ("shutdown", "message")


async def test_two_notices_never_merge(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan()
    await mode.call("POST", "/cancel")
    await mode.plan()
    events = [(i["kind"], i["state"]) for i in await mode.items(agent)]
    assert events == [
        ("shutdown", "expired"),
        ("shutdown", "queued"),
        ("shutdown", "queued"),
    ]


async def test_an_agent_that_starts_later_gets_the_notice_too(mode: Mode) -> None:
    await mode.plan()
    # No agent runs, but this step comes after the next start.
    agent = await mode.env.machine_agent()
    assert mode.env.machine.records is not None
    assert await mode.env.machine.records.look()
    await mode.step()
    (item,) = await mode.notices(agent)
    assert item["data"]["event"] == "planned"


async def test_the_operator_cannot_remove_the_notice(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan()
    (row,) = await mode.items(agent)
    item = inbox_rows.item_id(row["id"])
    response = await mode.env.api.post(
        f"/api/agents/{agent.id}/machine/inbox/{item}/remove"
    )
    assert response.status == 409


@pytest.mark.parametrize(
    "body",
    [
        {"prepare_seconds": -1},
        {"prepare_seconds": 86401},
        {"prepare_seconds": True},
        {"expected_seconds": 604801},
        {"expected_seconds": "5"},
        {"reason": 5},
        {"reason": "x" * 501},
        {"other": 1},
        [],
    ],
)
async def test_a_bad_request_plans_nothing(mode: Mode, body: Any) -> None:
    found = await mode.call("POST", body=body, status=400)
    assert found["error"]["code"] == "invalid_request"
    assert await mode.state() == "off"


async def test_the_defaults_and_one_open_shutdown(mode: Mode) -> None:
    await mode.env.machine_agent()
    found = await mode.call("POST", body={}, status=201)
    current = found["current"]
    assert (current["prepare_seconds"], current["expected_seconds"]) == (300, 300)
    assert (current["reason"], current["by"]) == (None, None)
    again = await mode.call("POST", body={}, status=409)
    assert again["error"]["code"] == "maintenance_open"
    early = await mode.call("POST", "/end", status=409)
    assert early["error"]["code"] == "not_in_maintenance"


# ------------------------------------------------------------------ ready


async def test_the_mode_begins_when_each_agent_is_ready(mode: Mode) -> None:
    ada, ben = [await mode.env.machine_agent(name=n) for n in ("Ada", "Ben")]
    await mode.plan()
    found = await mode.ready(ada, f" The lamp is\nsafe {SECRET}")
    assert found["note"] == f"The lamp is safe {SECRET}"
    await mode.step()
    assert await mode.state() == "planned"
    row = await mode.row(ada)
    assert row["status"] == "ready"
    # The operator sees the note, but no secret of the app.
    assert row["note"].startswith("The lamp is safe")
    assert SECRET not in row["note"]
    # A second call replaces the note.
    await mode.ready(ada, "All saved")
    assert (await mode.row(ada))["note"] == "All saved"
    await mode.ready(ben)
    await mode.step()
    assert await mode.state() == "maintenance"
    assert not mode.runs(ada)
    assert not mode.runs(ben)


async def test_the_turn_of_a_ready_agent_can_end(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await mode.plan()
    (item,) = await env.read(agent.id)
    await mode.ready(agent)
    await mode.step()
    assert await mode.state() == "planned"
    await env.ack(agent.id, item["id"])
    await mode.step()
    assert await mode.state() == "maintenance"


async def test_a_turn_with_no_end_holds_the_stop_for_30_seconds(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan()
    assert await mode.env.read(agent.id, lease=300)
    await mode.ready(agent)
    await mode.step(29)
    assert await mode.state() == "planned"
    await mode.step(2)
    assert await mode.state() == "maintenance"


async def test_with_no_answer_the_time_runs_out(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan(60)
    await mode.step(59)
    assert await mode.state() == "planned"
    await mode.step(2)
    assert await mode.state() == "maintenance"
    # The notice is over, so the agent never prepares after its return.
    (row,) = await mode.items(agent)
    assert row["state"] == "expired"


async def test_with_no_running_agent_the_mode_begins_at_once(mode: Mode) -> None:
    await mode.plan()
    await mode.step()
    assert await mode.state() == "maintenance"


@pytest.mark.parametrize(
    "body", [{"note": 5}, {"note": "x" * 501}, {"other": 1}, {"shutdown": 5}]
)
async def test_a_bad_ready_call(mode: Mode, body: Any) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan()
    found = await mode.ready(agent, status=400, **body)
    assert found["error"]["code"] == "bad_request"
    assert (await mode.row(agent))["status"] == "preparing"


async def test_ready_with_no_planned_shutdown(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    found = await mode.ready(agent, status=409)
    assert found["error"]["code"] == "conflict"
    assert await mode.env.call(agent.id, "GET", "/shutdown") == (200, {"state": "none"})


# ----------------------------------------------------------------- cancel


async def test_a_cancel_tells_each_agent_that_got_the_notice(mode: Mode) -> None:
    env = mode.env
    ada, ben = [await env.machine_agent(name=n) for n in ("Ada", "Ben")]
    await mode.plan()
    (seen,) = await env.read(ada.id)
    found = await mode.call("POST", "/cancel")
    assert (found["state"], found["last"]["state"]) == ("off", "cancelled")
    (item,) = await env.read(ada.id)
    assert item["data"]["event"] == "cancelled"
    assert (await env.ack(ada.id, seen["id"]))["acked"] == [seen["id"]]
    # Ben did not read the notice: it goes, and only the cancel stays.
    assert [i["data"]["event"] for i in await mode.notices(ben)] == ["cancelled"]
    await mode.step(3600)
    assert await mode.state() == "off"
    assert mode.runs(ada)
    again = await mode.call("POST", "/cancel", status=409)
    assert again["error"]["code"] == "no_shutdown"


async def test_no_cancel_after_the_stop_began(mode: Mode) -> None:
    await mode.on()
    found = await mode.call("POST", "/cancel", status=409)
    assert found["error"]["code"] == "already_stopping"
    assert await mode.state() == "maintenance"


# ------------------------------------------- the block, for each kind of start


async def _nothing_runs(mode: Mode, *agents: Agent) -> None:
    """Give each task its time: no machine started, and none runs."""
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert not any(mode.runs(a) for a in agents)


@pytest.mark.parametrize("trigger", ["schedule", "event", "invoke", "chat"])
async def test_an_invocation_waits_in_the_inbox(mode: Mode, trigger: str) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await mode.on()
    starts = mode.starts
    request = (
        _chat(agent.id, "hello")
        if trigger == "chat"
        else InvocationRequest(agent.id, trigger)
    )
    await env.submit(request)
    await mode.gets(agent)
    await _nothing_runs(mode, agent)
    assert mode.starts == starts
    await mode.end()
    assert mode.runs(agent)
    kinds = {i["kind"] for i in await env.read(agent.id)}
    assert "shutdown" in kinds
    assert len(kinds) == 2


async def test_the_same_trigger_merges_as_for_a_stopped_machine(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await mode.on()
    fire = InvocationRequest(agent.id, "schedule", caller={"trigger_id": "sched-1"})
    for count in (1, 2, 3):
        await env.submit(fire)

        def merged(row: sqlite3.Row, wanted: int = count) -> bool:
            return bool(json.loads(row["data"])["count"] == wanted)

        (row,) = await mode.gets(agent, merged)
        assert row["kind"] == "trigger"


async def test_room_messages_wait(mode: Mode, rooms: Rooms) -> None:
    ada, ben = await _linked(mode.env, "Ada", "Ben")
    room = await rooms.room(ada, ben)
    await rooms.agent(ben, "PUT", "/hearing", {"hears": True})
    await mode.on()
    starts = mode.starts
    await rooms.say(room, ada)
    await rooms.queued(ada)
    mode.env.rooms.service.now = lambda: datetime.now(UTC) + timedelta(seconds=60)
    await mode.env.rooms.service._hand_over_due()
    await _nothing_runs(mode, ada, ben)
    assert mode.starts == starts
    await mode.end()
    assert mode.runs(ada)
    assert mode.runs(ben)


async def test_a_message_of_a_connected_program_waits(mode: Mode, out: Outside) -> None:
    agent = await mode.env.machine_agent()
    program = await out.program(agent)
    await mode.on()
    starts = mode.starts
    sent = await program.tool("send_message", agent=agent.id, text="hello")
    assert "message_id" in sent, sent
    await _nothing_runs(mode, agent)
    assert mode.starts == starts


async def test_the_app_sends_no_peer_message_to_a_port(mode: Mode) -> None:
    """A peer message then becomes an inbox item, as for a stopped machine."""
    _, receiver = await _pair(mode.env, port=9009)
    a2a = mode.env.machine.a2a
    assert a2a is not None
    assert await a2a.has_port(receiver)
    await mode.on()
    assert not await a2a.has_port(receiver)


async def test_a_peer_message_waits(mode: Mode) -> None:
    sender, receiver = await _linked(mode.env, "Ada", "Ben")
    await mode.on()
    starts = mode.starts
    block = {"agent_id": sender.id, "agent_name": "Ada", "depth": 1}
    await mode.env.submit(
        InvocationRequest(receiver.id, "peer", text="hello", caller={"peer": block})
    )
    await mode.gets(receiver, lambda r: r["kind"] == "peer")
    await _nothing_runs(mode, sender, receiver)
    assert mode.starts == starts


@pytest.mark.parametrize("action", ["start", "restart"])
async def test_the_operator_cannot_start_a_machine(mode: Mode, action: Any) -> None:
    agent = await mode.env.machine_agent()
    await mode.on()
    with pytest.raises(ApiError) as found:
        await mode.env.machine.step(agent.id, action)
    assert (found.value.status, found.value.code) == (409, "maintenance")
    await _nothing_runs(mode, agent)


async def test_changes_of_agents_start_nothing_until_the_end(mode: Mode) -> None:
    env = mode.env
    asleep = await env.machine_agent(name="Asleep")
    await env.h.agents.set_enabled(asleep.id, False)
    await wait_until(lambda: not mode.runs(asleep))
    await mode.on()
    starts = mode.starts
    # A new agent, and an agent that a person turns on.
    new = await env.h.agent(kind="machine", name="New")
    await env.h.agents.set_enabled(asleep.id, True)

    async def wanted() -> bool:
        rows = await env.db("SELECT 1 FROM shutdown_agents WHERE wants = 1")
        return len(rows) == 2

    await eventually(wanted)
    await _nothing_runs(mode, new, asleep)
    assert mode.starts == starts
    await mode.end()
    assert mode.runs(new)
    assert mode.runs(asleep)
    # They did not run before, so they get no item.
    assert await mode.items(new) == await mode.items(asleep) == []


async def test_the_outer_shell_and_the_runtime_refuse_each_start(mode: Mode) -> None:
    """The last guard, for a way that no other test names."""
    agent = await mode.env.machine_agent()
    await mode.on()
    starts = mode.starts
    machines = mode.env.machine._machines()
    with pytest.raises(MaintenanceError):
        await machines.start(agent.id)
    await mode.env.machine.ensure(agent.id)
    await mode.env.machine.converge(agent.id)
    async with mode.env.machine._agent_lock(agent.id):
        await mode.env.machine._run_machine(agent.id)
    assert mode.starts == starts


async def test_a_machine_that_the_host_starts_stops_again(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await mode.on()
    name = machine_name(env.machine._machines().config, agent.id)
    env.fake.started(name)
    # The agent of this machine can do nothing before the stop.
    for path in ("/self", "/inbox", "/shutdown", "/ha/api/states"):
        status, found = await env.call(agent.id, "GET", path)
        assert (status, found["error"]["code"]) == (503, "maintenance")
    status, found = await env.call(agent.id, "POST", "/llm/anthropic/v1/messages", {})
    assert (status, found["type"]) == (503, "error")
    assert env.machine.records is not None
    assert await env.machine.records.look()
    # The step ends with a look, which writes the mark.
    await wait_until(lambda: not mode.runs(agent) and not env.machine._moves)
    # The loop finds it too, for example when the event of Incus is lost.
    env.fake.started(name)
    await env.db("UPDATE machine_state_marks SET running = 1")
    await mode.step()
    assert not mode.runs(agent)


# ------------------------------------------------------- restart and update


async def _restart(mode: Mode, down: Callable[[], None] = lambda: None) -> None:
    """Stop the machine harness and the maintenance mode, and start them again as
    ``app.py`` does: the gate first. ``down`` runs while the app is off."""
    env = mode.env
    await env.machine.stop()
    await env.maintenance.stop()
    env.maintenance.gate.open()
    down()
    await env.maintenance.start(env.ctx)
    old = env.machine
    env.machine = machine = MachineComponent(env.router.harnesses)
    machine.gate = env.maintenance.gate
    machine.shutdown = env.maintenance
    machine.wanted = env.maintenance.wanted
    machine.seen_running = env.maintenance.seen_running
    machine.rooms, machine.outputs, machine.inputs = old.rooms, old.outputs, old.inputs
    env.maintenance._machine = machine
    env.maintenance.added = machine.item_added
    await machine.start(env.ctx)
    if machine.inbox is not None:
        machine.inbox.now = env.clock


async def test_the_mode_stays_through_a_restart(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    held = await env.machine_agent(name="Held")
    await env.machine.step(held.id, "stop")
    await wait_until(lambda: not mode.runs(held))
    await wait_until(lambda: not env.machine._steps)
    await mode.on()
    for _ in range(2):
        starts = mode.starts
        await _restart(mode)
        assert env.maintenance.gate.sealed
        await wait_until(env.machine._tasks[0].done)
        await mode.step(3600)
        await _nothing_runs(mode, agent, held)
        assert mode.starts == starts
        assert await mode.state() == "maintenance"
    assert (await mode.row(agent))["starts_again"]
    assert not (await mode.row(held))["starts_again"]
    # The start of the app is no wish of an agent.
    assert await env.db("SELECT 1 FROM shutdown_agents WHERE wants = 1") == []
    await mode.end()
    assert mode.runs(agent)
    assert not mode.runs(held)
    assert [i["data"]["event"] for i in await mode.notices(agent)] == ["ended"]


async def test_a_restart_in_the_time_to_prepare(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan(60)
    await _restart(mode)
    assert not mode.env.maintenance.gate.closed
    await wait_until(mode.env.machine._tasks[0].done)
    assert len(await mode.items(agent)) == 1
    await mode.step(61)
    assert await mode.state() == "maintenance"
    assert not mode.runs(agent)


async def test_a_restart_while_the_machines_stop(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    env.fake.stop_gate = asyncio.Event()
    await mode.plan(0)
    task = asyncio.create_task(mode.step())
    await wait_until(lambda: env.maintenance.gate.closed)
    await mode.reaches("stopping")
    assert (await mode.row(agent))["status"] == "stopping"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    env.fake.stop_gate.set()
    await _restart(mode)
    assert env.maintenance.gate.closed
    await mode.step()
    assert await mode.state() == "maintenance"
    assert not mode.runs(agent)
    assert (await mode.row(agent))["starts_again"]


async def test_the_mode_stays_after_a_try_with_an_older_release(tmp_path: Path) -> None:
    file = tmp_path / "hagent.db"
    conn = connect(file)
    assert MIGRATION in migrate(conn)
    conn.execute(
        "INSERT INTO shutdowns (id, state, origin, prepare_seconds, expected_seconds,"
        " created_at, stops_at) VALUES ('s', 'maintenance', 'host', 0, 0, 'x', 'x')"
    )
    conn.close()
    database = connect(file)
    # The older release does not open it and changes nothing (TASK-292.19).
    with pytest.raises(NewerDatabaseError):
        migrate(database, before(tmp_path, MIGRATION))
    # The newer release is in the mode again.
    assert migrate(database) == []
    state = database.execute("SELECT state FROM shutdowns").fetchone()[0]
    assert state == "maintenance"
    database.close()


# ------------------------------------------------------------------- the end


async def test_the_agents_that_ran_start_again_with_the_real_length(mode: Mode) -> None:
    env = mode.env
    ada, ben = [await env.machine_agent(name=n) for n in ("Ada", "Ben")]
    idle = await env.machine_agent(name="Idle")
    # The machine of this agent stopped by itself: no work asks for it.
    name = machine_name(env.machine._machines().config, idle.id)
    env.fake.instances[name]["status"] = "Stopped"
    assert env.machine.records is not None
    for _ in range(2):  # the first look can wait for the event of Incus
        await env.machine.records.look()
    await mode.on(expected_seconds=300, reason="A new version")
    # The operator stops one of them for good.
    await env.machine.step(ben.id, "stop")
    await wait_until(lambda: not env.machine._steps)
    env.clock.shift += timedelta(seconds=754)
    found = await mode.end()
    assert (found["state"], found["current"]) == ("off", None)
    last = found["last"]
    assert last["state"] == "ended"
    assert 754 <= last["seconds"] <= 760
    assert not env.maintenance.gate.closed
    assert [mode.runs(a) for a in (ada, ben, idle)] == [True, False, False]
    (item,) = await mode.notices(ada)
    assert item["data"] | {"text": ""} == {
        "event": "ended",
        "shutdown_id": last["id"],
        "stopped_at": last["closed_at"],
        "ended_at": last["ended_at"],
        "seconds": last["seconds"],
        "expected_seconds": 300,
        "reason": "A new version",
        "text": "",
    }
    states = await env.db(
        "SELECT kind, cause, reason FROM machine_states WHERE agent_id = ?"
        " ORDER BY id DESC LIMIT 2",
        ada.id,
    )
    assert [tuple(r) for r in states] == [
        ("start", "app", "The maintenance mode ended"),
        ("stop", "app", "The maintenance mode began"),
    ]
    # Work starts the other agent again as each day.
    await env.submit(_chat(idle.id, "hello"))
    await wait_until(lambda: mode.runs(idle))


async def test_an_end_while_a_machine_stops(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    env.fake.stop_gate = asyncio.Event()
    await mode.plan(0)
    task = asyncio.create_task(mode.step())
    await mode.reaches("stopping")
    ending = asyncio.create_task(mode.end())
    await mode.reaches("off")
    env.fake.stop_gate.set()
    await asyncio.gather(task, ending)
    assert await mode.state() == "off"
    assert not env.maintenance.gate.closed
    assert mode.runs(agent)


async def test_a_machine_that_does_not_stop_holds_the_mode_back(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = mode.env
    agent = await env.machine_agent()

    async def broken(self: Any, agent_id: str) -> None:
        del self, agent_id
        msg = "Incus is away"
        raise lifecycle.MachineError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle.Machines, "stop", broken)
        await mode.plan(0)
        await mode.step()
        assert await mode.state() == "stopping"
        assert (await mode.row(agent))["status"] == "stopping"
        # It still runs, but it can do nothing.
        status, _ = await env.call(agent.id, "GET", "/self")
        assert status == 503
    await mode.step()
    assert await mode.state() == "maintenance"


# ------------------------------------------------------------------ the loop


async def test_the_loop_moves_the_state_on(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "TICK_SECONDS", 0.01)
    env = mode.env
    agent = await env.machine_agent()
    runner = service.Runner(env.maintenance)
    await runner.start(env.ctx)
    try:
        await mode.plan(300)
        await mode.ready(agent)
        await mode.reaches("maintenance")
        await mode.call("POST", "/end")
        await wait_until(lambda: mode.runs(agent))
    finally:
        await runner.stop()
