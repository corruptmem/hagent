"""TASK-210.9: the state records of a machine, and the steps of the operator
(TASK-210.25)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from hagent_app.http.errors import ApiError
from hagent_app.machine import component as component_module
from hagent_app.machine import states
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.states import (
    Record,
    StateRecords,
    caused,
    last_change,
    oom_counts,
    records,
    start_time,
)
from helpers.tools import Harness, harness
from helpers.wait import wait_until
from test_machine_harness import Env, _env

if TYPE_CHECKING:
    from hagent_app.agents import Agent

START = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        yield item


# ---------------------------------------------------- one machine, a fake clock


@dataclass
class Host:
    """Incus as the records see it, with a clock of the test."""

    h: Harness
    agent_id: str
    now: datetime = START
    running: bool = False
    started: datetime | None = None
    metrics: str = ""
    fault: Exception | None = None
    changed: list[list[Record]] = field(default_factory=list)

    async def listing(self) -> Mapping[str, Mapping[str, Any]]:
        if self.fault is not None:
            raise self.fault
        return {
            self.agent_id: {
                "name": "box",
                "status": "Running" if self.running else "Stopped",
                "last_used_at": "1970-01-01T00:00:00Z"
                if self.started is None
                else self.started.isoformat(),
            }
        }

    async def read_metrics(self) -> str:
        return self.metrics

    def app(self, *, events: bool = False) -> StateRecords:
        """The records of one run of the app."""
        return StateRecords(
            self.h.db,
            self.listing,
            metrics=self.read_metrics,
            events=(lambda: pytest.fail("no stream in this test")) if events else None,
            changed=lambda _agent, found: self.changed.append(found),
            clock=lambda: self.now,
        )

    def later(self, **delta: float) -> None:
        self.now += timedelta(**delta)

    def start(self) -> None:
        self.running, self.started = True, self.now

    def event(self, action: str, *, asked: bool = False) -> dict[str, Any]:
        meta: dict[str, Any] = {"action": action, "source": "/1.0/instances/box"}
        if asked:
            meta["requestor"] = {"username": "x"}
        return {
            "type": "lifecycle",
            "timestamp": self.now.isoformat(),
            "project": "default",
            "metadata": meta,
        }

    async def found(self) -> list[tuple[str, str]]:
        """Kind and cause of the records, oldest first."""
        rows = await self.h.db.run(lambda c: records(c, self.agent_id, 100))
        return [(r.kind, r.cause) for r in reversed(rows)]

    async def newest(self) -> Record:
        rows = await self.h.db.run(lambda c: records(c, self.agent_id, 1))
        return rows[0]


@pytest.fixture
async def host(tmp_path: Path) -> AsyncIterator[Host]:
    async with harness(tmp_path) as h:
        agent = await h.agent(kind="machine")
        yield Host(h, agent.id)


async def _running(host: Host) -> StateRecords:
    """A machine that the app started 1 hour ago."""
    app = host.app()
    with app.step(host.agent_id, "start"):
        host.start()
        await app.look()
    host.later(hours=1)
    await app.look()
    assert await host.found() == [("start", "app")]
    return app


async def test_a_step_of_the_app_names_its_cause(host: Host) -> None:
    app = host.app()
    with (
        caused("operator", "The operator started it"),
        app.step(host.agent_id, "start"),
    ):
        host.start()
        await app.look()
    record = await host.newest()
    assert (record.kind, record.cause, record.reason) == (
        "start",
        "operator",
        "The operator started it",
    )
    assert record.at == states.iso(START)
    assert host.changed == [[Record("start", "operator", record.reason, record.at)]]


async def test_the_same_event_two_times_gives_one_record(host: Host) -> None:
    app = await _running(host)
    host.running = False
    for _ in range(2):
        app.note(host.event("instance-shutdown"))
        await app.look()
    # Also when the second event comes after the record.
    host.later(seconds=1)
    await app.look()
    assert await host.found() == [("start", "app"), ("crash", "machine")]
    # The next start has its own cause, not the one of the old event.
    host.start()
    app.note(host.event("instance-started", asked=True))
    await app.look()
    assert (await host.found())[2:] == [("start", "host")]


@pytest.mark.parametrize(
    ("action", "asked", "kind", "cause"),
    [
        ("instance-shutdown", False, "crash", "machine"),
        ("instance-stopped", True, "stop", "host"),
        ("instance-shutdown", True, "stop", "host"),
    ],
)
async def test_the_event_tells_who_stopped_the_machine(
    host: Host, action: str, asked: bool, kind: str, cause: str
) -> None:
    app = await _running(host)
    host.running = False
    app.note(host.event(action, asked=asked))
    when = host.now
    host.later(seconds=2)
    await app.look()
    record = await host.newest()
    assert (record.kind, record.cause) == (kind, cause)
    # The event has the exact time, so the record has no range.
    assert (record.at, record.after) == (states.iso(when), None)


async def test_a_restart_inside_the_machine_gives_a_stop_and_a_start(
    host: Host,
) -> None:
    app = await _running(host)
    host.start()
    app.note(host.event("instance-restarted"))
    await app.look()
    assert (await host.found())[1:] == [("stop", "machine"), ("start", "machine")]


async def test_a_change_while_the_app_was_off_gives_one_record(host: Host) -> None:
    await _running(host)
    seen = host.now
    host.later(hours=2)
    host.running = False
    host.later(hours=3)
    app = host.app()
    await app.look()
    await app.look()
    record = await host.newest()
    assert (record.kind, record.cause) == ("stop", "unknown")
    assert "while the app was off" in record.reason
    # The app knows only the range.
    assert (record.after, record.at) == (states.iso(seen), states.iso(host.now))
    assert len(await host.found()) == 2


async def test_a_restart_while_the_app_was_off_gives_both_records(host: Host) -> None:
    await _running(host)
    host.later(hours=2)
    host.start()
    host.later(hours=1)
    app = host.app()
    await app.look()
    await app.look()
    assert (await host.found())[1:] == [("stop", "unknown"), ("start", "unknown")]


async def test_a_change_waits_one_look_for_its_event(host: Host) -> None:
    """The state changes a moment before the event comes. The look between
    them must not write an unknown cause."""
    await _running(host)
    app = host.app(events=True)
    await app.look()
    host.running = False
    await app.look()
    assert len(await host.found()) == 1
    app.note(host.event("instance-shutdown"))
    await app.look()
    assert (await host.found())[1:] == [("crash", "machine")]
    # With no event at all, the second look writes the record.
    host.start()
    host.later(seconds=1)
    await app.look()
    assert len(await host.found()) == 2
    await app.look()
    assert (await host.found())[2:] == [("start", "unknown")]


async def test_a_stop_after_the_time_limit_of_the_app_keeps_its_cause(
    host: Host,
) -> None:
    """The app gives up the wait, and Incus stops the machine later. Incus says
    only that a program of the host asked for it."""
    app = await _running(host)
    with (
        pytest.raises(TimeoutError),
        caused("operator", "The operator stopped it"),
        app.step(host.agent_id, "stop"),
    ):
        raise TimeoutError
    host.later(seconds=40)
    host.running = False
    app.note(host.event("instance-stopped", asked=True))
    await app.look()
    assert (await host.found())[1:] == [("stop", "operator")]


async def test_a_fault_of_incus_loses_no_record(host: Host) -> None:
    app = await _running(host)
    host.running = False
    app.note(host.event("instance-shutdown"))
    host.fault = IncusError(500, "Failed")
    assert not await app.look()
    assert len(await host.found()) == 1
    host.fault = None
    assert await app.look()
    assert (await host.found())[1:] == [("crash", "machine")]


async def test_a_restore_with_an_older_start_time_gives_no_record(host: Host) -> None:
    app = await _running(host)
    with app.step(host.agent_id, "stop"):
        host.running = False
        await app.look()
    assert host.started is not None
    host.started -= timedelta(days=2)
    await app.look()
    assert await host.found() == [("start", "app"), ("stop", "app")]


def _oom(count: float, name: str = "box") -> str:
    return (
        "# HELP incus_memory_OOM_kills_total The number of OOM kills.\n"
        f'incus_memory_OOM_kills_total{{name="{name}",project="default",'
        f'type="container"}} {count}\n'
    )


async def test_an_oom_kill_gives_one_record_for_each_new_count(host: Host) -> None:
    app = await _running(host)
    host.metrics = _oom(2)
    await app.look(metrics=True)
    await app.look(metrics=True)
    record = await host.newest()
    assert (record.kind, record.cause, record.count) == ("oom", "machine", 2)
    assert "2 processes" in record.reason
    host.metrics = _oom(3)
    await app.look(metrics=True)
    assert (await host.newest()).count == 1
    assert len(await host.found()) == 3
    # A restart of the app knows the count.
    await host.app().look(metrics=True)
    assert len(await host.found()) == 3


async def test_a_new_run_of_the_machine_counts_oom_kills_from_zero(host: Host) -> None:
    app = await _running(host)
    host.metrics = _oom(2)
    await app.look(metrics=True)
    with app.step(host.agent_id, "stop"), app.step(host.agent_id, "start"):
        host.start()
        # Incus still has the count of the last run for some seconds.
        host.later(seconds=1)
        await app.look(metrics=True)
    host.later(minutes=1)
    host.metrics = _oom(1)
    await app.look(metrics=True)
    assert [k for k, _ in await host.found()] == [
        "start",
        "oom",
        "stop",
        "start",
        "oom",
    ]
    assert (await host.newest()).count == 1


def test_the_metrics_of_another_project_do_not_count() -> None:
    other = _oom(9).replace('project="default"', 'project="x"')
    assert oom_counts(_oom(4) + other, "default") == {"box": 4}


def test_the_start_time_of_incus_has_nanoseconds_and_a_zero_time() -> None:
    assert start_time("2026-12-11T08:00:00.123456789Z") == (
        "2026-12-11T08:00:00.123456+00:00"
    )
    for text in ("0001-01-01T00:00:00Z", "1970-01-01T00:00:00Z", "x", None):
        assert start_time(text) is None


async def test_a_deleted_agent_gets_no_record(host: Host) -> None:
    app = await _running(host)
    await host.h.agents.delete(host.agent_id, "delete")
    host.running = False
    await app.look()
    assert len(await host.found()) == 1


# ------------------------------------------------------ the app on a fake Incus


def _name(env: Env, agent: Agent) -> str:
    return machine_name(env.machine._machines().config, agent.id)


async def _agent(env: Env) -> Agent:
    agent = await env.h.agent(kind="machine")
    assert env.fake is not None
    fake, name = env.fake, _name(env, agent)
    await wait_until(
        lambda: (
            fake.instances.get(name, {}).get("status") == "Running"
            and not env.machine._agent_lock(agent.id).locked()
        )
    )
    return agent


async def _records(env: Env, agent: Agent) -> list[tuple[str, str]]:
    rows = await env.machine.state_records(agent.id, 100, None)
    return [(r.kind, r.cause) for r in reversed(rows)]


async def _settled(env: Env, agent: Agent) -> None:
    await wait_until(lambda: agent.id not in env.machine._steps)


async def _step(env: Env, agent: Agent, action: Any) -> None:
    await env.machine.step(agent.id, action)
    await _settled(env, agent)


async def test_stop_start_and_restart_write_their_records(env: Env) -> None:
    assert env.fake is not None
    agent = await _agent(env)
    found = env.fake.instances[_name(env, agent)]
    await _step(env, agent, "stop")
    assert found["status"] == "Stopped"
    await _step(env, agent, "start")
    assert found["status"] == "Running"
    await _step(env, agent, "restart")
    assert found["status"] == "Running"
    assert await _records(env, agent) == [
        ("start", "app"),
        ("stop", "operator"),
        ("start", "operator"),
        ("stop", "operator"),
        ("start", "operator"),
    ]


async def test_a_stopped_machine_stays_off_after_a_restart_of_the_app(
    env: Env,
) -> None:
    assert env.fake is not None
    agent = await _agent(env)
    found = env.fake.instances[_name(env, agent)]
    await _step(env, agent, "stop")
    await env.restart_machine()
    await env.machine.converge(agent.id)
    # Not a message and not a new definition start it.
    await env.machine.ensure(agent.id)
    changed = agent.definition.model_copy(update={"operator_instructions": "New."})
    await env.h.agents.update(agent.id, changed)
    await env.machine.converge(agent.id, updated=True)
    assert found["status"] == "Stopped"
    assert await env.machine.held(agent.id)
    await _step(env, agent, "start")
    assert found["status"] == "Running"
    assert not await env.machine.held(agent.id)


async def test_a_turn_off_ends_the_stop_of_the_operator(env: Env) -> None:
    assert env.fake is not None
    agent = await _agent(env)
    await _step(env, agent, "stop")
    await env.h.agents.set_enabled(agent.id, False)
    await env.machine.converge(agent.id)
    assert not await env.machine.held(agent.id)
    with pytest.raises(ApiError) as err:
        await env.machine.step(agent.id, "start")
    assert (err.value.status, err.value.code) == (409, "agent_off")
    assert not env.machine._agent_lock(agent.id).locked()
    await env.h.agents.set_enabled(agent.id, True)
    await env.machine.converge(agent.id)
    assert env.fake.instances[_name(env, agent)]["status"] == "Running"


async def test_a_step_during_another_step_is_busy(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A version, a revert or a start holds the lock. The stop waits a short
    time, then the operator gets an error and nothing changes."""
    agent = await _agent(env)
    monkeypatch.setattr(component_module, "STEP_WAIT_SECONDS", 0)
    async with env.machine._agent_lock(agent.id):
        with pytest.raises(ApiError) as err:
            await env.machine.step(agent.id, "stop")
    assert (err.value.status, err.value.code) == (409, "busy")
    assert not await env.machine.held(agent.id)


async def test_a_machine_that_does_not_stop_does_not_block_the_app(env: Env) -> None:
    assert env.fake is not None
    agent, other = await _agent(env), await _agent(env)
    env.fake.stop_gate = asyncio.Event()
    # The call returns while the machine still stops.
    await env.machine.step(agent.id, "stop")
    assert env.machine._moves[agent.id] == "stopping"
    with pytest.raises(ApiError) as err:
        await env.machine.step(agent.id, "start")
    assert err.value.code == "busy"
    # Another machine goes on.
    await env.machine.ensure(other.id)
    env.fake.stop_gate.set()
    await _settled(env, agent)
    assert env.fake.instances[_name(env, agent)]["status"] == "Stopped"


async def test_a_failed_start_shows_and_gives_the_status_error(env: Env) -> None:
    assert env.fake is not None
    agent = await _agent(env)
    await _step(env, agent, "stop")
    env.fake.blocked_devices = {"root"}
    await _step(env, agent, "start")
    assert env.machine.failed_step(agent.id) == "start"
    assert await env.machine.sensor_status(agent) == "error"
    env.fake.blocked_devices = set()
    await _step(env, agent, "start")
    assert env.machine.failed_step(agent.id) is None
    assert await env.machine.sensor_status(agent) == "idle"


async def test_the_sensor_status_follows_the_machine(env: Env) -> None:
    assert env.fake is not None
    fake, agent = env.fake, await _agent(env)
    name = _name(env, agent)
    status = env.machine.sensor_status
    assert await status(agent) == "idle"
    assert env.machine.inbox is not None
    await env.machine.inbox.put(agent.id, "wake", "test", "Test", {})
    assert await status(agent) == "idle"
    await env.machine.inbox.read(agent.id, wait=0, limit=1, lease=600)
    assert await status(agent) == "running"
    await _step(env, agent, "stop")
    assert await status(agent) == "stopped"
    await _step(env, agent, "start")
    # The machine ends by itself. The event comes through the real stream.
    await wait_until(lambda: bool(fake.listeners))
    fake.instances[name]["status"] = "Stopped"
    await fake.lifecycle(name, "instance-shutdown")

    async def crashed() -> bool:
        last = await env.h.db.run(lambda c: last_change(c, agent.id))
        return last is not None and last.kind == "crash"

    async with asyncio.timeout(20):
        while not await crashed():  # noqa: ASYNC110 - polls the database
            await asyncio.sleep(0.02)
    assert await status(agent) == "error"
    # The next work starts it.
    await env.machine.ensure(agent.id)
    assert await status(agent) == "running"
    pipeline = await env.h.agent()
    assert await status(pipeline) is None


async def test_a_machine_agent_is_unavailable_without_the_harness(
    tmp_path: Path,
) -> None:
    async for env in _env(tmp_path, available=False):
        agent = await env.h.agent(kind="machine")
        assert await env.machine.sensor_status(agent) == "unavailable"


async def test_the_app_log_names_the_kind_and_the_cause(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    agent = await _agent(env)
    await _step(env, agent, "stop")
    lines = [r.getMessage() for r in caplog.records if "machine of agent" in r.message]
    assert f"machine of agent {agent.id}: stop (operator)" in lines
