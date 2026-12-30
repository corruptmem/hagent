"""TASK-292.22: a step of a machine that failed runs again with no app restart,
and the status names it until then. The limits in Incus are the limits that the
app wants and that the agent sees."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.server import _error_middleware
from hagent_app.machine import component as component_module
from helpers.fake_incus import FakeIncus
from helpers.wait import wait_until
from test_machine_harness import Env, _self, _status
from test_machine_harness import env as env  # noqa: PLC0414 - the fixture


def _fake(env: Env) -> FakeIncus:
    assert env.fake is not None
    return env.fake


async def _reaches(env: Env, agent_id: str, status: str) -> None:
    await wait_until(lambda: _status(env, agent_id) == status)


async def _agent(env: Env, **changes: Any) -> str:
    agent = await env.h.agent(kind="machine", **changes)
    await wait_until(lambda: _status(env, agent.id) == "Running")
    await wait_until(lambda: not env.router._changes)
    return agent.id


async def _quiet(env: Env) -> None:
    await wait_until(lambda: not env.router._changes)


@asynccontextmanager
async def _client(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    app = web.Application(middlewares=[_error_middleware])
    app.add_routes(env.machine.routes())
    agents = SimpleNamespace(service=lambda: env.h.agents)
    app.add_routes(env.machine.unknown_api(cast("Any", agents)).routes())
    async with TestClient(TestServer(app)) as client:
        yield client


async def _state(env: Env, agent_id: str) -> tuple[Any, Any]:
    async with _client(env) as client:
        response = await client.get(f"/api/agents/{agent_id}/machine/state")
        assert response.status == 200, await response.text()
        data = await response.json()
    return data["failed"], data["failed_error"]


def test_a_repair_comes_within_two_minutes() -> None:
    assert component_module.REPAIR_SECONDS <= 60


async def test_the_app_runs_the_repair(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 1, with the loop of the app: nobody calls the repair."""
    agent_id = await _agent(env)
    monkeypatch.setattr(component_module, "REPAIR_SECONDS", 0.05)
    await env.restart_machine()
    await wait_until(
        lambda: (
            env.machine.channel is not None and env.machine.channel.is_open(agent_id)
        )
    )
    _fake(env).failing_stops = 2  # the clean stop and the kill
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: _status(env, agent_id) == "Stopped")
    assert _fake(env).failing_stops == 0


async def test_a_failed_stop_shows_and_runs_again(env: Env) -> None:
    agent_id = await _agent(env)
    _fake(env).failing_stops = 2
    await env.h.agents.set_enabled(agent_id, False)
    await _quiet(env)
    assert _status(env, agent_id) == "Running"
    failed, error = await _state(env, agent_id)
    assert failed == "stop"
    assert "the fake refused the stop" in error
    await env.machine.repair()
    assert _status(env, agent_id) == "Stopped"
    assert await _state(env, agent_id) == (None, None)


async def test_the_repair_stops_the_machine_of_an_agent_that_is_off(env: Env) -> None:
    """A program on the host started it, or the app lost the failed stop."""
    agent_id = await _agent(env)
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: _status(env, agent_id) == "Stopped")
    await _quiet(env)
    _fake(env).instances[f"hagent-{agent_id}"]["status"] = "Running"
    await env.machine.repair()
    assert _status(env, agent_id) == "Stopped"


async def test_a_failed_stop_of_the_operator_runs_again(env: Env) -> None:
    agent_id = await _agent(env)
    _fake(env).failing_stops = 2
    await env.machine.step(agent_id, "stop")
    await wait_until(lambda: agent_id not in env.machine._steps)
    assert (await _state(env, agent_id))[0] == "stop"
    await env.machine.repair()
    assert _status(env, agent_id) == "Stopped"
    assert await env.machine.held(agent_id)


async def test_a_failed_delete_shows_and_runs_again(env: Env) -> None:
    agent_id = await _agent(env)
    kept = await _agent(env)
    _fake(env).failing_deletes = 1
    await env.h.agents.delete(agent_id)
    await _quiet(env)
    assert _status(env, agent_id) is not None
    # The agent has no page any more: System health shows its machine.
    async with _client(env) as client:
        (found,) = (await (await client.get("/api/machine/unknown")).json())["machines"]
    assert (found["name"], found["reason"]) == (f"hagent-{agent_id}", "delete_failed")
    assert "the fake refused the delete" in found["error"]
    assert found["adoptable"] is False
    await env.machine.repair()
    assert _status(env, agent_id) is None
    assert _status(env, kept) == "Running"
    async with _client(env) as client:
        data = await (await client.get("/api/machine/unknown")).json()
    assert data["machines"] == []


async def test_a_failed_start_runs_again(env: Env) -> None:
    agent_id = await _agent(env)
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: _status(env, agent_id) == "Stopped")
    _fake(env).failing_starts = 10
    await env.h.agents.set_enabled(agent_id, True)
    await _quiet(env)
    failed, error = await _state(env, agent_id)
    assert failed == "start"
    assert error
    _fake(env).failing_starts = 0
    await env.machine.repair()
    assert _status(env, agent_id) == "Running"
    assert await _state(env, agent_id) == (None, None)


async def test_a_repair_starts_no_machine_in_the_maintenance_mode(env: Env) -> None:
    agent_id = await _agent(env)
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: _status(env, agent_id) == "Stopped")
    _fake(env).failing_starts = 10
    await env.h.agents.set_enabled(agent_id, True)
    await _quiet(env)
    _fake(env).failing_starts = 0
    wishes: list[str] = []

    async def wanted(asked: str) -> bool:
        wishes.append(asked)
        return True

    env.machine.wanted = wanted
    env.machine.gate.close()
    try:
        await env.machine.repair()
        assert _status(env, agent_id) == "Stopped"
        # It also does not plan a start for the end of the mode.
        assert wishes == []
    finally:
        env.machine.gate.open()


async def test_a_crashed_machine_stays_off(env: Env) -> None:
    """The repair repeats only a step of the app that failed."""
    agent_id = await _agent(env)
    _fake(env).instances[f"hagent-{agent_id}"]["status"] = "Stopped"
    await env.machine.repair()
    assert _status(env, agent_id) == "Stopped"


async def test_the_repair_waits_longer_after_each_failure(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await _agent(env)
    now = 1000.0
    monkeypatch.setattr(component_module, "_monotonic", lambda: now)
    _fake(env).failing_stops = 1000
    await env.h.agents.set_enabled(agent_id, False)
    await _quiet(env)
    tried = []
    for second in range(0, 7200, 60):
        now = 1000.0 + second
        before = _fake(env).failing_stops
        await env.machine.repair()
        if _fake(env).failing_stops != before:
            tried.append(second)
    gaps = [b - a for a, b in itertools.pairwise(tried)]
    assert tried[0] == 0
    assert gaps[:4] == [60, 120, 240, 480]
    assert max(gaps) == component_module.REPAIR_MAX_SECONDS


async def test_the_repair_does_not_wait_for_a_busy_machine(env: Env) -> None:
    busy, other = await _agent(env), await _agent(env)
    for agent_id in (busy, other):
        await env.h.agents.set_enabled(agent_id, False)
        await _reaches(env, agent_id, "Stopped")
        await _quiet(env)
        _fake(env).instances[f"hagent-{agent_id}"]["status"] = "Running"
    async with env.machine._agent_lock(busy):
        await asyncio.wait_for(env.machine.repair(), 5)
    assert (_status(env, busy), _status(env, other)) == ("Running", "Stopped")


# ---------------------------------------------------------------- limits


def _limits(env: Env, agent_id: str) -> tuple[str, str, str]:
    data = _fake(env).instances[f"hagent-{agent_id}"]
    return (
        data["config"]["limits.memory"],
        data["config"]["limits.cpu.allowance"],
        data["devices"]["root"]["size"],
    )


def _lower_setting(env: Env, **settings: Any) -> None:
    ctx = env.ctx
    options = dict(ctx.config.options)
    options["machine"] = {**options["machine"], **settings}
    env.ctx = replace(ctx, config=replace(ctx.config, options=options))


async def _reconciled(env: Env) -> None:
    task = next(t for t in env.machine._tasks if t.get_name() == "machine-reconcile")
    await wait_until(task.done)


async def test_a_lower_setting_applies_after_a_restart(env: Env) -> None:
    on, off = await _agent(env), await _agent(env)
    await env.h.agents.set_enabled(off, False)
    await wait_until(lambda: _status(env, off) == "Stopped")
    size = int(_limits(env, on)[2].removesuffix("B"))
    _lower_setting(env, memory_mib=512, cpu_percent=50, disk_gib=5)
    await env.restart_machine()
    await _reconciled(env)
    want = ("512MiB", "50ms/100ms", f"{size - 5 * 1024**3}B")
    assert (_limits(env, on), _limits(env, off)) == (want, want)


async def test_failed_limits_show_and_apply_again(env: Env) -> None:
    agent_id = await _agent(env)
    before = _limits(env, agent_id)
    _fake(env).refused_config = {"limits.memory"}
    agent = await env.h.agents.get(agent_id)
    data = agent.definition.to_data()
    data["machine"]["limits"]["memory_mib"] = 512
    await env.h.agents.update(
        agent_id, AgentDefinition.from_json(json.dumps(data)), base_version=None
    )
    await _quiet(env)
    assert _limits(env, agent_id) == before
    failed, error = await _state(env, agent_id)
    assert failed == "limits"
    assert error
    # The agent sees the limit that its machine has.
    sock = env.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
    assert (await _self(sock))["limits"]["memory_mib"] == 1024
    _fake(env).refused_config = set()
    await env.machine.repair()
    assert _limits(env, agent_id)[0] == "512MiB"
    assert await _state(env, agent_id) == (None, None)
    assert (await _self(sock))["limits"]["memory_mib"] == 512


async def test_the_next_converge_applies_failed_limits(env: Env) -> None:
    agent_id = await _agent(env)
    _fake(env).refused_config = {"limits.memory"}
    _lower_setting(env, memory_mib=512)
    await env.restart_machine()
    await _reconciled(env)
    assert _limits(env, agent_id)[0] == "1024MiB"
    _fake(env).refused_config = set()
    await env.machine.converge(agent_id)
    assert _limits(env, agent_id)[0] == "512MiB"


async def test_self_shows_the_limits_of_incus(env: Env) -> None:
    """A person changed the limits with Incus: the app keeps them, and the agent
    sees them."""
    agent_id = await _agent(env)
    sock: Path = env.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
    assert {
        k: v
        for k, v in (await _self(sock))["limits"].items()
        if k in {"memory_mib", "cpu_percent", "processes", "disk_gib"}
    } == {"memory_mib": 1024, "cpu_percent": 100, "processes": 2000, "disk_gib": 10}
    data = _fake(env).instances[f"hagent-{agent_id}"]
    data["config"].update(
        {"limits.memory": "2GiB", "limits.cpu.allowance": "25%", "limits.processes": ""}
    )
    data["devices"]["root"]["size"] = "6GiB"
    found = (await _self(sock))["limits"]
    assert (found["memory_mib"], found["cpu_percent"], found["processes"]) == (
        2048,
        25,
        None,
    )
    assert found["disk_gib"] == 5.5  # without the part of the image
    await env.machine.converge(agent_id)
    assert data["config"]["limits.memory"] == "2GiB"


async def test_self_answers_without_incus(env: Env) -> None:
    agent_id = await _agent(env)
    sock = env.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
    assert (await _self(sock))["limits"]["memory_mib"] == 1024
    _fake(env).instance_error = True
    # The last values that Incus gave.
    assert (await _self(sock))["limits"]["memory_mib"] == 1024
