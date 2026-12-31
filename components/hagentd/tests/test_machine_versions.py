"""TASK-210.7: the versions of a machine, the operator revert with the
broken version at ``/mnt/broken``, retention, the disk cap and the backup
exclusions of the export (design-machine sections 5.8 and 11).

The tests use the fake Incus. Its restore brings back the config and the
devices of the snapshot, as Incus does, so the tests show that the outer
shell sets its own values again after a restore.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import stat
import tarfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.server import HttpServer
from hagent_app.machine import version_api
from hagent_app.machine.allowlist import (
    BROKEN_DEVICE,
    RAW_SECCOMP,
    ForbiddenConfigError,
    broken_device,
    check_patch,
)
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.export import (
    write_export,
)
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import Machines, machine_name
from hagent_app.machine.pool import DiskUse
from hagent_app.machine.versions import (
    MachineVersions,
    Reason,
    VersionError,
    _Snap,
    reason_of,
    retention_victims,
    snapshot_name,
    time_of,
)
from hagent_app.storage import Database
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.no_machines import NO_MACHINES
from helpers.router import make_router
from helpers.tools import harness
from helpers.wait import polls, wait_until

AGENT = "v1"
START = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
GIB = 1024**3


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Box:
    fake: FakeIncus
    config: MachineConfig
    machines: Machines
    versions: MachineVersions
    db: Database
    clock: Clock
    on: dict[str, bool]
    wakes: list[tuple[str, dict[str, Any]]]
    locks: dict[str, asyncio.Lock]

    @property
    def name(self) -> str:
        return machine_name(self.config, AGENT)

    def snaps(self) -> list[str]:
        return [s["name"] for s in self.fake.snaps.get(self.name, [])]

    def add_snap(self, reason: Reason, when: datetime, size: int = 0) -> str:
        name = snapshot_name(reason, when)
        found = self.fake.instances[self.name]
        self.fake.snaps.setdefault(self.name, []).append(
            {
                "name": name,
                "size": size,
                "created_at": when.isoformat(),
                "config": dict(found["config"]),
                "devices": dict(found["devices"]),
            }
        )
        return name

    async def record(self) -> None:
        """Give each version a confirmed record, as a good save does."""

        def write(conn: Any) -> None:
            for name in sorted(filter(reason_of, self.snaps()), key=time_of):
                conn.execute(
                    "INSERT OR IGNORE INTO machine_versions (agent_id, snapshot,"
                    " reason, created_at) VALUES (?, ?, ?, ?)",
                    (AGENT, name, reason_of(name), START.isoformat()),
                )

        await self.db.run(write)


def _agent_row(conn: Any) -> None:
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at,"
            " updated_at, kind) VALUES (?, 'm', 1, 1, '2026-12-09', '2026-12-09',"
            " 'machine')",
            (AGENT,),
        )


async def _box(
    fake: FakeIncus,
    root: Path,
    db: Database,
    **settings: Any,
) -> Box:
    config = MachineConfig(
        incus_socket=fake.socket,
        root_dir=str(root),
        pool_dir="/srv/pool",
        **settings,
    )
    incus = IncusClient(config)
    machines = Machines(config, incus)
    clock = Clock()
    on = {AGENT: True}
    wakes: list[tuple[str, dict[str, Any]]] = []
    locks: dict[str, asyncio.Lock] = {}

    async def agent_on(agent_id: str) -> bool:
        return on.get(agent_id, False)

    def wake(_conn: Any, agent_id: str, event: dict[str, Any]) -> None:
        wakes.append((agent_id, event))

    versions = MachineVersions(
        db,
        config,
        machines,
        lambda a: locks.setdefault(a, asyncio.Lock()),
        agent_on=agent_on,
        wake=wake,
        clock=clock,
    )
    await machines.provision(AGENT)
    await machines.start(AGENT)
    return Box(fake, config, machines, versions, db, clock, on, wakes, locks)


@pytest.fixture
async def box(tmp_path: Path) -> AsyncIterator[Box]:
    db = await Database.open(tmp_path / "db.sqlite")
    await db.run(_agent_row)
    async with short_dir() as folder, fake_incus(folder) as fake:
        root = folder / "m"
        root.mkdir()
        found = await _box(fake, root, db)
        try:
            yield found
        finally:
            await found.machines._incus.close()
            await db.close()


# --------------------------------------------------------------- names


def test_a_version_name_holds_its_reason_and_passes_the_allowlist_rule() -> None:
    for reason in (
        "agent",
        "schedule",
        "definition_change",
        "before_revert",
        "operator",
    ):
        name = snapshot_name(reason, START)
        assert reason_of(name) == reason
    # A snapshot of another tool has no reason: retention leaves it.
    assert reason_of("snap0") is None
    assert reason_of("agent-20261209t120000z-ABCDEF") is None


# ------------------------------------------------------------ allowlist


def test_the_broken_device_takes_only_a_version_of_its_own_machine(
    box: Box,
) -> None:
    paths = box.machines.paths(AGENT)
    name = snapshot_name("before_revert", START)
    good = broken_device(paths, name)
    assert good["source"] == f"/srv/pool/containers-snapshots/{box.name}/{name}/rootfs"
    check_patch({"devices": {BROKEN_DEVICE: good}}, paths, box.config)
    other = box.machines.paths("other")
    bad = [
        broken_device(other, name),  # a version of another machine
        {**good, "readonly": "false"},
        {**good, "shift": "false"},
        {**good, "path": "/root"},
        {**good, "source": "/etc"},
        {**good, "source": f"{paths.snapshots_dir}/../x/{name}/rootfs"},
        {**good, "source": f"{paths.snapshots_dir}/snap0/rootfs"},
    ]
    for device in bad:
        with pytest.raises(ForbiddenConfigError):
            check_patch({"devices": {BROKEN_DEVICE: device}}, paths, box.config)


# --------------------------------------------------------------- saves


async def test_the_agent_saves_a_version_with_a_label(box: Box) -> None:
    version = await box.versions.save(AGENT, "agent", "before the new pipeline")
    assert version.reason == "agent"
    assert box.snaps() == [version.id]
    listing = await box.versions.listing(AGENT)
    assert [v.label for v in listing.versions] == ["before the new pipeline"]
    assert listing.disk_cap_bytes == 10 * GIB
    assert listing.disk_used_bytes == 16384


async def test_a_full_disk_gets_the_reserve_and_the_save_runs_again(
    box: Box,
) -> None:
    box.fake.full_disk_snapshots = 1
    version = await box.versions.save(AGENT, "agent")
    assert box.snaps() == [version.id]
    assert AGENT in box.machines.reserve_used


# ----------------------------------------------------- retention and cap


async def test_retention_keeps_the_newest_and_drops_old_versions(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "db.sqlite")
    await db.run(_agent_row)
    async with short_dir() as folder, fake_incus(folder) as fake:
        root = folder / "m"
        root.mkdir()
        b = await _box(fake, root, db, versions_scheduled=2, versions_agent=2)
        try:
            day = timedelta(days=1)
            sched = [b.add_snap("schedule", START - i * day) for i in range(4)]
            agent = [b.add_snap("agent", START - i * day) for i in range(3)]
            old_def = b.add_snap("definition_change", START - 31 * day)
            new_def = b.add_snap("definition_change", START - 29 * day)
            old_broken = b.add_snap("before_revert", START - 31 * day)
            new_broken = b.add_snap("before_revert", START - 2 * day)
            foreign = "snap0"
            fake.snaps[b.name].append(
                {
                    "name": foreign,
                    "size": 0,
                    "created_at": "",
                    "config": {},
                    "devices": {},
                }
            )
            # An old broken version at /mnt/broken stays: retention never
            # removes the source of /mnt/broken (review S2).
            mounted = b.add_snap("before_revert", START - 32 * day)
            await b.machines.mount_broken(AGENT, mounted)
            await b.record()
            await b.versions.tick([AGENT])
            left = set(b.snaps())
            assert left >= {
                *sched[:2],
                *agent[:2],
                new_def,
                new_broken,
                mounted,
                foreign,
            }
            assert left.isdisjoint({*sched[2:], agent[2], old_def, old_broken})
            assert b.fake.instances[b.name]["devices"][BROKEN_DEVICE] == (
                broken_device(b.machines.paths(AGENT), mounted)
            )
            # After the operator removes /mnt/broken, the next tick removes it.
            assert await b.versions.unmount(AGENT)
            await b.versions.tick([AGENT])
            assert mounted not in b.snaps()
            row = await db.run(
                lambda c: c.execute(
                    "SELECT deleted FROM retention_runs WHERE job='versions'"
                ).fetchone()
            )
            assert json.loads(row[0])["snapshots"] == 1
        finally:
            await b.machines._incus.close()
            await db.close()


async def test_the_cap_drops_scheduled_versions_then_agent_versions(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "db.sqlite")
    await db.run(_agent_row)
    async with short_dir() as folder, fake_incus(folder) as fake:
        root = folder / "m"
        root.mkdir()
        b = await _box(fake, root, db, version_cap_gib=4)
        try:
            hour = timedelta(hours=1)
            a_old = b.add_snap("agent", START - 9 * hour, GIB)
            s_old = b.add_snap("schedule", START - 8 * hour, GIB)
            a_new = b.add_snap("agent", START - 7 * hour, GIB)
            s_new = b.add_snap("schedule", START - 6 * hour, GIB)
            d = b.add_snap("definition_change", START - 5 * hour, GIB)
            # 5 GiB > 4 GiB: the oldest scheduled version goes (4 GiB, still
            # at the cap). The newest scheduled version stays, so the oldest
            # agent version goes next (3 GiB). Then the save fits.
            await b.versions.save(AGENT, "agent")
            left = set(b.snaps())
            assert {s_new, a_new, d} <= left
            assert left.isdisjoint({s_old, a_old})
            # The definition-change versions alone fill the cap: retention
            # cannot make room, so the save fails with too_large and removes
            # nothing (review B1).
            for i in range(4):
                b.add_snap("definition_change", START - i * hour, GIB)
            before = set(b.snaps())
            with pytest.raises(VersionError) as err:
                await b.versions.save(AGENT, "agent")
            assert err.value.code == "too_large"
            assert set(b.snaps()) == before
            # A broken version skips the cap: the revert must keep it.
            broken = await b.versions.save(AGENT, "before_revert")
            assert broken.id in b.snaps()
        finally:
            await b.machines._incus.close()
            await db.close()


# ---------------------------------------------------------------- revert


async def test_the_revert_restores_mounts_the_broken_version_and_wakes(
    box: Box,
) -> None:
    target = await box.versions.save(AGENT, "agent", "good")
    # A later version that came from an earlier revert: its snapshot holds
    # a /mnt/broken device that points at a version that is gone.
    stale = snapshot_name("before_revert", START - timedelta(days=1))
    box.fake.instances[box.name]["devices"][BROKEN_DEVICE] = broken_device(
        box.machines.paths(AGENT), stale
    )
    box.fake.instances[box.name]["config"]["limits.memory"] = "1MiB"
    box.clock.now += timedelta(minutes=5)
    await box.versions.save(AGENT, "agent", "later")
    box.fake.instances[box.name]["devices"].pop(BROKEN_DEVICE)

    result = await box.versions.revert(AGENT, target.id, mount_broken=True)

    instance = box.fake.instances[box.name]
    assert instance["restored"] == target.id
    assert instance["status"] == "Running"
    assert result.started and result.mounted
    # The broken version is a new version, the newer versions stay.
    assert reason_of(result.broken) == "before_revert"
    assert len(box.snaps()) == 3
    assert instance["devices"][BROKEN_DEVICE] == broken_device(
        box.machines.paths(AGENT), result.broken
    )
    # A person set this limit in Incus after the version: it stays.
    assert instance["config"]["limits.memory"] == "1MiB"
    listing = await box.versions.listing(AGENT)
    assert listing.mounted == result.broken
    assert [v.broken for v in listing.versions] == [True, False, False]
    await wait_until(lambda: len(box.wakes) == 1)
    assert box.wakes[0] == (
        AGENT,
        {
            "event": "reverted",
            "version": target.id,
            "broken_version": result.broken,
            "broken_mounted": True,
            "broken_path": "/mnt/broken",
        },
    )
    # The operator removes /mnt/broken; a second remove finds nothing.
    assert await box.versions.unmount(AGENT)
    assert BROKEN_DEVICE not in instance["devices"]
    assert not await box.versions.unmount(AGENT)


async def test_the_reset_after_a_restore_sets_the_filter_before_the_start(
    box: Box,
) -> None:
    """TASK-210.43 review N1: a version of an earlier app version has no
    seccomp filter. The reset after the restore sets it, before any start."""
    config = box.fake.instances[box.name]["config"]
    config.pop("raw.seccomp")
    old = await box.versions.save(AGENT, "agent", "old")
    config["raw.seccomp"] = RAW_SECCOMP
    await box.machines.stop(AGENT)
    await box.machines.restore(AGENT, old.id)
    assert "raw.seccomp" not in box.fake.instances[box.name]["config"]
    box.fake.requests.clear()
    await box.machines.reset_after_restore(AGENT)
    instance = box.fake.instances[box.name]
    assert instance["config"]["raw.seccomp"] == RAW_SECCOMP
    assert instance["status"] == "Stopped"
    assert not [w for w in box.fake.writes() if w[1].endswith("/state")]


async def test_a_restore_that_is_in_use_runs_again(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.lifecycle.RESTORE_WAIT_SECONDS", 0.0)
    target = await box.versions.save(AGENT, "agent")
    box.fake.restores_in_use = 2
    await box.versions.revert(AGENT, target.id, mount_broken=False)
    assert box.fake.instances[box.name]["restored"] == target.id
    # Past the tries, the error passes to the operator.
    box.fake.restores_in_use = 9
    with pytest.raises(IncusError, match="In use"):
        await box.versions.revert(AGENT, target.id, mount_broken=False)
    # The agent is on: its machine runs again after the failed revert.
    assert box.fake.instances[box.name]["status"] == "Running"


async def test_a_revert_to_an_unknown_version_changes_nothing(box: Box) -> None:
    before = len(box.fake.writes())
    with pytest.raises(VersionError) as err:
        await box.versions.revert(
            AGENT, snapshot_name("agent", START), mount_broken=True
        )
    assert err.value.code == "not_found"
    assert len(box.fake.writes()) == before


# ------------------------------------------------------------- schedule


# ------------------------------------------------------------- channel


# --------------------------------------------------------------- export


def test_the_export_applies_the_exclusions_and_never_follows_a_link(
    tmp_path: Path,
) -> None:
    secret = tmp_path / "app-secret"
    secret.write_text("app token")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "key").write_text("app key")
    root = tmp_path / "rootfs"
    for rel, text in {
        "etc/hostname": "m1",
        "var/cache/apt/big": "x" * 100,
        "home/agent/models/m.bin": "weights",
        "home/agent/notes.txt": "keep",
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    os.mkfifo(root / "etc/pipe")
    os.mknod(root / "etc/socket", stat.S_IFSOCK | 0o600)
    (root / "home/agent" / os.fsdecode(b"\xff.txt")).write_text("no UTF-8")
    # The agent made links to files of the host.
    (root / "home/agent/leak").symlink_to(secret)
    (root / "home/agent/leakdir").symlink_to(tmp_path / "secrets")
    out = io.BytesIO()
    count = write_export(root, ["/var/cache/**", "/home/agent/models/**"], out)
    out.seek(0)
    with tarfile.open(fileobj=out, mode="r:gz") as tar:
        members = {m.name: m for m in tar.getmembers()}
        assert count == len(members)
        assert tar.extractfile("etc/hostname").read() == b"m1"  # type: ignore[union-attr]
        names = set(members)
        data = b"".join(
            f.read()
            for m in tar.getmembers()
            if m.isfile() and (f := tar.extractfile(m)) is not None
        )
    assert "var/cache" in names
    assert "home/agent/models" in names
    assert not any(n.startswith("var/cache/") for n in names)
    assert not any(n.startswith("home/agent/models/") for n in names)
    assert "home/agent/notes.txt" in names
    # The export reads no pipe, and it keeps a name that is no UTF-8.
    assert members["etc/pipe"].isfifo()
    assert "etc/socket" not in names
    assert "home/agent/\udcff.txt" in names
    assert members["home/agent/leak"].issym()
    assert members["home/agent/leakdir"].issym()
    assert "home/agent/leakdir/key" not in names
    assert b"app token" not in data
    assert b"app key" not in data
    assert all(m.uname == "" for m in members.values())


# ---------------------------------------------- component and management


@dataclass
class Env:
    machine: MachineComponent
    fake: FakeIncus
    api: TestClient[Any, Any]
    h: Any

    async def channel(
        self, agent_id: str, method: str, path: str, body: Any = None
    ) -> tuple[int, Any]:
        root = Path(self.machine._machines().config.root_dir)
        sock = root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
        connector = aiohttp.UnixConnector(path=str(sock))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(method, f"http://127.0.0.1:3180{path}", json=body) as r,
        ):
            text = await r.text()
            return r.status, json.loads(text) if text else None

    async def machine_agent(self) -> Agent:
        agent = await self.h.agent(kind="machine")
        name = machine_name(self.machine._machines().config, agent.id)
        await wait_until(
            lambda: self.fake.instances.get(name, {}).get("status") == "Running"
        )
        return cast("Agent", agent)


class Server(TestServer):
    """The test server of aiohttp cancels a handler when its client goes away. The
    server of the app does not."""

    async def _make_runner(self, **more: Any) -> web.AppRunner:
        return web.AppRunner(self.app, **(more | {"handler_cancellation": False}))


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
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
            options={
                "machine": {
                    "incus_socket": fake.socket,
                    "root_dir": str(root),
                    "pool_dir": str(tmp_path / "pool"),
                    "origin_host": "127.0.0.1",
                }
            },
        )
        await asyncio.to_thread(DESCRIPTORS.check, config)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = make_router()
        router.agent_events = h.agents._events
        machine = MachineComponent(router.harnesses)
        http = HttpServer()
        http.add_routes(machine.routes())
        await machine.start(ctx)
        await router.start(ctx)
        api: TestClient[Any, Any] = TestClient(Server(http.make_app()))
        await api.start_server()
        try:
            yield Env(machine, fake, api, h)
        finally:
            await api.close()
            await router.stop()
            await machine.stop()
            await asyncio.to_thread(DESCRIPTORS.check, NO_MACHINES)


def _snaps(env: Env, agent_id: str) -> list[str]:
    name = machine_name(env.machine._machines().config, agent_id)
    return [s["name"] for s in env.fake.snaps.get(name, [])]


async def test_a_definition_change_saves_a_version_first(env: Env) -> None:
    agent = await env.machine_agent()
    assert _snaps(env, agent.id) == []
    data = json.loads(agent.definition.to_json())
    data["operator_instructions"] = "Keep the logs short."
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    await wait_until(lambda: len(_snaps(env, agent.id)) == 1)
    assert reason_of(_snaps(env, agent.id)[0]) == "definition_change"
    # A turn off and on keeps the definition version: no version.
    await env.h.agents.set_enabled(agent.id, False)
    await env.h.agents.set_enabled(agent.id, True)
    await asyncio.sleep(0.2)
    assert len(_snaps(env, agent.id)) == 1


@pytest.mark.parametrize("running", [True, False])
@pytest.mark.parametrize("legacy", ["hagent-opt", "hagent-meta", "raw.lxc"])
async def test_the_api_refuses_an_old_snapshot_before_any_change(
    env: Env, legacy: str, running: bool
) -> None:
    agent = await env.machine_agent()
    status, saved = await env.channel(agent.id, "POST", "/versions", {})
    assert status == 201
    paths = env.machine._machines().paths(agent.id)
    if not running:
        await env.machine._machines().stop(agent.id)
    snap = env.fake.snaps[paths.machine][0]
    if legacy == "raw.lxc":
        snap["config"]["raw.lxc"] = (
            f"lxc.mount.entry = {paths.channel_dir} run/hagent none "
            "bind,ro,create=dir 0 0\n"
        )
    else:
        snap["devices"][legacy] = {"type": "disk", "readonly": "true"}
    base = f"/api/agents/{agent.id}/machine/versions"
    listing = await (await env.api.get(base)).json()
    assert listing["versions"][0]["revert_error"] == "old_layout"

    env.fake.requests.clear()
    response = await env.api.post(
        f"{base}/{saved['id']}/revert", json={"mount_broken": True}
    )
    assert response.status == 409
    error = (await response.json())["error"]
    assert error["code"] == "old_layout"
    assert "before 2026-12-19" in error["message"]
    assert "cannot start" in error["message"]
    assert env.fake.writes() == []
    assert env.fake.instances[paths.machine]["status"] == (
        "Running" if running else "Stopped"
    )
    assert _snaps(env, agent.id) == [saved["id"]]
    assert (await env.api.delete(f"{base}/{saved['id']}")).status == 204


@pytest.mark.parametrize(
    ("running", "used_gib", "memory", "kept"),
    [(True, 5, "2GiB", "2048MiB"), (False, 15, "50%", "50%")],
)
async def test_a_revert_repairs_edited_mounts_and_keeps_the_limits(  # noqa: PLR0913, PLR0917
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    running: bool,
    used_gib: int,
    memory: str,
    kept: str,
) -> None:
    """The limits are those from before the revert, also one that a person set only in
    Incus. The disk does not go below the files of the version."""

    async def use(_agent: str) -> DiskUse:
        return DiskUse(used_gib * 2**30, 20 * 2**30)

    monkeypatch.setattr(box.machines, "disk_use", use)
    box.fake.instances[box.name]["config"]["limits.memory"] = memory
    saved = await box.versions.save(AGENT, "agent")
    if not running:
        box.on[AGENT] = False
        await box.machines.stop(AGENT)
    snap = box.fake.snaps[box.name][0]
    original = box.fake.instances[box.name]
    expected_devices = dict(original["devices"])
    expected_config = dict(original["config"])
    snap["config"].update({"raw.lxc": "other", "limits.memory": "512MiB"})
    devices = snap["devices"]
    devices["root"] = {**devices["root"], "size": "20GiB", "limits.read": "1MiB"}
    devices["eth0"] = {"type": "nic", "nictype": "bridged"}
    for name in ("hagent-ipc", "hagent-run", "hagent-bin", "hagent-egress"):
        devices[name] = {"type": "disk", "source": "other"}
    assert (await box.versions.listing(AGENT)).versions[0].revert_error is None
    result = await box.versions.revert(AGENT, saved.id, mount_broken=False)
    assert result.started == running
    restored = box.fake.instances[box.name]
    assert restored["status"] == ("Running" if running else "Stopped")
    assert restored["config"] == {**expected_config, "limits.memory": kept}
    if not running:
        expected_devices["root"] = {
            **expected_devices["root"],
            "size": f"{20 * 2**30}B",
        }
    assert restored["devices"] == {**expected_devices, "eth0": devices["eth0"]}


async def test_a_revert_checks_the_snapshot_again_under_the_lock(box: Box) -> None:
    # The test clock predates the change. A current layout still passes.
    saved = await box.versions.save(AGENT, "agent")
    assert (await box.versions.listing(AGENT)).versions[0].revert_error is None
    box.fake.snaps[box.name][0]["devices"]["hagent-opt"] = {"type": "disk"}
    box.fake.requests.clear()
    with pytest.raises(VersionError) as caught:
        await box.versions.revert(AGENT, saved.id, mount_broken=False)
    assert caught.value.code == "old_layout"
    assert box.fake.writes() == []
    assert box.wakes == []


async def test_the_operator_saves_a_version_with_a_label(env: Env) -> None:
    agent = await env.machine_agent()
    url = f"/api/agents/{agent.id}/machine/versions"
    # A save waits for the lock of the agent.
    async with env.machine._agent_lock(agent.id):
        waiting = asyncio.create_task(env.api.post(url, json={"label": "before X"}))
        done, _ = await asyncio.wait({waiting}, timeout=0.3)
        assert not done
        assert _snaps(env, agent.id) == []
    response = await waiting
    assert response.status == 201, await response.text()
    saved = await response.json()
    assert (saved["reason"], saved["label"]) == ("operator", "before X")
    assert reason_of(saved["id"]) == "operator"
    # Text that is no UTF-8 changes nothing.
    before = _snaps(env, agent.id)
    response = await env.api.post(url, json={"label": "\ud800"})
    assert response.status == 400
    assert _snaps(env, agent.id) == before
    # The label is an option, and so is the body.
    bodies: list[dict[str, Any]] = [{"json": {}}, {}]
    for more in bodies:
        response = await env.api.post(url, **more)
        assert response.status == 201, await response.text()
        assert (await response.json())["label"] == ""
    listing = await (await env.api.get(url)).json()
    assert [v["label"] for v in listing["versions"]].count("before X") == 1
    assert {v["reason"] for v in listing["versions"]} == {"operator"}
    # The agent sees the version too.
    status, body = await env.channel(agent.id, "GET", "/versions")
    assert status == 200
    assert {v["reason"] for v in body["versions"]} == {"operator"}


async def test_the_export_route_streams_the_version_without_exclusions(
    env: Env, tmp_path: Path
) -> None:
    agent = await env.machine_agent()
    status, saved = await env.channel(agent.id, "POST", "/versions", {})
    assert status == 201
    status, _ = await env.channel(
        agent.id, "PUT", "/backup", {"exclude": ["/var/cache/**"]}
    )
    assert status == 200
    name = machine_name(env.machine._machines().config, agent.id)
    rootfs = tmp_path / "pool" / "containers-snapshots" / name / saved["id"] / "rootfs"
    (rootfs / "var/cache").mkdir(parents=True)
    (rootfs / "var/cache/junk").write_text("junk")
    (rootfs / "etc").mkdir()
    (rootfs / "etc/hostname").write_text("m1")
    base = f"/api/agents/{agent.id}/machine"
    response = await env.api.get(f"{base}/versions/{saved['id']}/export")
    assert response.status == 200
    assert response.headers["Content-Type"] == "application/gzip"
    raw = await response.read()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        names = set(tar.getnames())
    assert {"etc/hostname", "var/cache"} <= names
    assert "var/cache/junk" not in names


@dataclass
class Exported:
    """A saved version whose root file system is a folder of the test."""

    url: str
    rootfs: Path
    agent_id: str


@pytest.fixture
async def exported(env: Env, tmp_path: Path) -> Exported:
    agent = await env.machine_agent()
    status, saved = await env.channel(agent.id, "POST", "/versions", {})
    assert status == 201
    name = machine_name(env.machine._machines().config, agent.id)
    rootfs = tmp_path / "pool" / "containers-snapshots" / name / saved["id"] / "rootfs"
    rootfs.mkdir(parents=True)
    base = f"/api/agents/{agent.id}/machine"
    return Exported(f"{base}/versions/{saved['id']}/export", rootfs, agent.id)


def _sparse(path: Path, size: int) -> None:
    with path.open("wb") as file:
        file.truncate(size)


def _export_processes(root: Path) -> list[int]:
    """The export processes of ``root`` that run now."""
    found: list[int] = []
    for folder in Path("/proc").iterdir():
        if folder.name.isdigit():
            with contextlib.suppress(OSError):
                line = (folder / "cmdline").read_bytes().split(b"\0")
                if os.fsencode(root) in line:
                    found.append(int(folder.name))
    return found


async def _no_export(root: Path, seconds: float) -> None:
    async with asyncio.timeout(seconds):
        await wait_until(lambda: not _export_processes(root))


async def test_the_export_ends_when_the_browser_leaves(
    env: Env, exported: Exported
) -> None:
    # Zeros compress well: the process works for minutes and sends little.
    _sparse(exported.rootfs / "big", 200 * GIB)
    response = await env.api.get(exported.url)
    assert response.status == 200
    await response.content.readany()
    assert _export_processes(exported.rootfs)
    response.close()
    await _no_export(exported.rootfs, 5)


async def test_an_export_above_the_byte_limit_is_refused(
    env: Env, exported: Exported
) -> None:
    (exported.rootfs / "small").write_text("x")
    _sparse(exported.rootfs / "huge", 1024 * GIB)
    response = await env.api.get(exported.url)
    assert response.status == 413
    error = (await response.json())["error"]
    assert error["code"] == "too_large"
    # The agent excludes the file: the export works.
    status, _ = await env.channel(
        exported.agent_id, "PUT", "/backup", {"exclude": ["/huge"]}
    )
    assert status == 200
    response = await env.api.get(exported.url)
    assert response.status == 200
    with tarfile.open(fileobj=io.BytesIO(await response.read()), mode="r:gz") as tar:
        assert tar.getnames() == ["small"]


# ------------------------------------------------------- review fixes


async def test_the_cap_keeps_the_newest_good_versions_beside_a_big_broken_version(
    box: Box,
) -> None:
    """Review B1: a broken version that fills the cap alone does not make
    the hourly task remove the good versions."""
    hour = timedelta(hours=1)
    s = box.add_snap("schedule", START - 3 * hour, GIB)
    a = box.add_snap("agent", START - 2 * hour, GIB)
    broken = box.add_snap("before_revert", START - hour, 11 * GIB)
    await box.versions.tick([AGENT])
    left = box.snaps()
    assert {s, a, broken} <= set(left)
    # The scheduled save does not fit: the tick removes nothing.
    assert len(left) == 3


async def test_a_save_that_does_not_fit_keeps_the_only_good_version(
    box: Box,
) -> None:
    """Review B1: a save that fails with too_large removes nothing."""
    hour = timedelta(hours=1)
    a = box.add_snap("agent", START - 2 * hour, GIB)
    d = box.add_snap("definition_change", START - hour, 10 * GIB)
    with pytest.raises(VersionError) as err:
        await box.versions.save(AGENT, "agent")
    assert err.value.code == "too_large"
    assert "definition-change" in err.value.message
    assert box.snaps() == [a, d]


async def test_the_cap_never_removes_the_newest_scheduled_or_agent_version(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "db.sqlite")
    await db.run(_agent_row)
    async with short_dir() as folder, fake_incus(folder) as fake:
        root = folder / "m"
        root.mkdir()
        b = await _box(fake, root, db, version_cap_gib=2)
        try:
            hour = timedelta(hours=1)
            s_old = b.add_snap("schedule", START - 5 * hour, GIB)
            s_new = b.add_snap("schedule", START - 4 * hour, GIB)
            a_old = b.add_snap("agent", START - 3 * hour, GIB)
            a_new = b.add_snap("agent", START - 2 * hour, GIB)
            # 4 GiB > 2 GiB: the old scheduled version goes, then the old
            # agent version. The newest of each reason stays.
            await b.versions.tick([AGENT])
            left = set(b.snaps())
            assert {s_new, a_new} <= left
            assert left.isdisjoint({s_old, a_old})
        finally:
            await b.machines._incus.close()
            await db.close()


@pytest.fixture
async def two(tmp_path: Path) -> AsyncIterator[Callable[[int], Awaitable[Box]]]:
    """Make a box that keeps the given number of versions of the operator."""
    db = await Database.open(tmp_path / "db.sqlite")
    await db.run(_agent_row)
    async with short_dir() as folder, fake_incus(folder) as fake:
        made: list[Box] = []
        (folder / "m").mkdir()

        async def make(keep: int) -> Box:
            made.append(await _box(fake, folder / "m", db, versions_operator=keep))
            return made[-1]

        yield make
        for box in made:
            await box.machines._incus.close()
        await db.close()


async def _cut_revert(box: Box, version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app stops just before Incus restores the version."""

    async def cut(*_: Any) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(box.machines, "restore", cut)
        with pytest.raises(asyncio.CancelledError):
            await box.versions.revert(AGENT, version, mount_broken=False)


async def test_nothing_removes_the_versions_of_a_revert_that_did_not_end(
    two: Callable[[int], Awaitable[Box]], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = await two(1)
    target = (await box.versions.save(AGENT, "operator", "A")).id
    box.clock.now = START + timedelta(seconds=5)
    box.fake.instances[box.name]["last_used_at"] = "2026-12-09T00:00:00Z"
    await _cut_revert(box, target, monkeypatch)
    (broken,) = [n for n in box.snaps() if n != target]
    box.clock.now = START + timedelta(days=60)
    later = (await box.versions.save(AGENT, "operator", "B")).id
    await box.versions.save(AGENT, "agent")
    await box.versions.tick([AGENT])
    for name in (target, broken):
        with pytest.raises(VersionError) as err:
            await box.versions.delete(AGENT, name)
        assert err.value.code == "in_use"
    assert {target, broken, later} <= set(box.snaps())
    restored = []
    restore = box.machines.restore

    async def note(agent_id: str, name: str) -> None:
        restored.append(name)
        await restore(agent_id, name)

    monkeypatch.setattr(box.machines, "restore", note)
    assert await box.versions.finish_revert(AGENT)
    assert restored == [target]
    # The rules apply again.
    await box.versions.tick([AGENT])
    assert [n for n in box.snaps() if reason_of(n) == "operator"] == [later]


async def test_nothing_removes_a_version_that_an_export_reads(
    env: Env, exported: Exported, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = env.machine.versions
    assert versions is not None
    monkeypatch.setattr(
        versions, "_config", replace(versions._config, versions_agent=1)
    )
    agent_id, version = exported.url.split("/")[3], exported.url.split("/")[-2]
    entered, go = asyncio.Event(), asyncio.Event()

    async def chunks(*_: Any) -> AsyncIterator[bytes]:
        entered.set()
        await go.wait()
        yield b"x"

    monkeypatch.setattr(version_api, "export_chunks", chunks)
    download = asyncio.create_task(env.api.get(exported.url))
    await entered.wait()
    await versions.save(agent_id, "agent")
    await versions.tick([agent_id])
    response = await env.api.delete(exported.url.removesuffix("/export"))
    assert response.status == 409
    assert (await response.json())["error"]["code"] == "in_use"
    assert version in _snaps(env, agent_id)
    go.set()
    assert await (await download).read() == b"x"
    await versions.tick([agent_id])
    assert version not in _snaps(env, agent_id)


def test_retention_never_removes_the_newest_operator_version() -> None:
    """Also when the cap is full. ``adding`` shows the result after a good save."""
    config = MachineConfig(versions_operator=1)
    old, new = (
        _Snap(
            snapshot_name("operator", START - timedelta(hours=h)),
            "operator",
            START - timedelta(hours=h),
            20 * GIB,
            seq=-h,
            confirmed=True,
        )
        for h in (2, 1)
    )
    agent = _Snap(
        snapshot_name("agent", START), "agent", START, 20 * GIB, seq=1, confirmed=True
    )
    for adding, kept in ((None, 40), ("agent", 40), ("operator", 20)):
        plan = retention_victims(
            [new, agent, old],
            now=START,
            config=config,
            adding=cast("Reason | None", adding),
        )
        assert set(plan.victims) == {old.name, new.name} - (
            set() if adding == "operator" else {new.name}
        )
        assert plan.kept == kept * GIB


async def test_the_cap_never_removes_an_operator_version(box: Box) -> None:
    """The saves of the agent cannot push out a version of the operator."""
    hour = timedelta(hours=1)
    own = [box.add_snap("operator", START - n * hour, 3 * GIB) for n in (9, 8)]
    agent = [box.add_snap("agent", START - n * hour, 3 * GIB) for n in (7, 6)]
    await box.versions.save(AGENT, "agent")
    left = box.snaps()
    assert set(own) <= set(left)
    assert agent[0] not in left


async def test_a_mount_failure_after_the_restore_finishes_the_revert(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S1: /mnt/broken is an option. When Incus refuses it, the
    revert still starts the machine, sends the wake run and says that
    /mnt/broken is not there."""
    target = await box.versions.save(AGENT, "agent", "good")
    box.clock.now += timedelta(minutes=5)

    async def refuse(*_: Any) -> None:
        raise IncusError(500, "mount failed")

    monkeypatch.setattr(box.machines, "mount_broken", refuse)
    result = await box.versions.revert(AGENT, target.id, mount_broken=True)
    instance = box.fake.instances[box.name]
    assert instance["restored"] == target.id
    assert instance["status"] == "Running"
    assert result.started
    assert not result.mounted
    assert BROKEN_DEVICE not in instance["devices"]
    await wait_until(lambda: len(box.wakes) == 1)
    assert box.wakes[0][1]["broken_mounted"] is False
    assert box.wakes[0][1]["broken_path"] is None


async def test_a_failure_after_the_restore_goes_back_to_the_broken_version(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S1: when the outer shell cannot set its values after the
    restore, it restores the broken version, starts the machine again and
    then gives the error to the operator."""
    target = await box.versions.save(AGENT, "agent", "good")
    box.clock.now += timedelta(minutes=5)
    incus = box.machines._incus
    real = incus.remove_device
    fail = {"on": True}

    async def remove_device(*args: Any) -> bool:
        if fail["on"]:
            fail["on"] = False
            raise IncusError(500, "the device update failed")
        return await real(*args)

    monkeypatch.setattr(incus, "remove_device", remove_device)
    with pytest.raises(IncusError, match="device update"):
        await box.versions.revert(AGENT, target.id, mount_broken=False)
    instance = box.fake.instances[box.name]
    broken = [n for n in box.snaps() if reason_of(n) == "before_revert"]
    assert len(broken) == 1
    assert instance["restored"] == broken[0]
    assert instance["status"] == "Running"
    await asyncio.sleep(0.05)
    assert box.wakes == []


async def test_a_stop_that_fails_starts_the_machine_again(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N5: the stop is part of the revert. A stop that fails after
    the machine stopped does not leave an agent that is on with a stopped
    machine."""
    target = await box.versions.save(AGENT, "agent")
    real = box.machines.stop

    async def stop(agent_id: str, *, force: bool = False) -> None:
        await real(agent_id, force=force)
        raise IncusError(500, "the stop answer got lost")

    monkeypatch.setattr(box.machines, "stop", stop)
    with pytest.raises(IncusError, match="stop answer"):
        await box.versions.revert(AGENT, target.id, mount_broken=False)
    assert box.fake.instances[box.name]["status"] == "Running"


async def test_a_definition_change_puts_one_wake_item(env: Env) -> None:
    """TASK-210.16: a new definition version puts one ``wake`` item with the
    names of the changed fields. A turn off and on keeps the version: no
    second item."""
    agent = await env.machine_agent()
    data = json.loads(agent.definition.to_json())
    data["operator_instructions"] = "Keep the logs short."
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    await env.h.agents.set_enabled(agent.id, False)
    await env.h.agents.set_enabled(agent.id, True)

    async def wakes() -> list[dict[str, Any]]:
        status, body = await env.channel(agent.id, "GET", "/inbox?lease=30")
        assert status == 200, body
        return [i for i in body["items"] if i["kind"] == "wake"]

    found: list[dict[str, Any]] = []

    async def one() -> bool:
        found.extend(await wakes())
        return bool(found)

    for _ in polls():
        if await one():
            break
        await asyncio.sleep(0.05)
    (wake,) = found
    assert wake["data"]["event"] == "definition_changed"
    assert wake["data"]["fields"] == ["operator_instructions"]
    await asyncio.sleep(0.2)
    assert await wakes() == []

    # TASK-210.34: no machine reads ``instructions``, so its change wakes
    # nobody. With another change, the wake does not name it.
    data["instructions"] = "A new fallback text."
    changed = await env.h.agents.update(
        agent.id, AgentDefinition.from_json(json.dumps(data))
    )
    assert changed.version == 3
    await wait_until(lambda: len(_snaps(env, agent.id)) == 2)
    data["instructions"] = "Another fallback text."
    data["budget"]["daily_usd"] = 3.0
    data["peers"]["max_per_hour"] = 5
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    found.clear()
    for _ in polls():
        if await one():
            break
        await asyncio.sleep(0.05)
    (wake,) = found
    assert (wake["data"]["version"], wake["data"]["fields"]) == (4, ["peers"])


# ------------------------------------------- the definition wake (TASK-210.34)
