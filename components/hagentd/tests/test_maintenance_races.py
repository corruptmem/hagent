"""The planned shutdown when something happens at a bad moment (TASK-288): a restart,
a machine that the app cannot see, a late answer, and a request at the end."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.check import machine_config
from hagent_app.machine.inbox import insert_item
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.states import StateRecords
from hagent_app.maintenance.service import (
    FAULT_LOOK,
    FAULT_RUNS,
)
from hagent_app.storage import transaction
from helpers.wait import wait_until
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_maintenance import Mode, _nothing_runs, _restart
from test_maintenance import mode as mode  # noqa: PLC0414 - the fixture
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


# --------------------------------------- the time ends while the app is off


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


# ------------------------------------------ a machine that the app did not see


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
