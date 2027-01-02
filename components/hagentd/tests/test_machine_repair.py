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
from datetime import UTC, datetime, timedelta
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
from test_machine_harness import Env, _get, _self, _status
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


async def _repair(env: Env) -> None:
    """One repair with its work. The loop of the app does not wait for the work."""
    await env.machine.repair()
    await asyncio.gather(*env.machine._repairers)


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
    await _repair(env)
    assert _status(env, agent_id) == "Stopped"
    assert await _state(env, agent_id) == (None, None)


async def test_the_repair_stops_the_machine_of_an_agent_that_is_off(env: Env) -> None:
    """A program on the host started it, or the app lost the failed stop."""
    agent_id = await _agent(env)
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: _status(env, agent_id) == "Stopped")
    await _quiet(env)
    _fake(env).instances[f"hagent-{agent_id}"]["status"] = "Running"
    await _repair(env)
    assert _status(env, agent_id) == "Stopped"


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
    await _repair(env)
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
    await _repair(env)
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
        await _repair(env)
        assert _status(env, agent_id) == "Stopped"
        # It also does not plan a start for the end of the mode.
        assert wishes == []
    finally:
        env.machine.gate.open()


async def test_a_crashed_machine_stays_off(env: Env) -> None:
    """The repair repeats only a step of the app that failed."""
    agent_id = await _agent(env)
    _fake(env).instances[f"hagent-{agent_id}"]["status"] = "Stopped"
    await _repair(env)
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
        await _repair(env)
        if _fake(env).failing_stops != before:
            tried.append(second)
    gaps = [b - a for a, b in itertools.pairwise(tried)]
    assert tried[0] == 0
    assert gaps[:4] == [60, 120, 240, 480]
    assert max(gaps) == component_module.REPAIR_MAX_SECONDS


async def test_slow_repairs_do_not_hold_a_stop(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More slow starts than the app repairs at one time."""
    slow = [await _agent(env) for _ in range(component_module.REPAIR_MACHINES + 1)]
    other = await _agent(env)
    for agent_id in slow:
        await env.h.agents.set_enabled(agent_id, False)
        await _reaches(env, agent_id, "Stopped")
    await _quiet(env)
    _fake(env).failing_starts = 1000
    for agent_id in slow:
        await env.h.agents.set_enabled(agent_id, True)
    await _quiet(env)
    _fake(env).failing_starts = 0
    gate = asyncio.Event()
    _fake(env).slow_reads = {f"hagent-{a}": gate for a in slow}
    monkeypatch.setattr(component_module, "REPAIR_SECONDS", 0.05)
    watch = asyncio.create_task(env.machine._repair_watch())
    try:
        await wait_until(lambda: len(env.machine._repairing) > 0)
        _fake(env).failing_stops = 2
        await env.h.agents.set_enabled(other, False)
        await _reaches(env, other, "Stopped")
        assert len(env.machine._repairers) <= component_module.REPAIR_MACHINES
        gate.set()
        for agent_id in slow:
            await _reaches(env, agent_id, "Running")
    finally:
        gate.set()
        watch.cancel()


# ---------------------------------------------------------------- limits


async def _set_memory(env: Env, agent_id: str, mib: int) -> None:
    data = (await env.h.agents.get(agent_id)).definition.to_data()
    data["machine"]["limits"]["memory_mib"] = mib
    await env.h.agents.update(
        agent_id, AgentDefinition.from_json(json.dumps(data)), base_version=None
    )
    await _quiet(env)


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
    await _repair(env)
    assert _limits(env, agent_id)[0] == "512MiB"
    assert await _state(env, agent_id) == (None, None)
    assert (await _self(sock))["limits"]["memory_mib"] == 512


def _before_the_update(env: Env, agent_id: str) -> dict[str, Any]:
    """The machine as an app from before TASK-292 left it."""
    found: dict[str, Any] = _fake(env).instances[f"hagent-{agent_id}"]
    for key in ("user.hagent.limits", "user.hagent.installation_id"):
        found["config"].pop(key)
    return found


# The limits that a person set only in Incus: another value for each one.
_BY_HAND = {
    "limits.memory": "1228MiB",
    "limits.cpu.allowance": "150ms/100ms",
    "limits.processes": "3000",
}
_BY_HAND_DISK = f"{20 * 1024**3}B"


def _set_by_hand(data: dict[str, Any]) -> None:
    data["config"].update(_BY_HAND)
    data["devices"]["root"]["size"] = _BY_HAND_DISK


def _is_by_hand(data: dict[str, Any]) -> bool:
    return data["devices"]["root"]["size"] == _BY_HAND_DISK and all(
        data["config"][k] == v for k, v in _BY_HAND.items()
    )


@pytest.mark.parametrize("key", [False, True])
async def test_an_update_keeps_the_limits_that_a_person_set_in_incus(
    env: Env, key: bool
) -> None:
    """TASK-301: the machine of an older app has no key of the limits. The app
    takes over what Incus has, and later starts keep it too."""
    agent_id = await _agent(env)
    data = _fake(env).instances[f"hagent-{agent_id}"]
    if not key:
        data = _before_the_update(env, agent_id)
    _set_by_hand(data)
    for _ in range(2):
        await env.restart_machine()
        await _reconciled(env)
        assert data["config"]["user.hagent.limits"] == "1024MiB 100% 10GiB 2000"
        assert _is_by_hand(data)


async def test_a_new_value_changes_only_its_own_limit(env: Env) -> None:
    """A person set all limits in Incus. A new memory limit in the definition
    leaves the other ones. A person can also save the live value (TASK-327)."""
    agent_id = await _agent(env)
    data = _fake(env).instances[f"hagent-{agent_id}"]
    _set_by_hand(data)
    await _set_memory(env, agent_id, 512)
    assert data["config"]["limits.memory"] == "512MiB"
    assert data["config"]["limits.cpu.allowance"] == _BY_HAND["limits.cpu.allowance"]
    assert data["config"]["limits.processes"] == _BY_HAND["limits.processes"]
    assert data["devices"]["root"]["size"] == _BY_HAND_DISK
    data["config"]["limits.memory"] = "768MiB"
    async with _client(env) as client:
        response = await client.get(f"/api/agents/{agent_id}/machine/limits")
        rows = {r["field"]: r["limit"] for r in (await response.json())["limits"]}
    assert (rows["memory_mib"], rows["cpus"]) == (768, 1.5)
    _fake(env).requests.clear()
    await _set_memory(env, agent_id, 768)
    written = [
        body["config"]["limits.memory"]
        for _, _, body in _fake(env).writes()
        if "limits.memory" in (body or {}).get("config", {})
    ]
    assert written == ["768MiB"]
    assert data["config"]["limits.cpu.allowance"] == _BY_HAND["limits.cpu.allowance"]


# ------------------------------------------------- GET /self/limits (TASK-301)


async def _limit_facts(sock: Path) -> dict[str, Any]:
    status, found = await _get(sock, "/self/limits")
    assert status == 200
    return dict(found)


async def test_self_limits_shows_this_machine_and_not_the_host(env: Env) -> None:
    """The host has 32 GiB and 8 CPUs, and another machine runs too."""
    agent_id, other = await _agent(env), await _agent(env)
    sock = env.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
    fake = _fake(env)
    config = fake.instances[f"hagent-{agent_id}"]["config"]
    config["limits.memory"] = "768MiB"
    started = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    for name in (agent_id, other):
        fake.instances[f"hagent-{name}"]["last_used_at"] = started
    lines = []
    for name, size in ((agent_id, 300), (other, 900)):
        values = {
            "memory_MemTotal_bytes": 1024 * 2**20,
            "memory_MemFree_bytes": (1024 - size) * 2**20,
            "memory_OOM_kills_total": size // 100,
            "procs_total": size // 10,
        }
        labels = f'name="hagent-{name}",project="default"'
        lines += [f"incus_{k}{{{labels}}} {v}" for k, v in values.items()]
    fake.metrics = "\n".join(lines) + "\n"
    assert env.machine.records is not None
    assert await env.machine.records.look(metrics=True)
    found = await _limit_facts(sock)
    rows = {r["resource"]: r for r in found["limits"]}
    memory = rows["memory"]
    assert (memory["limit"], memory["used"], memory["peak"]) == (768, 300, 300)
    # The setting is 1024 MiB. The host has more.
    assert (memory["most"], memory["unit"], memory["field"]) == (
        1024,
        "MiB",
        "memory_mib",
    )
    assert (rows["processes"]["limit"], rows["processes"]["used"]) == (2000, 30)
    assert (rows["cpu"]["limit"], rows["cpu"]["most"]) == (1, 1)
    assert (rows["disk"]["limit"], rows["disk"]["unit"]) == (10, "GiB")
    assert str(32 * 1024) not in json.dumps(found)
    # Without Incus, nothing is known, and no old number stays as the limit.
    fake.instance_error = True
    rows = {r["resource"]: r for r in (await _limit_facts(sock))["limits"]}
    assert rows["memory"]["limit"] is None
