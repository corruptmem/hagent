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
from hagent_app.agents.retention import prune_machine_ended_batch
from hagent_app.http.errors import ApiError
from hagent_app.machine import component as component_module
from hagent_app.machine import states
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.ports import Port, save
from hagent_app.machine.states import (
    Mark,
    Record,
    StateRecords,
    Watch,
    caused,
    oom_counts,
    records,
    start_time,
    status_of,
)
from hagent_app.storage.database import transaction
from helpers.other_kind import other_kind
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
    between: bool = False
    # The limits of the instance, and the watch of the use (TASK-301).
    config: dict[str, str] = field(default_factory=dict)
    watch: Watch | None = None
    changed: list[list[Record]] = field(default_factory=list)

    async def listing(self) -> Mapping[str, Mapping[str, Any]]:
        if self.fault is not None:
            raise self.fault
        return {
            self.agent_id: {
                "name": "box",
                "config": self.config,
                "status": "Error"
                if self.between
                else ("Running" if self.running else "Stopped"),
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
            watch=self.watch,
            pause=self.pause,
        )

    async def pause(self, seconds: float) -> None:
        self.later(seconds=seconds)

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


@pytest.mark.parametrize("asked", [True, False])
async def test_a_stop_keeps_its_cause_after_a_start_that_nobody_saw(
    host: Host, asked: bool
) -> None:
    """Review I1: one look finds a start that it cannot explain and the stop of
    the operator. It waits, and the stop keeps its cause."""
    app = host.app(events=True)
    await app.look()
    host.later(seconds=5)
    host.start()
    host.later(seconds=1)
    with (
        caused("operator", "The operator stopped it"),
        app.step(host.agent_id, "stop"),
    ):
        host.running = False
        await app.done(host.agent_id, "stop")
    assert await host.found() == []
    if asked:
        app.note(host.event("instance-stopped", asked=True))
    await app.look()
    assert await host.found() == [("start", "unknown"), ("stop", "operator")]


async def test_a_start_keeps_its_cause_after_a_stop_that_nobody_saw(
    host: Host,
) -> None:
    await _running(host)
    app = host.app(events=True)
    await app.look()
    host.later(seconds=5)
    host.running = False
    host.later(seconds=1)
    with caused("app", "The agent has work"), app.step(host.agent_id, "start"):
        host.start()
        await app.done(host.agent_id, "start")
    app.note(host.event("instance-started", asked=True))
    await app.look()
    assert (await host.found())[1:] == [("stop", "unknown"), ("start", "app")]


async def test_the_range_of_a_record_starts_at_the_last_look_before_the_change(
    host: Host,
) -> None:
    """Review minor 1: a look that waits for an event is no look at the old
    state, and a look at a machine between two states is none."""
    await _running(host)
    app = host.app(events=True)
    await app.look()
    last = host.now
    host.later(seconds=10)
    host.running = False
    host.between = True
    await app.look()
    host.between = False
    host.later(seconds=10)
    await app.look()
    host.later(seconds=1)
    await app.look()
    record = await host.newest()
    assert (record.kind, record.cause) == ("stop", "unknown")
    assert (record.after, record.at) == (states.iso(last), states.iso(host.now))


async def test_a_machine_from_before_the_records_gets_a_mark_and_no_record(
    host: Host,
) -> None:
    """Review minor 7: the first look after the migration."""
    host.start()
    host.later(days=20)
    host.metrics = _oom(4)
    app = host.app(events=True)
    await app.look()
    await app.look(metrics=True)
    assert await host.found() == []
    mark = await host.h.db.run(lambda c: states.read_mark(c, host.agent_id))
    assert mark is not None
    assert (mark.running, mark.oom_kills) == (True, 4)
    # From then on, each change has its record.
    host.metrics = _oom(5)
    await app.look(metrics=True)
    assert (await host.newest()).count == 1
    host.running = False
    app.note(host.event("instance-shutdown"))
    await app.look()
    assert await host.found() == [("oom", "machine"), ("crash", "machine")]


async def test_a_stop_of_the_app_in_a_step_keeps_the_cause(host: Host) -> None:
    """Review minor 11: the next run of the app knows the step from the
    database."""
    app = await _running(host)
    await host.h.db.run(
        lambda c: states.begin_step(c, host.agent_id, "restart", host.now)
    )
    with (
        pytest.raises(asyncio.CancelledError),
        caused("operator", "The operator restarted it"),
        app.step(host.agent_id, "stop"),
    ):
        raise asyncio.CancelledError
    host.running = False
    host.later(hours=3)
    app = host.app()
    await app.look()
    assert (await host.found())[1:] == [("stop", "operator")]
    # The step is used up: it explains no change of a later run.
    host.start()
    await host.app().look()
    assert (await host.found())[2:] == [("start", "unknown")]


def test_the_status_comes_from_the_real_state() -> None:
    """Review I2: the hold and a failure never hide that the machine runs."""
    on = Mark(True, "x", 0, "x")
    off, crashed = Mark(False, "x", 0, "x"), Mark(False, "x", 0, "x", crashed=True)
    cases: list[tuple[Any, Any, bool, str, Any]] = [
        (on, None, False, "up", None),
        (on, None, True, "up", None),
        (on, "stop", True, "up", "stop"),
        (on, "start", False, "up", None),
        (off, None, False, "stopped", None),
        (off, "stop", True, "stopped", None),
        (off, "start", False, "error", "start"),
        (off, "restart", False, "error", "restart"),
        (crashed, None, False, "error", None),
        (crashed, None, True, "stopped", None),
        (None, None, False, "up", None),
        (None, "start", False, "error", "start"),
    ]
    for mark, failed, held, value, left in cases:
        found = status_of(mark, failed, held=held)
        assert (found.value, found.held, found.failed) == (value, held, left)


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
    await host.h.agents.delete(host.agent_id)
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


async def test_a_failed_start_shows_and_gives_the_status_error(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    assert env.fake is not None
    agent = await _agent(env)
    await _step(env, agent, "stop")
    env.fake.blocked_devices = {"root"}
    await _step(env, agent, "start")
    assert (await env.machine.status(agent.id)).failed == "start"
    assert await env.machine.sensor_status(agent) == "error"
    env.fake.blocked_devices = set()
    await _step(env, agent, "start")
    assert (await env.machine.status(agent.id)).failed is None
    assert await env.machine.sensor_status(agent) == "idle"


async def _outside(env: Env, agent: Agent, *, start: bool) -> None:
    """A program on the host starts or stops the machine, and the app looks."""
    assert env.fake is not None and env.machine.records is not None
    name = _name(env, agent)
    if start:
        env.fake.started(name)
    else:
        env.fake.instances[name]["status"] = "Stopped"
    await env.fake.lifecycle(
        name, "instance-started" if start else "instance-stopped", asked=True
    )
    for _ in range(2):
        assert await env.machine.records.look()


async def test_a_failed_stop_says_that_the_machine_runs(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review I2 and minor 4: the sensor and the panel have one source. The hold
    stays, and the failure ends when the machine is off."""
    agent = await _agent(env)
    incus = env.machine._machines()._incus
    real = incus.set_state

    async def refuse(name: str, action: str, paths: Any, **rest: Any) -> None:
        if action == "stop":
            raise IncusError(500, "Failed shutting down instance")
        await real(name, action, paths, **rest)

    with monkeypatch.context() as patch:
        patch.setattr(incus, "set_state", refuse)
        await _step(env, agent, "stop")
    status = await env.machine.status(agent.id)
    assert (status.value, status.held, status.failed) == ("up", True, "stop")
    assert await env.machine.sensor_status(agent) == "idle"
    await _outside(env, agent, start=False)
    status = await env.machine.status(agent.id)
    assert (status.value, status.held, status.failed) == ("stopped", True, None)
    assert await env.machine.sensor_status(agent) == "stopped"
    # The failure does not come back with the next start.
    await _outside(env, agent, start=True)
    status = await env.machine.status(agent.id)
    assert (status.value, status.held, status.failed) == ("up", True, None)
    assert await env.machine.sensor_status(agent) == "idle"


async def test_a_failed_start_of_the_app_reaches_the_sensor(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start that fails gives no state record. The event must come after the
    failure, or the sensor keeps the old value."""
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    assert env.fake is not None
    agent = await _agent(env)
    await _outside(env, agent, start=False)
    env.fake.blocked_devices = {"root"}
    seen: list[Any] = []

    def publish(agent_id: str, action: str) -> None:
        failure = env.machine._failed.get(agent_id)
        seen.append((agent_id, action, failure and failure.step))

    env.machine._publish = publish  # type: ignore[method-assign]
    with pytest.raises(IncusError):
        await env.machine.ensure(agent.id)
    assert (agent.id, "state", "start") in seen
    assert await env.machine.sensor_status(agent) == "error"


@pytest.mark.parametrize("action", ["start", "restart"])
async def test_a_failed_start_ends_when_another_program_starts_the_machine(
    env: Env, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review minor 3."""
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    assert env.fake is not None
    agent = await _agent(env)
    if action == "start":
        await _step(env, agent, "stop")
    env.fake.blocked_devices = {"root"}
    await _step(env, agent, action)
    assert await env.machine.sensor_status(agent) == "error"
    env.fake.blocked_devices = set()
    await _outside(env, agent, start=True)
    status = await env.machine.status(agent.id)
    assert (status.value, status.failed) == ("up", None)
    assert await env.machine.sensor_status(agent) == "idle"


async def test_the_status_needs_no_record(env: Env) -> None:
    """Review minor 2: the retention deletes the record of an old crash."""
    assert env.fake is not None and env.machine.records is not None
    agent = await _agent(env)
    name = _name(env, agent)
    env.fake.instances[name]["status"] = "Stopped"
    await env.fake.lifecycle(name, "instance-shutdown")
    for _ in range(2):
        assert await env.machine.records.look()
    assert (await _records(env, agent))[-1] == ("crash", "machine")
    after = states.iso(datetime.now(UTC) + timedelta(days=31))
    await env.h.db.run(
        lambda c: prune_machine_ended_batch(
            c, before=after, drops_before=after, limit=100
        )
    )
    assert await _records(env, agent) == []
    assert await env.machine.sensor_status(agent) == "error"


async def test_two_restart_requests_give_one_restart(env: Env) -> None:
    """Review minor 5: both requests wait for the lock of another step."""
    agent = await _agent(env)
    async with env.machine._agent_lock(agent.id):
        asks = [
            asyncio.create_task(env.machine.step(agent.id, "restart")) for _ in range(2)
        ]
        await wait_until(lambda: any(a.done() for a in asks))
    found = await asyncio.gather(*asks, return_exceptions=True)
    await _settled(env, agent)
    (refused,) = [f for f in found if f is not None]
    assert isinstance(refused, ApiError)
    assert refused.code == "busy"
    assert await _records(env, agent) == [
        ("start", "app"),
        ("stop", "operator"),
        ("start", "operator"),
    ]


async def test_a_stop_of_the_app_ends_the_steps(env: Env) -> None:
    """Review minors 11 and 12 (3): no step goes on after the app stopped, and
    the next run of the app knows its cause."""
    assert env.fake is not None
    agent = await _agent(env)
    fake = env.fake
    fake.stop_gate = asyncio.Event()
    await env.machine.step(agent.id, "restart")
    task = env.machine._steps[agent.id]
    name = _name(env, agent)
    await wait_until(
        lambda: any(
            r[0] == "PUT" and name in r[1] and (r[2] or {}).get("action") == "stop"
            for r in fake.requests
        )
    )
    old = env.machine
    await old.stop()
    assert task.cancelled()
    # Incus ends the stop while the app is off.
    fake.stop_gate.set()
    await wait_until(lambda: fake.instances[name]["status"] == "Stopped")
    await env.restart_machine()
    await env.machine.converge(agent.id)
    assert env.fake.instances[name]["status"] == "Running"
    assert await _records(env, agent) == [
        ("start", "app"),
        ("stop", "operator"),
        ("start", "app"),
    ]


# ------------------------------------------- a revert of a machine that is off


async def _declare_port(env: Env, agent: Agent) -> None:
    def run(conn: Any) -> None:
        with transaction(conn):
            save(conn, agent.id, Port("views", "mcp", 8811, None, "/"))

    await env.h.db.run(run)


def _forwarded(env: Env, agent: Agent) -> str | None:
    assert env.fake is not None
    device = env.fake.instances[_name(env, agent)]["devices"].get("hagent-port-mcp")
    return None if device is None else str(device["connect"])


async def _wakes(env: Env, agent: Agent) -> list[str]:
    assert env.machine.inbox is not None
    read = await env.machine.inbox.read(agent.id, wait=0, limit=10, lease=600)
    return [
        i.cause_text for i in read.items if i.kind == "wake" and i.cause == "revert"
    ]


async def _revert(env: Env, agent: Agent) -> str:
    """Revert to a version from before the port."""
    assert env.machine.versions is not None
    version = await env.machine.versions.save(agent.id, "agent", "ok")
    await _declare_port(env, agent)
    result = await env.machine.versions.revert(agent.id, version.id, mount_broken=False)
    assert not result.started
    return version.id


@pytest.mark.parametrize("who", ["operator", "host"])
async def test_a_revert_of_a_held_machine_wakes_the_agent_at_its_start(
    env: Env, who: str
) -> None:
    """Review I3 and minor 12 (1): the machine stays off, the inbox has the
    item, and the next start forwards the ports, whoever starts it."""
    assert env.fake is not None
    agent = await _agent(env)
    await _step(env, agent, "stop")
    version = await _revert(env, agent)
    assert env.fake.instances[_name(env, agent)]["status"] == "Stopped"
    assert await _wakes(env, agent) == [f"Reverted to version {version}"]
    assert _forwarded(env, agent) is None
    if who == "operator":
        await _step(env, agent, "start")
    else:
        await _outside(env, agent, start=True)
    await wait_until(lambda: _forwarded(env, agent) == "tcp:127.0.0.1:8811")


async def test_a_revert_of_an_agent_that_is_off_wakes_it_at_its_start(
    env: Env,
) -> None:
    assert env.fake is not None
    agent = await _agent(env)
    await env.h.agents.set_enabled(agent.id, False)
    await env.machine.converge(agent.id)
    version = await _revert(env, agent)
    assert env.fake.instances[_name(env, agent)]["status"] == "Stopped"
    assert await _wakes(env, agent) == [f"Reverted to version {version}"]
    await env.h.agents.set_enabled(agent.id, True)
    await env.machine.converge(agent.id)
    assert _forwarded(env, agent) == "tcp:127.0.0.1:8811"


async def test_a_start_keeps_a_port_that_is_there(env: Env) -> None:
    """A new device would cut the open connections of the port."""
    assert env.fake is not None
    agent = await _agent(env)
    await _declare_port(env, agent)
    await env.machine.ensure(agent.id)
    assert _forwarded(env, agent) == "tcp:127.0.0.1:8811"
    before = len(env.fake.writes())
    await env.machine.ensure(agent.id)
    assert not [w for w in env.fake.writes()[before:] if w[0] == "PATCH"]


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
        return (await env.machine.status(agent.id)).value == "error"

    async with asyncio.timeout(20):
        while not await crashed():  # noqa: ASYNC110 - polls the database
            await asyncio.sleep(0.02)
    assert await status(agent) == "error"
    # The next work starts it.
    await env.machine.ensure(agent.id)
    assert await status(agent) == "running"
    with other_kind() as kind:
        assert await status(await env.h.agent(kind=kind)) is None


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


async def test_an_operator_restart_ends_the_file_reads_first(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-239: the app wires the file browser to each stop of the machine."""
    agent = await _agent(env)
    events: list[str] = []

    class _Read:
        def abort(self) -> None:
            events.append("abort")

    files = env.machine.browse
    assert files is not None
    files._open[agent.id] = {_Read()}  # type: ignore[arg-type]
    machines = env.machine._machines()
    stop = machines._stop_locked

    async def stopped(paths: Any, *, force: bool) -> None:
        events.append("stop")
        await stop(paths, force=force)

    monkeypatch.setattr(machines, "_stop_locked", stopped)
    await _step(env, agent, "restart")
    assert events == ["abort", "stop"]
    assert not files._stopping
