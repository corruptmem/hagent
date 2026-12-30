"""The planned shutdown when something happens at a bad moment (TASK-288): a restart,
a machine that the app cannot see, a late answer, and a request at the end."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.retention import prune_machine_batch
from hagent_app.backup.control import BackupComponent, send
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.check import machine_config
from hagent_app.machine.inbox import insert_item
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.states import StateRecords
from hagent_app.maintenance.control import MaintenanceControl
from hagent_app.maintenance.service import (
    FAULT_LOOK,
    FAULT_NO_INCUS,
    FAULT_RUNS,
    TOPIC,
)
from hagent_app.storage import transaction
from helpers.wait import wait_until
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_maintenance import Mode, _nothing_runs, _restart, eventually
from test_maintenance import mode as mode  # noqa: PLC0414 - the fixture
from test_maintenance_host import Host
from test_maintenance_host import host as host  # noqa: PLC0414 - the fixture


@pytest.fixture(autouse=True)
def _only_the_test_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the pass of the app that looks at the machines after an event and each
    30 s. On a busy computer it finds a change of ``_set`` before the step that the test
    is about. A test that needs a look asks for it (``_look``). The fixture comes
    before ``env``, so it also holds for each restart of the app."""

    async def held(_: StateRecords) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(StateRecords, "run", held)


def _name(mode: Mode, agent: Agent) -> str:
    return machine_name(machine_config(mode.env.ctx.config), agent.id)


def _set(mode: Mode, agent: Agent, status: str) -> None:
    """Change the machine on the host. The app has no event and no look
    (``_only_the_test_looks``)."""
    mode.env.fake.instances[_name(mode, agent)]["status"] = status


async def _look(mode: Mode) -> None:
    assert mode.env.machine.records is not None
    for _ in range(2):  # the first look can wait for the event of Incus
        assert await mode.env.machine.records.look()


async def _idle(mode: Mode, name: str = "Idle") -> Agent:
    """An agent that is on, with a machine that stopped by itself."""
    agent = await mode.env.machine_agent(name=name)
    _set(mode, agent, "Stopped")
    await _look(mode)
    return agent


@contextmanager
def _no_harness() -> Iterator[None]:
    DESCRIPTORS.mark_unavailable(MACHINE.kind, "Incus is away")
    try:
        yield
    finally:
        DESCRIPTORS._unavailable.pop(MACHINE.kind, None)


# ------------------------------------------- no all-clear without a check


async def test_no_all_clear_while_a_machine_runs_with_no_harness(mode: Mode) -> None:
    """The app cannot stop the machine, but Incus still says that it runs."""
    agent = await mode.env.machine_agent()
    name = _name(mode, agent)
    await mode.plan(60)
    with _no_harness():
        await _restart(mode)
        # The agent can still prepare, so the stop does not come early.
        await mode.step()
        assert await mode.state() == "planned"
        await mode.step(61)
        found = await mode.call("GET")
        fault = FAULT_RUNS.format(names=name)
        assert (found["state"], found["current"]["fault"]) == ("stopping", fault)
        assert mode.env.maintenance.gate.closed
        assert (await mode.row(agent))["status"] == "stopping"
        short = {"state": "stopping", "fault": fault}
        assert await mode.env.maintenance.short() == short
        # A person stops the machine on the host.
        _set(mode, agent, "Stopped")
        await mode.step()
        assert await mode.state() == "maintenance"
    await _restart(mode)
    await mode.step()
    assert await mode.state() == "maintenance"
    assert (await mode.row(agent))["starts_again"]


async def test_no_all_clear_while_incus_does_not_answer(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    await mode.env.machine_agent()

    async def away(_: Any) -> Any:
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(IncusClient, "instances", away)
        await mode.plan(0)
        await mode.step()
        found = await mode.call("GET")
        assert (found["state"], found["current"]["fault"]) == ("stopping", FAULT_LOOK)
    await mode.step()
    assert await mode.state() == "maintenance"


async def test_only_an_installation_with_no_agent_needs_no_incus(mode: Mode) -> None:
    env = mode.env
    options = env.ctx.config.options
    machine = {**options["machine"], "incus_socket": "/nonexistent/incus.socket"}
    env.ctx = replace(
        env.ctx, config=replace(env.ctx.config, options={**options, "machine": machine})
    )
    with _no_harness():
        await _restart(mode)
        await mode.on()
        await mode.end()
        agent = await env.h.agent(kind="machine", name="New")
        # Also a deleted agent can still have its machine.
        for deleted in (False, True):
            if deleted:
                await env.h.agents.delete(agent.id)
            await mode.plan(0)
            await mode.step()
            found = await mode.call("GET")
            assert found["state"] == "stopping"
            assert found["current"]["fault"] == FAULT_NO_INCUS
            await mode.end()


async def test_a_machine_with_no_record_holds_the_mode_back(mode: Mode) -> None:
    """The first look after the start failed, so the app knows no state."""
    env = mode.env
    agent = await env.machine_agent()
    with _no_harness():
        await _restart(mode)
        await env.h.db.run(lambda c: c.execute("DELETE FROM machine_state_marks"))
        await mode.plan(0)
        await mode.step()
        assert await mode.state() == "stopping"
        assert (await mode.row(agent))["status"] == "stopping"
    await _restart(mode)
    await mode.step()
    assert await mode.state() == "maintenance"
    assert not mode.runs(agent)
    # It ran before, so it starts again.
    await mode.end()
    assert mode.runs(agent)


async def test_the_machine_of_a_deleted_agent_holds_the_mode_back(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    env.fake.stop_gate = asyncio.Event()
    await env.h.agents.delete(agent.id)
    await env.h.db.run(lambda c: prune_machine_batch(c, agent.id, limit=100))
    await mode.plan(0)
    step = asyncio.create_task(mode.step())
    await mode.reaches("stopping")
    await _nothing_runs(mode)
    assert mode.runs(agent)
    assert await mode.state() == "stopping"
    env.fake.stop_gate.set()
    await step
    await mode.step()
    assert await mode.state() == "maintenance"
    assert not mode.runs(agent)
    starts = mode.starts
    await mode.end()
    assert mode.starts == starts


async def test_the_last_list_comes_after_the_last_call(mode: Mode) -> None:
    """A machine starts on the host while the app waits for a model call."""
    env = mode.env
    agent = await _idle(mode)
    inside, ends = asyncio.Event(), asyncio.Event()

    async def call() -> None:
        with env.maintenance.gate.enter("model"):
            inside.set()
            await ends.wait()

    task = asyncio.create_task(call())
    await inside.wait()
    await mode.plan(0)
    step = asyncio.create_task(mode.step())
    await wait_until(lambda: env.maintenance.gate.sealed)
    await _nothing_runs(mode)
    _set(mode, agent, "Running")
    ends.set()
    await asyncio.gather(step, task)
    assert await mode.state() == "stopping"
    await mode.step()
    assert await mode.state() == "maintenance"
    assert not mode.runs(agent)


async def test_a_restart_checks_the_stored_mode_again(mode: Mode) -> None:
    """An older version ran meanwhile. It does not know the mode, so it started a
    machine."""
    env = mode.env
    ran, idle = await env.machine_agent(), await _idle(mode)
    await mode.on()
    before = (await mode.call("GET"))["current"]
    env.clock.shift += timedelta(seconds=60)
    with _no_harness():
        await _restart(mode, lambda: _set(mode, idle, "Running"))
        assert env.maintenance.gate.sealed
        # No step ran yet: nobody checked.
        short = {"state": "stopping", "fault": None}
        assert await env.maintenance.short() == short
        await mode.step()
        found = await env.maintenance.short()
        fault = FAULT_RUNS.format(names=_name(mode, idle))
        assert found == {"state": "stopping", "fault": fault}
        assert (await mode.call("GET"))["state"] == "stopping"
    await _restart(mode)
    await mode.step()
    after = (await mode.call("GET"))["current"]
    assert await mode.state() == "maintenance"
    assert not mode.runs(idle)
    for name in ("closed_at", "reached_at"):
        assert after[name] == before[name]
    again = {a["name"]: a["starts_again"] for a in after["agents"]}
    assert again == {a["name"]: a["starts_again"] for a in before["agents"]}
    await mode.end()
    assert mode.runs(ran)
    assert not mode.runs(idle)


async def test_a_start_that_the_app_sees_ends_the_all_clear(mode: Mode) -> None:
    """A program on the host starts a machine in the mode."""
    env = mode.env
    agent = await _idle(mode)
    await mode.on()
    before = (await mode.call("GET"))["current"]
    env.fake.stop_gate = asyncio.Event()
    env.fake.started(_name(mode, agent))
    await _look(mode)
    # No step of the loop ran yet.
    assert await mode.state() == "stopping"
    step = asyncio.create_task(mode.step())
    await _nothing_runs(mode)
    assert await mode.state() == "stopping"
    assert env.maintenance.gate.sealed
    env.fake.stop_gate.set()
    await step
    await wait_until(lambda: not mode.runs(agent) and not env.machine._moves)
    await mode.step()
    assert await mode.state() == "maintenance"
    assert env.maintenance.gate.sealed
    after = (await mode.call("GET"))["current"]
    assert after["reached_at"] == before["reached_at"]
    assert not (await mode.row(agent))["starts_again"]


async def test_the_loop_finds_a_machine_in_the_mode(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event of the start is lost, and the machine does not stop."""
    agent = await _idle(mode)
    await mode.on()
    _set(mode, agent, "Running")

    async def rest(_: str) -> None:
        return

    with monkeypatch.context() as patch:
        patch.setattr(mode.env.machine, "rest", rest)
        await mode.step()
        found = await mode.call("GET")
        fault = FAULT_RUNS.format(names=_name(mode, agent))
        assert (found["state"], found["current"]["fault"]) == ("stopping", fault)
        assert mode.env.maintenance.gate.sealed
    await mode.step()
    assert await mode.state() == "maintenance"
    assert not mode.runs(agent)


async def test_the_host_gets_a_fresh_answer(
    mode: Mode,
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No event and no step of the loop: ``status`` and ``wait`` ask Incus."""
    maintenance = mode.env.maintenance
    agent = await _idle(mode)
    await mode.on()
    backup = BackupComponent(host.socket)
    backup.handlers["maintenance"] = MaintenanceControl(maintenance)
    maintenance.active = True

    async def away(_: Any) -> Any:
        raise TimeoutError

    async def refused(fault: str) -> None:
        """Each command alone finds it, and the gate stays sealed."""
        code, status = await host.run("status")
        assert (code, status["state"]) == (0, "stopping")
        assert status["current"]["fault"] == fault
        maintenance._checked = True  # as before the status
        # The wait uses this small answer alone when the status is too large.
        small = await send(host.socket, 'maintenance {"do": "state"}')
        assert small == {"ok": True, "state": "stopping", "fault": fault}
        maintenance._checked = True
        code, error = await host.run("wait", "--timeout", "0.1")
        assert (code, fault in error) == (4, True)
        assert maintenance.gate.sealed

    await backup.start(None)  # type: ignore[arg-type]
    try:
        assert (await host.run("wait", "--timeout", "5"))[0] == 0
        _set(mode, agent, "Running")
        await refused(FAULT_RUNS.format(names=_name(mode, agent)))
        await mode.step()
        assert not mode.runs(agent)
        assert (await host.run("status"))[1]["state"] == "maintenance"
        with monkeypatch.context() as patch:
            patch.setattr(IncusClient, "instances", away)
            await refused(FAULT_LOOK)
        await mode.step()
        code, status = await host.run("wait", "--timeout", "5")
        assert (code, status["state"]) == (0, "maintenance")
    finally:
        maintenance.active = False
        await backup.stop()


# --------------------------------------- the time ends while the app is off


async def test_the_time_to_prepare_ends_while_the_app_is_off(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await mode.plan(60)
    starts = mode.starts

    def down() -> None:
        _set(mode, agent, "Stopped")
        env.clock.shift += timedelta(seconds=61)

    await _restart(mode, down)
    assert env.maintenance.gate.closed
    # The start of the app looks at each machine before the first step.
    await wait_until(env.machine._tasks[0].done)
    await _nothing_runs(mode, agent)
    assert mode.starts == starts
    assert [r["state"] for r in await mode.items(agent)] == ["expired"]
    await mode.step()
    assert await mode.state() == "maintenance"
    await mode.end()
    assert mode.runs(agent)
    assert [i["data"]["event"] for i in await mode.notices(agent)] == ["ended"]


# --------------------------------------------- an answer to an older plan


async def test_a_leased_notice_never_comes_back_after_a_cancel(mode: Mode) -> None:
    env = mode.env
    agent = await env.machine_agent()
    await mode.plan(600)
    (seen,) = await env.read(agent.id, lease=30)
    await mode.call("POST", "/cancel")
    assert [i["data"]["event"] for i in await mode.notices(agent)] == ["cancelled"]
    env.clock.shift += timedelta(seconds=31)
    assert await env.read(agent.id) == []
    # The late ack of the agent is no fault, also a second one.
    for _ in range(2):
        found = await env.ack(agent.id, seen["id"])
        assert (found["acked"], found["refused"]) == ([seen["id"]], [])


async def test_a_late_ready_does_not_stop_the_next_round(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    first = (await mode.plan(600))["current"]["id"]
    await mode.call("POST", "/cancel")
    second = (await mode.plan(600))["current"]["id"]
    found = await mode.ready(agent, "Safe", shutdown=first, status=409)
    assert found["error"]["code"] == "conflict"
    status, _ = await mode.env.call(agent.id, "POST", "/shutdown/ready", {})
    assert status == 400
    await mode.step()
    assert await mode.state() == "planned"
    assert (await mode.row(agent))["status"] == "preparing"
    await mode.ready(agent, shutdown=second)
    await mode.step()
    assert await mode.state() == "maintenance"


# ------------------------------------------ a machine that the app did not see


async def test_a_machine_that_the_last_check_finds_prepares_too(mode: Mode) -> None:
    agent = await _idle(mode)
    await mode.plan(600)
    mode.env.fake.started(machine_name(mode.env.machine._machines().config, agent.id))
    await mode.step()
    assert await mode.state() == "planned"
    await _look(mode)
    await mode.step()
    assert [i["data"]["event"] for i in await mode.notices(agent)] == ["planned"]
    await mode.ready(agent)
    await mode.step()
    assert await mode.state() == "maintenance"
    assert (await mode.row(agent))["starts_again"]


async def test_a_machine_between_two_states_holds_the_early_stop(mode: Mode) -> None:
    agent = await _idle(mode)
    await mode.plan(600)
    _set(mode, agent, "Starting")
    await mode.step()
    assert await mode.state() == "planned"
    _set(mode, agent, "Stopped")
    await mode.step()
    assert await mode.state() == "maintenance"


async def test_a_start_in_the_last_check_holds_the_early_stop(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start comes after the look, and after the question who is ready."""
    env = mode.env
    agent = await _idle(mode)
    await mode.plan(600)
    all_ready = env.maintenance._all_ready
    answers = []

    async def then_start(*args: Any) -> bool:
        answers.append(await all_ready(*args))
        if len(answers) == 2:
            await env.machine.ensure(agent.id)
        return answers[-1]

    with monkeypatch.context() as patch:
        patch.setattr(env.maintenance, "_all_ready", then_start)
        await mode.step()
    assert answers == [True, True]
    assert await mode.state() == "planned"
    assert mode.runs(agent)


# ---------------------------------------------------- a start is never lost


async def test_a_request_at_the_end_starts_the_machine(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mode ends between the request and its note."""
    env = mode.env
    agent = await _idle(mode)
    await mode.on()
    asked, go = asyncio.Event(), asyncio.Event()
    wanted = env.machine.wanted
    assert wanted is not None

    async def slow(agent_id: str) -> bool:
        asked.set()
        await go.wait()
        return await wanted(agent_id)

    monkeypatch.setattr(env.machine, "wanted", slow)
    task = asyncio.create_task(env.machine.ensure(agent.id))
    await asked.wait()
    await mode.end()
    assert not mode.runs(agent)
    go.set()
    await task
    assert mode.runs(agent)


async def test_a_crash_after_a_change_loses_no_start(mode: Mode) -> None:
    """The app stops before it handles the change. Its next start knows no wish."""
    env = mode.env
    idle, asleep, busy = [await _idle(mode, n) for n in ("Idle", "Asleep", "Busy")]
    await env.h.agents.set_enabled(asleep.id, False)
    await _nothing_runs(mode, asleep)
    await mode.on()
    await env.machine.stop()
    new = await env.h.agent(kind="machine", name="New")
    await env.h.agents.set_enabled(asleep.id, True)

    def work(conn: Any) -> None:
        with transaction(conn):
            insert_item(
                conn, busy.id, "message", "operator", "A message", {}, now=env.clock()
            )

    await env.h.db.run(work)
    await _restart(mode)
    await wait_until(env.machine._tasks[0].done)
    assert await env.db("SELECT 1 FROM shutdown_agents WHERE wants = 1") == []
    agents = (await mode.call("GET"))["current"]["agents"]
    assert {a["name"]: a["starts_again"] for a in agents} == {
        "Idle": False,
        "Asleep": True,
        "Busy": True,
        "New": True,
    }
    await mode.end()
    assert [mode.runs(a) for a in (idle, asleep, busy, new)] == [
        False,
        True,
        True,
        True,
    ]


# ---------------------------------------------------------------- the calls


async def test_the_mode_waits_for_an_open_call_and_then_cancels_it(mode: Mode) -> None:
    maintenance = mode.env.maintenance
    inside, stuck = asyncio.Event(), asyncio.Event()

    async def call(ends: asyncio.Event) -> None:
        with maintenance.gate.enter("model"):
            inside.set()
            await ends.wait()

    ends = asyncio.Event()
    task = asyncio.create_task(call(ends))
    await inside.wait()
    await mode.plan(0)
    step = asyncio.create_task(mode.step())
    await wait_until(lambda: maintenance.gate.sealed)
    await _nothing_runs(mode)
    assert await mode.state() == "stopping"
    ends.set()
    await step
    assert await mode.state() == "maintenance"
    await task
    await mode.end()
    # A call with no end.
    inside.clear()
    task = asyncio.create_task(call(stuck))
    await inside.wait()
    maintenance.drain_seconds = 0.05
    await mode.on()
    assert task.cancelled()


# --------------------------------------------------------------- the events


async def test_an_open_page_hears_that_another_agent_starts(mode: Mode) -> None:
    env = mode.env
    await mode.on()
    heard: list[Any] = []

    def listen(event: Any) -> None:
        if event.topic == TOPIC:
            heard.append(event)

    stop = env.maintenance._events.subscribe(listen)
    try:
        agent = await env.h.agent(kind="machine", name="New")

        async def told() -> bool:
            return bool(heard) and (await mode.row(agent))["starts_again"]

        await eventually(told)
        await mode.step()
        heard.clear()
        # Nothing changed.
        await mode.step()
        assert heard == []
        await env.h.agents.set_enabled(agent.id, False)
        await mode.step()
        assert len(heard) == 1
        assert not (await mode.row(agent))["starts_again"]
    finally:
        stop()
