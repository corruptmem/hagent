"""TASK-292.34: the start of the app finishes a revert that a stop of the app cut,
and one slow machine does not hold the channels of the other agents."""

from __future__ import annotations

import asyncio
import copy
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from hagent_app.machine.inbox import MAX_WAITING_ITEMS, insert_item
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import Machines, machine_name
from hagent_app.machine.versions import VersionError
from hagent_app.storage.database import transaction
from helpers.fake_incus import FakeIncus
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_harness import Env, _self, _status
from test_machine_harness import env as env  # noqa: PLC0414 - the fixture
from test_machine_repair import _repair

STEPS = [
    "stop",
    "restore",
    "reset_after_restore",
    "mount_broken",
    "wake",
    "woken",
    "start",
]


def _fake(env: Env) -> FakeIncus:
    assert env.fake is not None
    return env.fake


def _instance(env: Env, agent_id: str) -> dict[str, Any]:
    name = machine_name(env.machine._machines().config, agent_id)
    return _fake(env).instances[name]


async def _reaches(env: Env, agent_id: str, status: str) -> None:
    await wait_until(lambda: _status(env, agent_id) == status)


async def _agent(env: Env) -> str:
    agent = await env.h.agent(kind="machine")
    await _reaches(env, agent.id, "Running")
    await wait_until(lambda: not env.router._changes)
    return agent.id


async def _marks(env: Env) -> int:
    def run(conn: Any) -> int:
        return int(conn.execute("SELECT count(*) FROM machine_reverts").fetchone()[0])

    return await env.h.db.run(run)


async def _wakes(env: Env, agent_id: str) -> int:
    def run(conn: Any) -> int:
        query = (
            "SELECT count(*) FROM machine_inbox WHERE agent_id = ?"
            " AND data LIKE '%\"reverted\"%'"
        )
        return int(conn.execute(query, (agent_id,)).fetchone()[0])

    return await env.h.db.run(run)


async def _cut(
    env: Env, agent_id: str, step: str, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Start a revert that the stop of the app cuts just before ``step``. Return the
    version."""
    versions = env.machine.versions
    assert versions is not None
    target = await versions.save(agent_id, "agent", "good")

    async def end(*_args: Any, **_kwargs: Any) -> None:
        raise asyncio.CancelledError

    def ended(_agent_id: str) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        if step == "wake":
            patch.setattr(versions, "_end", end)
        elif step == "woken":
            # The wake and the end of the row are in the database.
            patch.setattr(versions, "_woken", ended)
        elif step == "start":
            patch.setattr(versions, "_start_machine", end)
        else:
            patch.setattr(env.machine._machines(), step, end)
        with pytest.raises(asyncio.CancelledError):
            await versions.revert(agent_id, target.id, mount_broken=True)
    return target.id


@pytest.mark.parametrize("step", STEPS)
async def test_the_next_start_finishes_the_revert(
    env: Env, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, step, monkeypatch)
    await env.restart_machine()
    await wait_until(env.machine._tasks[0].done)
    instance = _instance(env, agent_id)
    assert (instance.get("restored"), instance["status"]) == (version, "Running")
    # The values of the outer shell, not the ones of the version.
    assert "hagent-broken" in instance["devices"]
    assert await _wakes(env, agent_id) == 1
    assert await _marks(env) == 0
    # A finished revert does not come again.
    instance["restored"] = "nothing"
    await env.restart_machine()
    await wait_until(env.machine._tasks[0].done)
    assert _instance(env, agent_id)["restored"] == "nothing"


async def test_no_start_comes_before_the_end_of_the_revert(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start by a person can come before the converge."""
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, "restore", monkeypatch)
    states: list[Any] = []
    start = Machines.start

    async def seen(self: Machines, agent: str) -> Any:
        states.append(_instance(env, agent).get("restored"))
        return await start(self, agent)

    monkeypatch.setattr(Machines, "start", seen)
    await env.machine.step(agent_id, "start")
    await _reaches(env, agent_id, "Running")
    assert states == [version]
    assert await _marks(env) == 0


async def test_the_revert_of_an_agent_that_is_off_starts_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, "restore", monkeypatch)
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: not env.router._changes)
    instance = _instance(env, agent_id)
    assert (instance.get("restored"), instance["status"]) == (version, "Stopped")
    assert (await _marks(env), await _wakes(env, agent_id)) == (0, 1)


async def test_the_revert_in_the_maintenance_mode_starts_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, "reset_after_restore", monkeypatch)
    env.machine.gate.close()
    try:
        await env.machine.converge(agent_id, at_start=True, resting=True)
        instance = _instance(env, agent_id)
        assert (instance.get("restored"), instance["status"]) == (version, "Stopped")
        assert await _marks(env) == 0
    finally:
        env.machine.gate.open()


async def test_a_fault_of_incus_leaves_the_revert_to_the_repair(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, "restore", monkeypatch)
    with monkeypatch.context() as patch:

        async def refuse(*_args: Any) -> None:
            raise IncusError(500, "the fake refused")

        patch.setattr(env.machine._machines(), "restore", refuse)
        with pytest.raises(IncusError):
            await env.machine.converge(agent_id, at_start=True)
        assert (await _marks(env), _status(env, agent_id)) == (1, "Stopped")
    await _repair(env)
    await _reaches(env, agent_id, "Running")
    assert _instance(env, agent_id)["restored"] == version
    assert await _marks(env) == 0


async def test_a_repair_finds_a_revert_that_ended_early(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request of the operator ended, and the app goes on."""
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, "reset_after_restore", monkeypatch)
    await _repair(env)
    assert _instance(env, agent_id)["restored"] == version
    assert (await _marks(env), _status(env, agent_id)) == (0, "Running")


async def test_the_revert_ends_with_the_id_of_an_earlier_install(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The version is older than the adoption of the machine (TASK-292.8). So the
    restored machine has the ID of the install before."""
    agent_id = await _agent(env)
    version = await _cut(env, agent_id, "reset_after_restore", monkeypatch)
    key = "user.hagent.installation_id"
    config = _instance(env, agent_id)["config"]
    own = config[key]
    config[key] = "another"
    _snapshot(env, agent_id, version)["config"][key] = "another"
    await env.restart_machine()
    await _reaches(env, agent_id, "Running")
    instance = _instance(env, agent_id)
    assert (instance["restored"], instance["config"][key]) == (version, own)


def _snapshot(env: Env, agent_id: str, version: str) -> dict[str, Any]:
    name = machine_name(env.machine._machines().config, agent_id)
    return next(s for s in _fake(env).snaps[name] if s["name"] == version)


@pytest.mark.parametrize("case", ["new_identity", "no_id", "another_owner"])
async def test_the_revert_of_a_machine_of_another_install_does_not_go_on(
    env: Env, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database came back with a new installation ID, or another install has the
    machine now. The app changes nothing until a person adopts the machine."""
    agent_id = await _agent(env)
    await _cut(env, agent_id, "restore", monkeypatch)
    config = _instance(env, agent_id)["config"]
    key = "user.hagent.installation_id"
    if case == "another_owner":
        config[key] = "another"
    else:
        env.ctx = replace(env.ctx, installation_id="new")
        if case == "no_id":
            config.pop(key)
    before = copy.deepcopy(_fake(env).instances)
    _fake(env).requests.clear()
    await env.restart_machine()
    await wait_until(env.machine._tasks[0].done)
    await _repair(env)
    await env.machine.step(agent_id, "start")
    await wait_until(lambda: not env.machine._steps)
    assert _fake(env).writes() == []
    assert _fake(env).instances == before
    unknown = env.machine.unknown
    assert unknown is not None
    (found,) = await unknown.listing()
    assert (found.reason, found.adoptable) == ("other_installation", True)

    async def make(_agent_id: str) -> None:
        raise AssertionError

    await unknown.adopt(found.found.name, make)
    await env.machine.converge(agent_id)
    assert _status(env, agent_id) == "Running"
    assert await _marks(env) == 0
    if case != "another_owner":
        # The revert was the one of another install: the disk stays.
        assert "restored" not in _instance(env, agent_id)


async def _fill_inbox(env: Env, agent_id: str) -> None:
    def run(conn: Any) -> None:
        with transaction(conn):
            for _ in range(MAX_WAITING_ITEMS):
                insert_item(
                    conn, agent_id, "trigger", "x", "x", {}, now=datetime.now(UTC)
                )

    await env.h.db.run(run)


async def test_a_full_inbox_takes_the_wake_of_a_revert(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    await _cut(env, agent_id, "restore", monkeypatch)
    await _fill_inbox(env, agent_id)
    await env.restart_machine()
    await _reaches(env, agent_id, "Running")
    assert (await _marks(env), await _wakes(env, agent_id)) == (0, 1)


async def test_a_failed_wake_keeps_the_revert(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wake and the end of the revert are one transaction."""
    agent_id = await _agent(env)
    await _cut(env, agent_id, "restore", monkeypatch)
    versions = env.machine.versions
    assert versions is not None

    def refuse(*_args: Any) -> None:
        raise sqlite3.OperationalError

    with monkeypatch.context() as patch:
        patch.setattr(versions, "_wake", refuse)
        with pytest.raises(sqlite3.OperationalError):
            await env.machine.converge(agent_id, at_start=True)
    assert (await _marks(env), await _wakes(env, agent_id)) == (1, 0)
    assert _status(env, agent_id) == "Stopped"
    await _repair(env)
    assert (await _marks(env), await _wakes(env, agent_id)) == (0, 1)
    assert _status(env, agent_id) == "Running"


async def test_a_machine_that_started_since_then_keeps_its_disk(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restored database can hold the row of a revert that ended long ago. The
    work of the agent after it must stay."""
    agent_id = await _agent(env)
    await _cut(env, agent_id, "restore", monkeypatch)
    machines = env.machine._machines()
    await machines.start(agent_id)
    await env.restart_machine()
    await wait_until(env.machine._tasks[0].done)
    instance = _instance(env, agent_id)
    assert "restored" not in instance
    assert instance["status"] == "Running"
    assert (await _marks(env), await _wakes(env, agent_id)) == (0, 0)


async def test_a_version_that_is_gone_ends_the_revert(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    await _cut(env, agent_id, "restore", monkeypatch)
    name = machine_name(env.machine._machines().config, agent_id)
    _fake(env).snaps[name].clear()
    await env.restart_machine()
    await _reaches(env, agent_id, "Running")
    assert "restored" not in _instance(env, agent_id)
    assert (await _marks(env), await _wakes(env, agent_id)) == (0, 0)


async def test_the_delete_of_an_agent_forgets_its_revert(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    await _cut(env, agent_id, "restore", monkeypatch)
    await env.h.agents.delete(agent_id)
    assert await _marks(env) == 0
    await wait_until(lambda: _status(env, agent_id) is None)


async def test_a_delete_during_the_save_ends_the_revert(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No row comes back for an agent that a person deleted."""
    agent_id = await _agent(env)
    versions = env.machine.versions
    assert versions is not None
    target = await versions.save(agent_id, "agent", "good")
    save = versions.save_locked

    async def deleted(*args: Any, **kwargs: Any) -> Any:
        found = await save(*args, **kwargs)
        await env.h.agents.delete(agent_id)
        return found

    monkeypatch.setattr(versions, "save_locked", deleted)
    _fake(env).failing_deletes = 1
    with pytest.raises(VersionError, match="deleted the agent"):
        await versions.revert(agent_id, target.id, mount_broken=False)
    assert (await _marks(env), await _wakes(env, agent_id)) == (0, 0)


@pytest.mark.parametrize("step", ["restore", "reset_after_restore"])
async def test_a_revert_that_failed_leaves_nothing_to_finish(
    env: Env, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator got the error, and the machine is as before the revert."""
    agent_id = await _agent(env)
    versions = env.machine.versions
    assert versions is not None
    target = await versions.save(agent_id, "agent", "good")

    async def refuse(*_args: Any) -> None:
        raise IncusError(500, "the fake refused")

    with monkeypatch.context() as patch:
        patch.setattr(env.machine._machines(), step, refuse)
        with pytest.raises(IncusError):
            await versions.revert(agent_id, target.id, mount_broken=False)
    assert await _marks(env) == 0
    assert _status(env, agent_id) == "Running"


async def test_a_slow_machine_does_not_hold_the_other_channels(env: Env) -> None:
    agents = [await _agent(env) for _ in range(6)]
    # The app takes the agents in this order.
    slow = (await env.h.agents.list_agents())[0].id
    config = env.machine._machines().config
    gate = _fake(env).slow_reads[machine_name(config, slow)] = asyncio.Event()
    try:
        await asyncio.wait_for(env.restart_machine(), WAIT_SECONDS)
        async with asyncio.timeout(WAIT_SECONDS):
            for agent_id in agents:
                if agent_id != slow:
                    path = env.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
                    await _opens(env, agent_id)
                    assert (await _self(path))["agent_id"] == agent_id
        assert not _open(env, slow)
    finally:
        gate.set()
    await wait_until(lambda: _open(env, slow))


async def test_slow_starts_do_not_hold_the_channels_of_machines_that_run(
    env: Env,
) -> None:
    """More slow machines than the app starts at the same time."""
    agents = [await _agent(env) for _ in range(7)]
    config = env.machine._machines().config
    running = agents[-1]
    for agent_id in agents[:-1]:
        _instance(env, agent_id)["status"] = "Stopped"
    gate = asyncio.Event()
    _fake(env).slow_reads = {machine_name(config, a): gate for a in agents[:-1]}
    try:
        await asyncio.wait_for(env.restart_machine(), WAIT_SECONDS)
        async with asyncio.timeout(WAIT_SECONDS):
            await wait_until(lambda: _open(env, running))
    finally:
        gate.set()
    for agent_id in agents:
        await _reaches(env, agent_id, "Running")


def _open(env: Env, agent_id: str) -> bool:
    channel = env.machine.channel
    return channel is not None and channel.is_open(agent_id)


async def _opens(env: Env, agent_id: str) -> None:
    await wait_until(lambda: _open(env, agent_id))
