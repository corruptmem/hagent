"""TASK-210.3: the machine harness through the surface, on a fake Incus API.

- With the prerequisites, the app binds the harness. A create provisions
  and starts the machine, a turn-off stops it, and a delete removes it.
- Without them, the app binds no machine runtime, and the router refuses
  each invocation with the reason of the check (AC #4).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.machine.allowlist import folder_devices
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.lifecycle import MachineError, machine_name
from hagent_app.machine.origins import SandboxOrigins
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.storage import migrate
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.no_machines import NO_MACHINES
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, wait_until

# The catalogue keys of the fake relay. The chat model of a new test agent
# (openai/gpt-5-mini) is not first, so the test sees the reorder.
RELAY_MODELS = ["anthropic/claude-sonnet-5-5", "openai/gpt-5-mini", "openai/gpt-5.2"]
PRICE = {"input": 1.75, "cache_read": 0.175, "cache_write": 1.75, "output": 14.0}


@dataclass
class Env:
    h: Harness
    router: RouterComponent
    machine: MachineComponent
    fake: FakeIncus | None
    root: Path
    ctx: AppContext
    # The standard list of developer hosts (TASK-321).
    standard: list[str] = field(default_factory=list)

    async def restart_machine(self) -> None:
        """Stop the outer shell and start a new one (an app restart)."""
        await self.machine.stop()
        self.machine = MachineComponent(self.router.harnesses)
        await self.machine.start(self.ctx)


class _Tools:
    """The tools component as the outer shell reads it (TASK-210.4)."""

    def __init__(self, h: Harness) -> None:
        self.registry = h.registry
        self.audit = h.audit
        self._executor = h.executor

    def executor(self) -> Any:
        return self._executor


@dataclass(frozen=True)
class _Budget:
    budget_usd: Decimal
    spent_usd: Decimal


class _Meter:
    async def budget_state(self, payer: str | None) -> _Budget:
        del payer
        return _Budget(Decimal("0.5"), Decimal("0.125"))

    def today(self) -> str:
        return "2026-12-09"

    def resets_at(self) -> datetime:
        return datetime(2026, 12, 10, tzinfo=UTC)

    async def spent_budgets(self, agent_id: str) -> list[Any]:
        del agent_id
        return []


class _Relay:
    """The model relay as ``GET /self`` reads it: the catalogue keys that
    the harness allows, in catalogue order."""

    def __init__(self, keys: list[str]) -> None:
        self.keys = keys

    def models(self, kind: str) -> list[str]:
        assert kind == "machine"
        return list(self.keys)

    def allowed_keys(self, kind: str, saved: str | None = None) -> list[str]:
        return list(dict.fromkeys([saved or "openai/gpt-5-mini", *self.models(kind)]))

    def call_problem(self, key: str, agent_id: str) -> str | None:
        return self.model_problem(key, agent_id)

    def listing(self, kind: str, key: str) -> dict[str, Any]:
        assert kind == "machine"
        assert key
        return {"named": False, "released": None, "retired": False}

    def price(self, key: str) -> dict[str, float] | None:
        return PRICE if key == "openai/gpt-5.2" else None

    def price_tiers(self, key: str) -> list[dict[str, float]] | None:
        price = self.price(key)
        return None if price is None else [{"min_input_tokens": 0, **price}]

    def context_window(self, key: str) -> int | None:
        return 400_000 if key == "openai/gpt-5.2" else None

    def model_problem(self, key: str, agent_id: str) -> str | None:
        assert agent_id
        if key in self.keys:
            return None
        provider = key.partition("/")[0]
        return f"the provider {provider} is not set up in this installation"


class _Providers:
    meter = _Meter()

    def __init__(self, models: list[str] | None = None) -> None:
        self._models = models

    def relay(self) -> Any:
        if self._models is None:
            msg = "no relay in this test"
            raise RuntimeError(msg)
        return _Relay(self._models)


async def _env(
    tmp_path: Path, *, available: bool, models: list[str] | None = None
) -> AsyncIterator[Env]:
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
        await asyncio.to_thread(DESCRIPTORS.check, config if available else NO_MACHINES)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = make_router()
        router.agent_events = h.agents._events
        standard: list[str] = []
        machine = MachineComponent(
            router.harnesses,
            providers=cast("Any", _Providers(models)),
            tools=cast("Any", _Tools(h)),
            standard_hosts=lambda: tuple(standard),
        )
        await machine.start(ctx)
        await router.start(ctx)
        try:
            env = Env(h, router, machine, fake, root, ctx, standard)
            yield env
        finally:
            await router.stop()
            await env.machine.stop()
            await asyncio.to_thread(DESCRIPTORS.check, NO_MACHINES)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        yield item


@pytest.fixture
async def relayed(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True, models=RELAY_MODELS):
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


@pytest.mark.parametrize("running", [True, False])
@pytest.mark.parametrize("legacy", ["hagent-opt", "hagent-meta", "raw.lxc"])
async def test_an_old_machine_fails_before_mounts_or_start(
    env: Env, legacy: str, running: bool
) -> None:
    assert env.fake is not None
    agent = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    machines = env.machine._machines()
    if not running:
        await machines.stop(agent.id)
    name = machines.paths(agent.id).machine
    instance = env.fake.instances[name]
    instance["devices"].pop("hagent-run")
    if legacy == "raw.lxc":
        instance["config"]["raw.lxc"] = (
            "lxc.mount.entry = /old run/hagent none bind,ro 0 0\n"
        )
    else:
        instance["devices"][legacy] = {"type": "disk", "path": "/hagent"}
    env.fake.requests.clear()
    # The first mount check of a new app run and a direct start both refuse.
    machines._meta_checked.discard(name)
    with pytest.raises(MachineError, match="machine layout"):
        await env.machine.ensure(agent.id)
    assert env.machine._failed[agent.id].step == "start"
    with pytest.raises(MachineError, match="machine layout"):
        await machines.start(agent.id)
    assert _status(env, agent.id) == ("Running" if running else "Stopped")
    assert env.fake.writes() == []


def _edit_instance(instance: dict[str, Any], edit: str) -> None:
    devices = instance["devices"]
    config = instance["config"]
    if edit == "size":
        devices["root"]["size"] = "20GiB"
    elif edit == "root_key":
        devices["root"]["limits.read"] = "1MiB"
    elif edit == "nic":
        devices["eth0"] = {"type": "nic", "nictype": "bridged"}
    elif edit == "limits":
        config["limits.memory"] = "512MiB"
    elif edit == "extra_config":
        config.update({"limits.cpu": "2", "boot.autostart": "true", "user.foo": "x"})
    elif edit == "missing":
        for key in ("hagent-ipc", "hagent-bin", "hagent-run", "hagent-egress"):
            devices.pop(key)
    elif edit == "raw.lxc":
        devices["eth0"] = {"type": "nic", "nictype": "bridged"}
        config["raw.lxc"] = (
            "lxc.uts.name = custom\n# lxc.mount.entry = /old run/hagent none bind 0 0\n"
        )
    elif edit == "former":
        # The mounts of an app before TASK-259.
        source = devices.pop("hagent-ipc")["source"]
        config["raw.lxc"] = (
            f"lxc.mount.entry = {source} hagent/ipc none "
            "bind,ro,optional,create=dir 0 0\n"
        )
        for key in ("hagent-bin", "hagent-run"):
            devices[key] = {**devices[key], "shift": "true"}
    else:
        devices[edit]["source" if edit == "hagent-run" else "connect"] = "other"


@pytest.mark.parametrize("running", [False])
@pytest.mark.parametrize(
    "edit",
    [
        "root_key",
        "nic",
        "limits",
        "extra_config",
        "hagent-run",
        "hagent-egress",
        "raw.lxc",
        "former",
    ],
)
async def test_manual_edits_keep_the_channel_and_the_usual_repairs(
    env: Env, edit: str, running: bool, caplog: pytest.LogCaptureFixture
) -> None:
    assert env.fake is not None
    agent = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    await wait_until(lambda: not env.router._changes)
    machines = env.machine._machines()
    paths = machines.paths(agent.id)
    if not running:
        await machines.stop(agent.id)
    instance = env.fake.instances[paths.machine]
    devices = instance["devices"]
    config = instance["config"]
    starts = env.fake.starts
    warning = f"machine {paths.machine} has a different configuration"
    assert warning not in caplog.text
    _edit_instance(instance, edit)
    raw = config.get("raw.lxc")
    # Reconnect as on an app start. A later invocation must not warn again.
    caplog.clear()
    await env.restart_machine()
    machines = env.machine._machines()
    await env.machine.ensure(agent.id)
    await env.machine.ensure(agent.id)
    assert _status(env, agent.id) == "Running"
    assert env.fake.starts == starts + (0 if running else 1)
    assert (await _self(Path(paths.channel_socket)))["agent_id"] == agent.id
    folders = folder_devices(paths)
    if running and raw is not None:
        # The next start replaces the bind. No second mount before that.
        assert ("hagent-ipc" in devices) == (edit == "raw.lxc")
        folders.pop("hagent-ipc")
    assert {k: devices[k] for k in folders} == folders
    assert devices["hagent-egress"]["connect"] == f"unix:{paths.egress_socket}"
    assert instance["config"].get("raw.lxc") == (raw if running else None)
    assert caplog.text.count(warning) == 1
    reset = f"machine {paths.machine} got the present /hagent mounts"
    assert caplog.text.count(reset) == int(not running and raw is not None)
    if edit == "limits":
        assert config["limits.memory"] == "512MiB"
    if edit == "root_key":
        assert devices["root"]["limits.read"] == "1MiB"
    if edit == "nic":
        assert devices["eth0"]["type"] == "nic"
    if edit == "size":
        assert devices["root"]["size"] == "20GiB"
        await machines.stop(agent.id)
        await env.machine.ensure(agent.id)
        assert caplog.text.count(warning) == 2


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
    # TASK-256: /hagent/bin holds one set; /opt/hagent is gone.
    assert sorted(
        p.name for p in (env.root / "tools").iterdir() if p.name[0] != "."
    ) == ["README.md"]
    assert not (env.root / "opt").exists()

    await env.h.agents.set_enabled(agent.id, False)
    await wait_until(lambda: _status(env, agent.id) == "Stopped")
    await env.h.agents.set_enabled(agent.id, True)
    await wait_until(lambda: _status(env, agent.id) == "Running")

    await env.h.agents.delete(agent.id)
    # The directory goes after the Incus delete operation ends, so wait for
    # it, not for the instance (review B2).
    await wait_until(lambda: not sock.parent.exists())
    assert _status(env, agent.id) is None
    assert not sock.exists()


async def test_self_keeps_the_old_image_contract_after_a_save(relayed: Env) -> None:
    """Start from the stored JSON of an operator choice before TASK-247."""
    agent = await relayed.h.agent(kind="machine")
    await wait_until(lambda: _status(relayed, agent.id) == "Running")
    sock = _channel_dir(relayed, agent.id) / "hagent.sock"
    before = await _self(sock)
    assert before["chat_model"]["key"] == "openai/gpt-5-mini"
    assert before["allowed_models"][0]["key"] == "openai/gpt-5-mini"
    old = agent.definition.to_data()
    old["models"] = {
        "chat": {
            "provider": "openai",
            "model": "gpt-5.2",
            "reasoning_effort": "low",
        }
    }

    def upgrade(conn: sqlite3.Connection) -> None:
        conn.execute("DROP TABLE machine_legacy_models")
        conn.execute("DELETE FROM schema_migrations WHERE version = 20261229173537")
        conn.execute(
            "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
            (json.dumps(old), agent.id),
        )
        assert migrate(conn) == [20261229173537]

    await relayed.h.db.run(upgrade)
    expected = b'{"key": "openai/gpt-5.2", "problem": null, "reasoning_effort": "low"}'
    for edit in (False, True):
        loaded = await relayed.h.agents.get(agent.id)
        assert "models" not in loaded.definition.to_data()
        if edit:
            changed = loaded.definition.model_copy(
                update={"operator_instructions": "Hello"}
            )
            await relayed.h.agents.update(agent.id, changed)
        async with (
            aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=str(sock))
            ) as client,
            client.get("http://127.0.0.1:3180/self") as reply,
        ):
            raw = await reply.read()
        assert b'"chat_model": ' + expected in raw
        facts = json.loads(raw)
        assert facts["models"][0] == "openai/gpt-5.2"
        assert sorted(facts["models"]) == sorted(RELAY_MODELS)
        assert facts["allowed_models"][0] == {
            "key": "openai/gpt-5.2",
            "problem": None,
            "problem_code": None,
            "callable": True,
            "effort_cap": None,
            "price": PRICE,
            "price_tiers": [{"min_input_tokens": 0, **PRICE}],
            "named": False,
            "released": None,
            "retired": False,
            "context_window": 400_000,
        }


def _channel_dir(env: Env, agent_id: str) -> Path:
    return env.root / "channels" / f"hagent-{agent_id}"


async def _get(sock: Path, path: str) -> tuple[int, Any]:
    connector = aiohttp.UnixConnector(path=str(sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.get(f"http://127.0.0.1:3180{path}") as response,
    ):
        return response.status, await response.json(content_type=None)


async def test_a_delete_during_a_slow_create_leaves_no_machine(env: Env) -> None:
    assert env.fake is not None
    fake = env.fake
    fake.create_gate = asyncio.Event()
    agent = await env.h.agent(kind="machine")
    # The delete lands while the image unpacks (review S3).
    await wait_until(lambda: fake.creating == 1)
    await env.h.agents.delete(agent.id)
    fake.create_gate.set()
    await wait_until(lambda: not env.router._changes)
    assert _status(env, agent.id) is None
    assert not _channel_dir(env, agent.id).exists()
    assert not env.machine.channel or not env.machine.channel.is_open(agent.id)


@pytest.mark.parametrize("phase", ["start", "stop"])
async def test_cancel_during_start_or_stop_closes_incus(
    env: Env, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    # The origin listeners start after the first Incus read and stop before
    # the client closes. The app does not retry an interrupted step.
    ready = asyncio.Event()

    async def pause(_origins: SandboxOrigins) -> None:
        ready.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(SandboxOrigins, phase, pause)
        step = env.restart_machine() if phase == "start" else env.machine.stop()
        task = asyncio.create_task(step)
        async with asyncio.timeout(WAIT_SECONDS):
            await ready.wait()
        incus = env.machine._incus
        assert incus is not None
        session = incus._session
        assert session is not None and not session.closed
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert session.closed


async def test_the_start_converges_each_machine(env: Env) -> None:
    fake = env.fake
    assert fake is not None
    kept = await env.h.agent(kind="machine")
    turned_off = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, kept.id) == "Running")
    await wait_until(lambda: _status(env, turned_off.id) == "Running")
    await wait_until(lambda: not env.router._changes)
    await env.machine.stop()
    assert "machine" not in env.router.harnesses.kinds()
    # While the app is down: the host restarts (each machine stops), an
    # agent is made, an agent is turned off, and an agent goes away.
    for name in list(fake.instances):
        fake.instances[name]["status"] = "Stopped"
    made = await env.h.agent(kind="machine")
    await env.h.agents.set_enabled(turned_off.id, False)
    gone = await env.h.agent(kind="machine")
    await env.h.agents.delete(gone.id)
    orphan = "0123456789abcdef0123456789abcdef"
    config = env.machine.machines.config if env.machine.machines else None
    assert config is not None
    fake.instances[machine_name(config, orphan)] = {
        "config": {
            "user.hagent.managed": "true",
            "user.hagent.agent_id": orphan,
            "security.idmap.isolated": "true",
            "security.idmap.base": str(config.idmap_base_first + 9 * 65536),
        },
        "devices": {},
        "profiles": [],
        "status": "Running",
    }
    _channel_dir(env, orphan).mkdir(parents=True)

    await env.restart_machine()
    await wait_until(lambda: _status(env, kept.id) == "Running")
    await wait_until(lambda: _status(env, made.id) == "Running")
    # No agent ever had this machine: it stops and stays (TASK-292.8).
    await wait_until(lambda: _status(env, orphan) == "Stopped")
    assert _status(env, turned_off.id) == "Stopped"
    assert _status(env, gone.id) is None
    # The channel of each machine is open again.
    assert env.machine.channel is not None
    for agent in (kept, made, turned_off):
        assert env.machine.channel.is_open(agent.id)


async def test_an_invocation_starts_the_machine(env: Env) -> None:
    agent = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    # A machine that stopped by itself starts again for an invocation.
    await env.machine.halt(agent.id)
    assert _status(env, agent.id) == "Stopped"
    handle = await env.router.submit(InvocationRequest(agent.id, "schedule"))
    await wait_until(lambda: _status(env, agent.id) == "Running")
    # The invocation is an inbox item (TASK-210.16): it ends when the agent
    # acks the item.
    inbox = env.machine.inbox
    assert inbox is not None
    read = await inbox.read(agent.id, wait=25, limit=10, lease=60)
    (item,) = read.items
    assert item.kind == "trigger"
    await inbox.ack(agent.id, [item.id])
    result = await asyncio.wait_for(handle.result(), WAIT_SECONDS)
    assert (result.status, result.path) == ("ok", "machine")


# ------------------------------------- the disk and the pool (TASK-210.38)
