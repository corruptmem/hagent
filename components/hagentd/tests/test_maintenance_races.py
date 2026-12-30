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
from hagent_app.machine.inbox import insert_item
from hagent_app.machine.lifecycle import machine_name
from hagent_app.maintenance.service import FAULT_HARNESS, FAULT_LOOK, TOPIC
from hagent_app.storage import transaction
from helpers.wait import wait_until
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_maintenance import Mode, _nothing_runs, _restart, eventually
from test_maintenance import mode as mode  # noqa: PLC0414 - the fixture


def _set(mode: Mode, agent: Agent, status: str) -> None:
    """Change the machine on the host. The app has no event and no look yet."""
    name = machine_name(mode.env.machine._machines().config, agent.id)
    mode.env.fake.instances[name]["status"] = status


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


async def test_no_all_clear_while_the_harness_does_not_run(mode: Mode) -> None:
    agent = await mode.env.machine_agent()
    await mode.plan(60)
    with _no_harness():
        await _restart(mode)
        # The agent can still prepare, so the stop does not come early.
        await mode.step()
        assert await mode.state() == "planned"
        await mode.step(61)
        found = await mode.call("GET")
        assert found["state"] == "stopping"
        assert found["current"]["fault"] == FAULT_HARNESS
        assert mode.env.maintenance.gate.closed
        assert (await mode.row(agent))["status"] == "stopping"
        assert await mode.env.maintenance.short() == {
            "state": "stopping",
            "fault": FAULT_HARNESS,
        }
    await _restart(mode)
    await wait_until(mode.env.machine._tasks[0].done)
    await mode.step()
    found = await mode.call("GET")
    assert (found["state"], found["current"]["fault"]) == ("maintenance", None)
    assert not mode.runs(agent)
    assert (await mode.row(agent))["starts_again"]


async def test_no_all_clear_while_incus_does_not_answer(
    mode: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    await mode.env.machine_agent()
    records = mode.env.machine.records
    assert records is not None

    async def away(**_: Any) -> bool:
        return False

    with monkeypatch.context() as patch:
        patch.setattr(records, "look", away)
        await mode.plan(0)
        await mode.step()
        found = await mode.call("GET")
        assert (found["state"], found["current"]["fault"]) == ("stopping", FAULT_LOOK)
    await mode.step()
    assert await mode.state() == "maintenance"


async def test_an_installation_with_no_machine_reaches_the_mode(mode: Mode) -> None:
    with _no_harness():
        await _restart(mode)
        await mode.plan()
        await mode.step()
        assert await mode.state() == "maintenance"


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
