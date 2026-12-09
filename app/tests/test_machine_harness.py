"""TASK-210.3: the machine harness through the surface, on a fake Incus API.

- With the prerequisites, the app binds the harness. A create provisions
  and starts the machine, a turn-off stops it, and a delete removes it.
- Without them, the app binds no machine runtime, and the router refuses
  each invocation with the reason of the check (AC #4).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.app import AppContext
from hagent_app.config import SUPERVISOR_WS_URL, Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.machine.component import MachineComponent, qgroup_problem
from hagent_app.machine.lifecycle import machine_name
from hagent_app.pipeline.turns import TurnInput, TurnResult
from hagent_app.pipeline.turns.models import TurnRecord
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router.models import HARNESS_UNAVAILABLE
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.tools import Harness, harness
from helpers.wait import wait_until

SUPERVISOR = Config(ha_url=SUPERVISOR_WS_URL, ha_token="x", data_dir=Path("/x"))  # noqa: S106


class NoTurns:
    """The turn component of the router: no machine agent may use it."""

    class _History:
        async def get(self, turn_id: str) -> TurnRecord | None:
            return None

    @property
    def history(self) -> NoTurns._History:
        return self._History()

    async def run_turn(self, agent: Agent, turn: TurnInput, **_: object) -> TurnResult:
        msg = "a machine agent never runs a pipeline turn"
        raise AssertionError(msg)


@dataclass
class Env:
    h: Harness
    router: RouterComponent
    machine: MachineComponent
    fake: FakeIncus | None
    root: Path


async def _env(tmp_path: Path, *, available: bool) -> AsyncIterator[Env]:
    async with (
        short_dir() as folder,
        fake_incus(folder) as fake,
        harness(tmp_path) as h,
    ):
        root = folder / "m"
        root.mkdir()
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={"machine": {"incus_socket": fake.socket, "root_dir": str(root)}},
        )
        await asyncio.to_thread(DESCRIPTORS.check, config if available else SUPERVISOR)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = RouterComponent(NoTurns())
        router.agent_events = h.agents._events
        machine = MachineComponent(router.harnesses)
        await machine.start(ctx)
        await router.start(ctx)
        try:
            yield Env(h, router, machine, fake, root)
        finally:
            await router.stop()
            await machine.stop()
            await asyncio.to_thread(DESCRIPTORS.check, SUPERVISOR)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        yield item


@pytest.fixture
async def unavailable(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=False):
        yield item


def _status(env: Env, agent_id: str) -> str | None:
    assert env.fake is not None
    name = machine_name(env.machine._machines().config, agent_id)
    found = env.fake.instances.get(name)
    return None if found is None else str(found["status"])


async def _self(sock: Path) -> dict[str, Any]:
    connector = aiohttp.UnixConnector(path=str(sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.get("http://127.0.0.1:3180/self") as response,
    ):
        assert response.status == 200
        data: dict[str, Any] = await response.json()
        return data


async def test_the_lifecycle_follows_the_agent(env: Env) -> None:
    assert "machine" in env.router.harnesses.kinds()
    agent = await env.h.agent(kind="machine", operator_instructions="Watch the heat.")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    sock = env.root / "channels" / f"hagent-{agent.id}" / "hagent.sock"
    assert sock.exists()
    facts = await _self(sock)
    assert facts["agent_id"] == agent.id
    assert facts["kind"] == "machine"
    assert facts["operator_instructions"] == "Watch the heat."
    assert facts["limits"]["memory_mib"] == 1024
    # The client files are in place.
    assert sorted(p.name for p in (env.root / "opt").iterdir()) == ["env", "hagent"]

    await env.h.agents.set_enabled(agent.id, False)
    await wait_until(lambda: _status(env, agent.id) == "Stopped")
    await env.h.agents.set_enabled(agent.id, True)
    await wait_until(lambda: _status(env, agent.id) == "Running")

    await env.h.agents.delete(agent.id, "delete")
    await wait_until(lambda: _status(env, agent.id) is None)
    assert not sock.exists()
    assert not sock.parent.exists()


async def test_an_agent_of_another_kind_gets_no_machine(env: Env) -> None:
    agent = await env.h.agent()
    await env.h.agents.set_enabled(agent.id, False)
    await env.h.agents.delete(agent.id, "delete")
    await asyncio.sleep(0.1)
    assert env.fake is not None
    assert env.fake.writes() == []


async def test_an_invocation_starts_the_machine(env: Env) -> None:
    agent = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    # A machine that stopped by itself starts again for an invocation.
    await env.machine.halt(agent.id)
    assert _status(env, agent.id) == "Stopped"
    result = await env.router.invoke(InvocationRequest(agent.id, "schedule"))
    # Delivery over AG-UI comes with TASK-210.5: the invocation ends with
    # the fallback result, and the reason names the missing endpoint.
    assert result.path == "fallback"
    assert result.fallback_reason == "runtime_unavailable"
    assert "machine_busy" in (result.error or "")
    assert _status(env, agent.id) == "Running"


async def test_without_prerequisites_nothing_binds(unavailable: Env) -> None:
    env = unavailable
    assert "machine" not in env.router.harnesses.kinds()
    reason = DESCRIPTORS.unavailable_reason("machine")
    assert reason is not None
    assert reason.startswith("app_install")
    agent = await env.h.agent(kind="machine")
    result = await env.router.invoke(InvocationRequest(agent.id, "schedule"))
    assert result.status == "error"
    assert result.error_code == HARNESS_UNAVAILABLE
    assert result.error == reason
    # No request reached Incus: the component never started the shell.
    assert env.fake is not None
    assert env.fake.requests == []
    assert not (env.root / "opt").exists()


def test_the_qgroup_status_file(tmp_path: Path) -> None:
    path = tmp_path / "qgroup-status.json"
    assert "install the host timer" in (qgroup_problem(path, 1000.0) or "")
    path.write_text('{"checked_at": 1000, "state": "consistent"}')
    assert qgroup_problem(path, 1100.0) is None
    assert "stale" in (qgroup_problem(path, 1000.0 + 4 * 3600) or "")
    path.write_text('{"checked_at": 1000, "state": "rescanned"}')
    assert "rescan" in (qgroup_problem(path, 1100.0) or "")
    path.write_text('{"checked_at": 1000, "state": "rescan_failed"}')
    assert "failed" in (qgroup_problem(path, 1100.0) or "")
    path.write_text("[]")
    assert qgroup_problem(path, 1100.0) is not None
