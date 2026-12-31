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
import errno
import gc
import io
import json
import os
import random
import secrets
import sqlite3
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import AppContext
from hagent_app.common.egress_hosts import parse_entry
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.server import HttpServer
from hagent_app.machine import export_process, inbox, version_api
from hagent_app.machine import versions as rules
from hagent_app.machine.allowlist import (
    BROKEN_DEVICE,
    RAW_SECCOMP,
    ForbiddenConfigError,
    broken_device,
    check_patch,
)
from hagent_app.machine.bodies import HOLD, Bodies
from hagent_app.machine.channel import channel_error
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.export import (
    ExcludeError,
    excluded,
    parse_exclude,
    write_export,
)
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import Machines, machine_name
from hagent_app.machine.version_routes import VersionRoutes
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
from hagent_app.providers.provider_tools import ProviderAccess
from hagent_app.storage import Database
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.no_machines import NO_MACHINES
from helpers.other_kind import other_kind
from helpers.router import make_router
from helpers.tools import harness
from helpers.wait import WAIT_SECONDS, polls, wait_until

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


async def test_the_client_removes_only_a_device_that_the_shell_adds(
    box: Box,
) -> None:
    paths = box.machines.paths(AGENT)
    before = len(box.fake.writes())
    with pytest.raises(ForbiddenConfigError):
        await box.machines._incus.remove_device(box.name, "root", paths)
    with pytest.raises(ValueError, match="not the machine"):
        await box.machines._incus.remove_device("other", BROKEN_DEVICE, paths)
    with pytest.raises(ValueError, match="not a version name"):
        await box.machines._incus.snapshot_delete(box.name, "../x", paths)
    assert len(box.fake.writes()) == before


# --------------------------------------------------------------- saves


async def test_the_agent_saves_a_version_with_a_label(box: Box) -> None:
    version = await box.versions.save(AGENT, "agent", "before the new pipeline")
    assert version.reason == "agent"
    assert box.snaps() == [version.id]
    listing = await box.versions.listing(AGENT)
    assert [v.label for v in listing.versions] == ["before the new pipeline"]
    assert listing.disk_cap_bytes == 10 * GIB
    assert listing.disk_used_bytes == 16384


async def test_the_agent_saves_at_most_the_limit_in_one_day(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "db.sqlite")
    await db.run(_agent_row)
    async with short_dir() as folder, fake_incus(folder) as fake:
        root = folder / "m"
        root.mkdir()
        b = await _box(fake, root, db, version_agent_saves=2, versions_agent=1)
        try:
            await b.versions.save(AGENT, "agent")
            b.clock.now += timedelta(minutes=1)
            await b.versions.save(AGENT, "agent")
            # Retention removed the first one, but it still counts.
            assert len(b.snaps()) == 1
            b.clock.now += timedelta(minutes=1)
            with pytest.raises(VersionError) as err:
                await b.versions.save(AGENT, "agent")
            assert err.value.code == "rate_limited"
            # Other reasons do not count.
            await b.versions.save(AGENT, "schedule")
            b.clock.now += timedelta(days=1, minutes=1)
            await b.versions.save(AGENT, "agent")
        finally:
            await b.machines._incus.close()
            await db.close()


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
    # The outer shell set its limits again after the restore.
    assert instance["config"]["limits.memory"] == "1024MiB"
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


async def test_a_revert_without_mount_removes_a_restored_broken_device(
    box: Box,
) -> None:
    paths = box.machines.paths(AGENT)
    old = await box.versions.save(AGENT, "before_revert")
    await box.machines.mount_broken(AGENT, old.id)
    box.clock.now += timedelta(minutes=1)
    # This version holds the /mnt/broken device of ``old``.
    target = await box.versions.save(AGENT, "agent")
    await box.versions.delete(AGENT, old.id)
    result = await box.versions.revert(AGENT, target.id, mount_broken=False)
    assert not result.mounted
    assert BROKEN_DEVICE not in box.fake.instances[box.name]["devices"]
    del paths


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


async def test_a_revert_of_an_agent_that_is_off_does_not_start_it(
    box: Box,
) -> None:
    target = await box.versions.save(AGENT, "agent")
    box.on[AGENT] = False
    result = await box.versions.revert(AGENT, target.id, mount_broken=False)
    assert not result.started
    assert box.fake.instances[box.name]["status"] == "Stopped"
    # The item is there at the revert: the agent finds it at its next start.
    assert [e["version"] for _, e in box.wakes] == [target.id]


async def test_a_revert_to_an_unknown_version_changes_nothing(box: Box) -> None:
    before = len(box.fake.writes())
    with pytest.raises(VersionError) as err:
        await box.versions.revert(
            AGENT, snapshot_name("agent", START), mount_broken=True
        )
    assert err.value.code == "not_found"
    assert len(box.fake.writes()) == before


async def test_a_delete_of_the_mounted_version_removes_the_device_first(
    box: Box,
) -> None:
    broken = await box.versions.save(AGENT, "before_revert")
    await box.machines.mount_broken(AGENT, broken.id)
    await box.versions.delete(AGENT, broken.id)
    assert box.snaps() == []
    assert BROKEN_DEVICE not in box.fake.instances[box.name]["devices"]
    writes = [w for w in box.fake.writes() if w[0] in {"PUT", "DELETE"}]
    assert writes[-2][0] == "PUT"  # the device goes first
    assert writes[-1][0] == "DELETE"


# ------------------------------------------------------------- schedule


async def test_the_schedule_saves_one_version_a_day_while_the_machine_runs(
    box: Box,
) -> None:
    await box.versions.tick([AGENT])
    await box.versions.tick([AGENT])
    assert [reason_of(n) for n in box.snaps()] == ["schedule"]
    box.clock.now += timedelta(hours=25)
    await box.versions.tick([AGENT])
    assert len(box.snaps()) == 2
    await box.machines.stop(AGENT)
    box.clock.now += timedelta(hours=25)
    await box.versions.tick([AGENT])
    assert len(box.snaps()) == 2


# ------------------------------------------------------------- channel


@web.middleware
async def _hold(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    with Bodies().hold() as hold:
        request[HOLD] = hold
        return await handler(request)


async def _channel(box: Box) -> TestClient[Any, Any]:
    app = web.Application(middlewares=[_hold])
    VersionRoutes(box.versions, channel_error, lambda _r: AGENT).add(app)
    client: TestClient[Any, Any] = TestClient(TestServer(app))
    await client.start_server()
    return client


async def test_the_channel_saves_lists_and_holds_the_backup_exclusions(
    box: Box,
) -> None:
    client = await _channel(box)
    try:
        response = await client.post("/versions", json={"label": "x"})
        assert response.status == 201
        saved = await response.json()
        assert saved["reason"] == "agent"
        assert "mounted" not in saved
        listing = await (await client.get("/versions")).json()
        assert listing["disk_cap_bytes"] == 10 * GIB
        assert [v["id"] for v in listing["versions"]] == [saved["id"]]
        # Only the operator reverts or removes a version.
        for method, path in (
            ("POST", f"/versions/{saved['id']}/revert"),
            ("DELETE", f"/versions/{saved['id']}"),
        ):
            response = await client.request(method, path)
            assert response.status == 405
            assert (await response.json())["error"]["code"] == "not_supported"
        assert box.snaps() == [saved["id"]]
        assert await (await client.get("/backup")).json() == {"exclude": []}
        body = {"exclude": ["/var/cache/**", "/home/agent/models/**"]}
        response = await client.put("/backup", json=body)
        assert response.status == 200
        assert await (await client.get("/backup")).json() == body
        response = await client.put("/backup", json={"exclude": ["relative"]})
        assert response.status == 400
        response = await client.post("/versions", json={"label": "x" * 201})
        assert response.status == 400
    finally:
        await client.close()


# --------------------------------------------------------------- export


def test_the_exclusion_list_has_rules() -> None:
    assert parse_exclude({"exclude": ["/a/**", "/a/**"]}) == ["/a/**"]
    bodies: list[Any] = [
        {"exclude": "/a"},
        {"exclude": ["a"]},
        {"exclude": ["/a/../etc"]},
        {"exclude": [f"/p{i}" for i in range(101)]},
        {"exclude": [], "other": 1},
        [],
    ]
    for body in bodies:
        with pytest.raises(ExcludeError):
            parse_exclude(body)
    assert excluded("/var/cache/a/b", ["/var/cache/**"])
    assert not excluded("/var/cache", ["/var/cache/**"])
    assert excluded("/var/cache", ["/var/cache"])
    assert excluded("/home/agent/models/x.bin", ["/home/*/models/**"])


def test_the_exclusions_follow_the_glob_rules() -> None:
    """The same answers as ``PurePosixPath.full_match``."""
    parts = ["a", "b", ".c", "ab", "a\nb", "*", "**", "?", "a*", "*b", "[ab]", "**b"]
    rng = random.Random(1)  # noqa: S311 - test data
    for _ in range(20_000):
        pattern = "/" + "/".join(rng.choices(parts, k=rng.randint(1, 5)))
        path = "/" + "/".join(rng.choices(parts[:5], k=rng.randint(1, 6)))
        expected = PurePosixPath(path).full_match(pattern)
        assert excluded(path, [pattern]) == expected, (path, pattern)
    # A slash at the end, a double slash and "." do not change a pattern.
    assert excluded("/var/cache", ["/var//./cache/"])
    assert excluded("/var/cache", ["///var/cache"])
    # A name that is no UTF-8.
    assert excluded("/srv/\udcff.bin", ["/srv/*.bin"])


@pytest.mark.parametrize(
    "pattern",
    [
        "/" + "**/*/" * 10 + "zzz",
        "/" + "**/*/" * 200 + "zzz",
        "/**/" + "*a" * 500 + "b",
        "/" + "/".join(["*"] * 511),
    ],
)
def test_the_match_of_an_exclusion_has_a_bounded_time(pattern: str) -> None:
    (accepted,) = parse_exclude({"exclude": [pattern]})
    path = "/" + "/".join(["a" * 20] * 200)
    code = (
        "import json, sys, time\n"
        "from hagent_app.machine.export import excluded\n"
        "pattern, path = json.load(sys.stdin)\n"
        "excluded('/x', [pattern])\n"
        "start = time.process_time()\n"
        "found = excluded(path, [pattern])\n"
        "print(json.dumps([found, time.process_time() - start]))\n"
    )
    # A process of its own, so that its time limit holds.
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        input=json.dumps([accepted, path]),
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    found, seconds = json.loads(done.stdout)
    assert found is False
    # The slowest pattern takes about 0.05 s.
    assert seconds < 1.0


def _archive(root: Path, patterns: list[str]) -> set[str]:
    out = io.BytesIO()
    write_export(root, patterns, out)
    out.seek(0)
    with tarfile.open(fileobj=out, mode="r:gz") as tar:
        return set(tar.getnames())


def test_the_archive_follows_the_rules_for_slashes(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data/history").write_text("x")
    full = {"data", "data/history"}
    # A path with exactly two slashes at its start is no path of the machine.
    assert _archive(tmp_path, ["//data/**"]) == full
    assert _archive(tmp_path, ["//**"]) == full
    assert _archive(tmp_path, ["/data/**"]) == {"data"}
    # A character class matches within one segment, as * and ? do.
    assert _archive(tmp_path, ["/data[!0]history"]) == full
    assert _archive(tmp_path, ["/data/[!0]istory"]) == {"data"}


@pytest.mark.parametrize("failing", [1, 2])
def test_a_folder_that_cannot_be_read_ends_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    """The first scan is the check of the size, the second one the archive."""
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder/file").write_text("x")
    scandir, scans = os.scandir, 0

    def scan(path: Any) -> Any:
        nonlocal scans
        if os.fspath(path).endswith("/folder"):
            scans += 1
            if scans == failing:
                raise OSError(errno.EIO, "Input/output error")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", scan)
    with pytest.raises(OSError, match="Input/output error"):
        write_export(tmp_path, [], io.BytesIO(), max_bytes=1024)
    assert scans == failing


async def test_an_early_end_of_the_export_closes_its_pipes(tmp_path: Path) -> None:
    (tmp_path / "big").write_bytes(os.urandom(2 * 1024 * 1024))

    def handles() -> int:
        return len(list(Path("/proc/self/fd").iterdir()))

    async def early_end() -> None:
        chunks = export_process.export_chunks(tmp_path, [])
        assert await anext(chunks)
        # The process goes on until the pipe is full.
        await asyncio.sleep(0.25)
        await chunks.aclose()

    # The first process can open files that the event loop keeps.
    await early_end()
    gc.collect()
    gc.disable()
    try:
        before = handles()
        for _ in range(3):
            await early_end()
        await wait_until(lambda: handles() <= before, 5)
    finally:
        gc.enable()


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


@pytest.mark.parametrize("running", [True, False])
async def test_a_revert_repairs_edited_mounts_and_limits(
    box: Box, running: bool
) -> None:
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
    assert restored["config"] == expected_config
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


@pytest.mark.parametrize(
    "body", [[], {"label": 1}, {"label": "x" * 201}, {"reason": "agent"}]
)
async def test_a_bad_operator_save_is_refused(env: Env, body: Any) -> None:
    agent = await env.machine_agent()
    url = f"/api/agents/{agent.id}/machine/versions"
    response = await env.api.post(url, json=body)
    assert response.status == 400
    assert _snaps(env, agent.id) == []


async def test_an_operator_save_needs_a_machine(env: Env) -> None:
    agent = await env.machine_agent()
    name = machine_name(env.machine._machines().config, agent.id)
    del env.fake.instances[name]
    response = await env.api.post(f"/api/agents/{agent.id}/machine/versions")
    assert response.status == 404
    assert (await response.json())["error"]["code"] == "not_found"


async def test_the_operator_reverts_from_the_management_api(env: Env) -> None:
    agent = await env.machine_agent()
    status, saved = await env.channel(agent.id, "POST", "/versions", {"label": "ok"})
    assert status == 201, saved
    base = f"/api/agents/{agent.id}/machine"
    response = await env.api.get(f"{base}/versions")
    assert response.status == 200
    listing = await response.json()
    assert [v["label"] for v in listing["versions"]] == ["ok"]
    assert listing["broken_mounted"] is None
    response = await env.api.post(
        f"{base}/versions/{saved['id']}/revert", json={"mount_broken": True}
    )
    assert response.status == 200, await response.text()
    result = await response.json()
    assert result["broken_mounted"] is True
    assert result["started"] is True
    # The agent finds a wake item with the reverted event in its inbox
    # (TASK-210.16).
    status, body = await env.channel(agent.id, "GET", "/inbox?wait=25")
    assert status == 200, body
    (wake,) = [i for i in body["items"] if i["kind"] == "wake"]
    assert wake["cause"] == "revert"
    event = wake["data"]
    assert event["version"] == saved["id"]
    assert event["broken_version"] == result["broken_version"]
    assert event["broken_mounted"] is True
    # The export reads the snapshot path; without it the API says so.
    response = await env.api.get(f"{base}/versions/{saved['id']}/export")
    assert response.status == 503
    assert (await response.json())["error"]["code"] == "export_unavailable"
    response = await env.api.delete(f"{base}/broken")
    assert response.status == 204
    response = await env.api.delete(f"{base}/versions/{result['broken_version']}")
    assert response.status == 204
    response = await env.api.delete(f"{base}/versions/{result['broken_version']}")
    assert response.status == 404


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


async def test_the_file_browser_shows_a_version_of_a_stopped_machine(
    env: Env, exported: Exported, tmp_path: Path
) -> None:
    (tmp_path / "secret").write_text("app token")
    (exported.rootfs / "srv/agent").mkdir(parents=True)
    (exported.rootfs / "srv/agent/main.py").write_text("print('old')\n")
    (exported.rootfs / "leak").symlink_to(tmp_path / "secret")
    await env.machine._machines().stop(exported.agent_id)
    base = f"/api/agents/{exported.agent_id}/machine"
    version = exported.url.split("/")[-2]

    async def get(route: str, /, **query: str) -> tuple[int, bytes]:
        response = await env.api.get(f"{base}/{route}", params=query)
        assert response.status != 200 or (
            response.headers["Cache-Control"] == "no-store"
        )
        return response.status, await response.read()

    status, body = await get("fs", version=version)
    assert (status, json.loads(body)["path"]) == (200, "/srv/agent")
    assert [e["name"] for e in json.loads(body)["entries"]] == ["main.py"]
    file = {"path": "/srv/agent/main.py", "version": version}
    status, body = await get("fs", **file)
    assert (status, json.loads(body)["text"]) == (200, "print('old')")
    assert await get("fs/download", **file) == (200, b"print('old')\n")
    # The machine itself does not run.
    status, body = await get("fs", path="/")
    assert (status, json.loads(body)["error"]["code"]) == (409, "machine_not_running")

    unknown = version[:-6] + "zzzzzz"
    for query, answer in (
        ({"path": "/leak", "version": version}, (404, "not_found")),
        ({"path": "/", "version": unknown}, (404, "not_found")),
        ({"path": "/", "version": "../../secret"}, (404, "not_found")),
        ({"path": "/", "version": ""}, (404, "not_found")),
        ({"path": "/..", "version": version}, (400, "bad_request")),
    ):
        for route in ("fs", "fs/download"):
            status, body = await get(route, **query)
            assert (status, json.loads(body)["error"]["code"]) == answer
    # The app has no mount of the pool.
    exported.rootfs.rename(tmp_path / "gone")
    for route in ("fs", "fs/download"):
        status, body = await get(route, path="/", version=version)
        assert (status, json.loads(body)["error"]["code"]) == (
            503,
            "version_unavailable",
        )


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


@pytest.mark.parametrize(
    ("owner", "step"),
    [
        (version_api.VersionApi, "_agent"),
        (MachineVersions, "has"),
        (MachineVersions, "exclude"),
    ],
)
async def test_the_export_ends_when_the_browser_leaves_before_the_archive(
    env: Env,
    exported: Exported,
    monkeypatch: pytest.MonkeyPatch,
    owner: type,
    step: str,
) -> None:
    started, ended = asyncio.Event(), asyncio.Event()

    async def slow(*_: Any) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()

    monkeypatch.setattr(owner, step, slow)
    browser = asyncio.create_task(env.api.get(exported.url))
    async with asyncio.timeout(WAIT_SECONDS):
        await started.wait()
    browser.cancel()
    async with asyncio.timeout(5):
        await ended.wait()
    assert not _export_processes(exported.rootfs)


async def test_the_time_limit_and_an_incus_fault_hold_for_the_lookup(
    env: Env, exported: Exported, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fault(*_: Any) -> bool:
        raise aiohttp.ServerTimeoutError

    async def slow(*_: Any) -> bool:
        await asyncio.sleep(60)
        return True

    monkeypatch.setattr(MachineVersions, "has", fault)
    response = await env.api.get(exported.url)
    assert response.status == 502
    assert (await response.json())["error"]["code"] == "incus_error"
    monkeypatch.setattr(version_api, "EXPORT_SECONDS", 0.5)
    monkeypatch.setattr(MachineVersions, "has", slow)
    response = await env.api.get(exported.url)
    assert response.status == 504
    assert (await response.json())["error"]["code"] == "timeout"


async def test_a_version_that_goes_away_ends_the_export_with_an_error(
    env: Env, exported: Exported, monkeypatch: pytest.MonkeyPatch
) -> None:
    def chunks(root: Path, patterns: list[str]) -> Any:
        root.rmdir()
        return export_process.export_chunks(root, patterns)

    monkeypatch.setattr(version_api, "export_chunks", chunks)
    response = await env.api.get(exported.url)
    assert response.status == 502
    assert (await response.json())["error"]["code"] == "export_failed"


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


async def test_an_export_above_the_time_limit_ends_with_an_error(
    env: Env, exported: Exported, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(version_api, "EXPORT_SECONDS", 3.0)
    # Data that does not compress, so that the answer starts at once.
    (exported.rootfs / "a").write_bytes(os.urandom(1024 * 1024))
    _sparse(exported.rootfs / "big", 200 * GIB)
    response = await env.api.get(exported.url)
    assert response.status == 200
    # The connection ends before the end of the body, so the browser shows a
    # failed download.
    with pytest.raises(aiohttp.ClientError):
        await response.read()
    await _no_export(exported.rootfs, WAIT_SECONDS)


async def test_the_time_limit_holds_for_a_browser_that_does_not_read(
    env: Env, exported: Exported, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(version_api, "EXPORT_SECONDS", 3.0)
    (exported.rootfs / "big").write_bytes(os.urandom(32 * 1024 * 1024))
    response = await env.api.get(exported.url)
    assert response.status == 200
    assert _export_processes(exported.rootfs)
    # The client reads nothing more: its buffers and the pipe are full.
    await _no_export(exported.rootfs, WAIT_SECONDS)
    response.close()


async def test_the_event_loop_runs_during_an_export(
    env: Env, exported: Exported
) -> None:
    folder = exported.rootfs
    for _ in range(64):
        folder /= "d"
    folder.mkdir(parents=True)
    (folder / "file").write_bytes(os.urandom(4 * 1024 * 1024))
    pattern = "/" + "**/*/" * 10 + "zzz"
    status, _ = await env.channel(
        exported.agent_id, "PUT", "/backup", {"exclude": [pattern]}
    )
    assert status == 200
    # For each run: the most CPU time that the app used between two turns of
    # the loop, and the longest time between two turns as a part of the run.
    # Work of the app in the way of the loop shows in the first one, and a wait
    # in the second one. A busy computer makes the whole run longer.
    work: list[float] = []
    part: list[float] = []

    async def watch() -> None:
        while True:
            start, wall = time.process_time(), time.monotonic()
            await asyncio.sleep(0.001)
            work[-1] = max(work[-1], time.process_time() - start)
            part[-1] = max(part[-1], time.monotonic() - wall)

    watcher = asyncio.create_task(watch())
    try:
        # A busy computer can delay the loop in one run, not in each run.
        for _ in range(5):
            work.append(0.0)
            part.append(0.0)
            begin = time.monotonic()
            async with asyncio.timeout(WAIT_SECONDS):
                response = await env.api.get(exported.url)
                assert response.status == 200
                assert len(await response.read()) > 4 * 1024 * 1024
            part[-1] /= time.monotonic() - begin
    finally:
        watcher.cancel()
    assert min(work) < 0.05, work
    assert min(part) < 0.5, part


async def test_an_export_that_cannot_run_ends_with_an_error(
    env: Env, exported: Exported, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export_process, "PROGRAM", exported.rootfs / "missing.py")
    response = await env.api.get(exported.url)
    assert response.status == 502
    assert (await response.json())["error"]["code"] == "export_failed"


async def test_the_version_routes_refuse_an_agent_of_another_harness(
    env: Env,
) -> None:
    with other_kind() as kind:
        agent = await env.h.agent(kind=kind)
        assert not MACHINE.owns(agent.definition)
        response = await env.api.get(f"/api/agents/{agent.id}/machine/versions")
        assert response.status == 404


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


async def test_retention_keeps_a_fixed_number_of_operator_versions(box: Box) -> None:
    keep = box.config.versions_operator
    made = []
    for n in range(keep + 3):
        box.clock.now = START + timedelta(hours=n)
        made.append((await box.versions.save(AGENT, "operator", str(n))).id)
    assert box.snaps() == made[3:]
    # No age rule: they stay until newer ones take their places.
    box.clock.now = START + timedelta(days=400)
    await box.versions.tick([AGENT])
    assert [n for n in box.snaps() if reason_of(n) == "operator"] == made[3:]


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


@pytest.mark.parametrize("tails", ["za", "az"])
async def test_the_order_of_two_saves_in_one_second(
    two: Callable[[int], Awaitable[Box]], monkeypatch: pytest.MonkeyPatch, tails: str
) -> None:
    """The random end of the name says nothing about the order. A save that fails
    removes no version of the operator, also not the oldest one."""
    box = await two(2)
    tail = iter([*tails[0] * 6, *tails[1] * 6, *"m" * 6, *"n" * 6])
    monkeypatch.setattr(secrets, "choice", lambda _: next(tail))
    made = []
    for n in range(2):
        box.clock.now = START + timedelta(milliseconds=200 * n)
        made.append((await box.versions.save(AGENT, "operator", str(n))).id)
    listed = (await box.versions.listing(AGENT)).versions
    assert [v.label for v in listed] == ["1", "0"]
    box.clock.now = START + timedelta(milliseconds=400)
    box.fake.full_disk_snapshots = 9
    with pytest.raises(Exception, match="quota"):
        await box.versions.save(AGENT, "operator", "2")
    assert set(box.snaps()) == set(made)
    box.fake.full_disk_snapshots = 0
    third = await box.versions.save(AGENT, "operator", "2")
    assert set(box.snaps()) == {made[1], third.id}


async def test_the_order_of_versions_with_no_record(box: Box) -> None:
    """Incus knows the time of such a version."""
    made = []
    for n, tail in enumerate("zma"):
        name = box.add_snap("operator", START + timedelta(milliseconds=200 * n))
        made.append(name[:-6] + tail * 6)
        box.fake.snaps[box.name][-1]["name"] = made[-1]
    listed = (await box.versions.listing(AGENT)).versions
    assert [v.id for v in reversed(listed)] == made


async def test_a_count_of_one_keeps_one_operator_version(
    two: Callable[[int], Awaitable[Box]],
) -> None:
    box = await two(1)
    for n in range(3):
        box.clock.now = START + timedelta(seconds=n)
        saved = await box.versions.save(AGENT, "operator", str(n))
        assert box.snaps() == [saved.id]


async def _fails_after_the_snapshot(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    """The database is full from the moment that the snapshot is there."""
    snapshot, run = box.machines.snapshot, box.db.run
    full = False

    async def take(agent_id: str, name: str) -> bool:
        nonlocal full
        grew = await snapshot(agent_id, name)
        full = True
        return grew

    async def write(work: Callable[[Any], Any]) -> Any:
        if full:
            msg = "database or disk is full"
            raise sqlite3.OperationalError(msg)
        return await run(work)

    with monkeypatch.context() as patch:
        patch.setattr(box.machines, "snapshot", take)
        patch.setattr(box.db, "run", write)
        with pytest.raises(sqlite3.OperationalError):
            await box.versions.save(AGENT, "operator", "no record")


async def test_a_snapshot_with_no_confirmed_record_replaces_no_version(
    two: Callable[[int], Awaitable[Box]], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = await two(1)
    first = await box.versions.save(AGENT, "operator", "mine")
    box.clock.now = START + timedelta(seconds=1)
    await _fails_after_the_snapshot(box, monkeypatch)
    box.clock.now = START + timedelta(hours=1)
    await box.versions.save(AGENT, "agent")
    await box.versions.tick([AGENT])
    assert first.id in box.snaps()
    labels = [v.label for v in (await box.versions.listing(AGENT)).versions]
    assert "mine" in labels
    # The next good save replaces both.
    last = await box.versions.save(AGENT, "operator", "next")
    assert [n for n in box.snaps() if reason_of(n) == "operator"] == [last.id]


async def test_a_clock_step_does_not_change_the_order_of_the_saves(
    two: Callable[[int], Awaitable[Box]],
) -> None:
    box = await two(2)
    made = []
    for seconds in (0, -60, 10):
        box.clock.now = START + timedelta(seconds=seconds)
        made.append((await box.versions.save(AGENT, "operator", "x")).id)
    assert set(box.snaps()) == set(made[1:])
    listed = (await box.versions.listing(AGENT)).versions
    assert [v.id for v in reversed(listed)] == made[1:]


async def test_a_late_clean_up_after_a_clock_step_keeps_the_last_save(
    two: Callable[[int], Awaitable[Box]], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = await two(1)
    await box.versions.save(AGENT, "operator", "old")
    box.clock.now = START - timedelta(minutes=1)

    async def fails(*_: Any) -> None:
        raise IncusError(500, "busy")

    with monkeypatch.context() as patch:
        patch.setattr(box.machines, "delete_snapshot", fails)
        last = await box.versions.save(AGENT, "operator", "last")
    assert len(box.snaps()) == 2
    await box.versions.tick([AGENT])
    assert [n for n in box.snaps() if reason_of(n) == "operator"] == [last.id]


@pytest.mark.parametrize("reason", ["agent", "schedule", "definition_change"])
async def test_a_failed_save_removes_no_version_of_its_reason(
    box: Box, reason: Reason
) -> None:
    box.versions._config = replace(
        box.config, versions_agent=1, versions_scheduled=1, versions_definition=1
    )
    only = await box.versions.save(AGENT, reason)
    box.clock.now = START + timedelta(hours=30)
    box.fake.full_disk_snapshots = 2
    with pytest.raises(IncusError):
        await box.versions.save(AGENT, reason)
    assert box.snaps() == [only.id]
    good = await box.versions.save(AGENT, reason)
    assert box.snaps() == [good.id]


async def test_failed_saves_leave_no_pile_of_records(box: Box) -> None:
    box.fake.full_disk_snapshots = 1000
    for _ in range(5):
        with pytest.raises(IncusError):
            await box.versions.save(AGENT, "agent")
    count = "SELECT COUNT(*) FROM machine_versions"
    assert await box.db.run(lambda c: c.execute(count).fetchone()[0]) == 1
    box.fake.full_disk_snapshots = 0
    saved = await box.versions.save(AGENT, "agent")
    assert box.snaps() == [saved.id]
    assert await box.db.run(lambda c: c.execute(count).fetchone()[0]) == 1


async def test_the_daily_save_does_not_wait_for_a_failed_one_or_the_clock(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    def daily() -> int:
        return sum(reason_of(n) == "schedule" for n in box.snaps())

    def full(*_: Any) -> None:
        msg = "database or disk is full"
        raise sqlite3.OperationalError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(rules, "_confirm", full)
        await box.versions.tick([AGENT])
    assert daily() == 1
    for expected in (2, 2):
        await box.versions.tick([AGENT])
        assert daily() == expected
    # The clock was a year ahead, and now it is right.
    box.clock.now = START - timedelta(days=365)
    for expected in (3, 3):
        await box.versions.tick([AGENT])
        assert daily() == expected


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


async def test_many_definition_changes_never_stop_a_new_version(box: Box) -> None:
    """TASK-237, the probe of review S7: with the default settings, 100
    definition-change versions of 120 MiB used 11.7 GiB of the 10 GiB cap,
    and each next save failed with too_large. The count rule keeps the newest
    ``versions_definition`` ones and removes the oldest first."""
    keep = box.config.versions_definition
    assert keep == 50
    size = 120 * 1024**2

    def grow() -> None:
        # A new snapshot holds almost no own data. It grows when the machine
        # changes its files.
        for snap in box.fake.snaps[box.name]:
            snap["size"] = size

    box.add_snap("schedule", START - timedelta(days=1), size)
    box.add_snap("agent", START - timedelta(days=1), size)
    made: list[str] = []
    for n in range(4 * keep):
        box.clock.now = START + n * timedelta(minutes=10)
        async with box.locks.setdefault(AGENT, asyncio.Lock()):
            made.append(
                (
                    await box.versions.save_locked(
                        AGENT, "definition_change", definition_version=n + 2
                    )
                ).id
            )
        grow()
    left = [n for n in box.snaps() if reason_of(n) == "definition_change"]
    assert sorted(left) == sorted(made[-keep:])
    # The other saves fit too.
    await box.versions.save(AGENT, "agent")
    await box.versions.save(AGENT, "schedule")
    listing = await box.versions.listing(AGENT)
    assert listing.disk_kept_bytes < listing.disk_cap_bytes
    assert listing.to_json()["cap_full"] is False


async def test_the_listing_names_a_full_cap(box: Box) -> None:
    """TASK-237: when the versions that the cap cannot remove fill it, the
    listing says so, and the UI names the cause."""
    hour = timedelta(hours=1)
    box.add_snap("agent", START - 2 * hour, GIB)
    box.add_snap("schedule", START - 3 * hour, GIB)
    listing = (await box.versions.listing(AGENT)).to_json()
    assert (listing["disk_kept_bytes"], listing["cap_full"]) == (2 * GIB, False)
    # Exactly at the cap: no save fits.
    broken = box.add_snap("before_revert", START - hour, 8 * GIB)
    listing = (await box.versions.listing(AGENT)).to_json()
    assert (listing["disk_kept_bytes"], listing["cap_full"]) == (10 * GIB, True)
    with pytest.raises(VersionError) as err:
        await box.versions.save(AGENT, "agent")
    assert err.value.code == "too_large"
    # One byte below the cap: the save fits.
    box.fake.snaps[box.name][-1]["size"] = 8 * GIB - 1
    listing = (await box.versions.listing(AGENT)).to_json()
    assert listing["cap_full"] is False
    await box.versions.save(AGENT, "agent")
    assert broken in box.snaps()


def test_cap_full_is_about_the_saves_of_the_agent() -> None:
    """Review N1: a definition-change save removes one more definition-change
    version, so it can fit when an agent save does not. ``cap_full`` names
    the agent and scheduled saves."""
    config = MachineConfig()
    snaps = [
        _Snap(
            snapshot_name("definition_change", START - timedelta(hours=50 - i)),
            "definition_change",
            START - timedelta(hours=50 - i),
            206 * 1024**2,
            seq=i,
            confirmed=True,
        )
        for i in range(50)
    ]
    agent = retention_victims(snaps, now=START, config=config, adding="agent")
    change = retention_victims(
        snaps, now=START, config=config, adding="definition_change"
    )
    assert agent.kept >= config.version_cap_bytes
    assert change.used < config.version_cap_bytes


def test_a_version_past_the_count_and_the_age_is_removed_once() -> None:
    """A definition-change version can be past the count and the age: the
    plan names it once, so the removal does not fail on a second delete."""
    config = MachineConfig(versions_definition=1)
    snaps = [
        _Snap(
            snapshot_name("definition_change", START - timedelta(days=40 - i)),
            "definition_change",
            START - timedelta(days=40 - i),
            0,
        )
        for i in range(3)
    ]
    plan = retention_victims(snaps, now=START, config=config)
    assert sorted(plan.victims) == sorted(s.name for s in snaps)
    assert len(plan.victims) == len(set(plan.victims))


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


def test_the_pool_dir_follows_the_pool() -> None:
    """Review N1: the default pool path uses the pool name."""
    assert MachineConfig(pool="other").pool_dir == "/var/lib/incus/storage-pools/other"
    assert MachineConfig().pool_dir == "/var/lib/incus/storage-pools/machines"
    assert MachineConfig(pool="other", pool_dir="/srv/p").pool_dir == "/srv/p"


async def test_a_definition_change_after_a_restart_saves_a_version(
    env: Env,
) -> None:
    """Review N2: the app keeps no definition version in memory, so a
    change that arrives just after a restart saves a version too."""
    agent = await env.machine_agent()
    getattr(env.machine, "_seen_versions", {}).clear()  # as after a restart
    data = json.loads(agent.definition.to_json())
    data["operator_instructions"] = "Keep the logs short."
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    await wait_until(lambda: len(_snaps(env, agent.id)) == 1)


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


async def _wakes(env: Env, agent_id: str) -> list[tuple[int, list[str]]]:
    """The version and the fields of each ``definition_changed`` wake."""
    rows = await env.h.db.run(
        lambda c: c.execute(
            "SELECT data FROM machine_inbox WHERE agent_id = ? AND kind = 'wake'"
            " ORDER BY id",
            (agent_id,),
        ).fetchall()
    )
    found = [json.loads(r["data"]) for r in rows]
    assert {w["event"] for w in found} <= {"definition_changed"}
    return [(w["version"], w["fields"]) for w in found]


async def _settled(env: Env, agent: Agent, version: int) -> None:
    """Wait until the app compared ``version``. The mark moves in the
    transaction that puts the wake."""
    sql = "SELECT version FROM machine_wake_marks WHERE agent_id = ?"
    async with asyncio.timeout(WAIT_SECONDS):
        while True:
            row = await env.h.db.run(lambda c: c.execute(sql, (agent.id,)).fetchone())
            if row is not None and row["version"] >= version:
                return
            await asyncio.sleep(0.01)


def _with(agent: Agent, **changes: Any) -> AgentDefinition:
    return AgentDefinition.from_json(
        json.dumps({**json.loads(agent.definition.to_json()), **changes})
    )


async def test_two_edits_with_no_pause_give_one_wake_with_each_field(
    env: Env,
) -> None:
    """Both steps of the app read the newest version. The wake names the
    fields of each version since the last one, not only of the newest."""
    agent = await env.machine_agent()
    brief = _with(agent, operator_instructions="Keep the logs short.")
    async with env.machine._agent_lock(agent.id):
        await env.h.agents.update(agent.id, brief)
        data = {**json.loads(brief.to_json()), "instructions": "A new fallback."}
        await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    await _settled(env, agent, 3)
    assert await _wakes(env, agent.id) == [(3, ["operator_instructions"])]

    # A change back is a change too: the agent can have read the version
    # between the two.
    async with env.machine._agent_lock(agent.id):
        for text in ("Keep the logs long.", "Keep the logs short."):
            data["operator_instructions"] = text
            await env.h.agents.update(
                agent.id, AgentDefinition.from_json(json.dumps(data))
            )
    await _settled(env, agent, 5)
    assert (await _wakes(env, agent.id))[1:] == [(5, ["operator_instructions"])]


async def test_a_change_of_the_budget_alone_makes_no_version_and_no_wake(
    env: Env,
) -> None:
    """TASK-210.23: the files of ``/hagent`` still get the new budget."""
    agent = await env.machine_agent()
    folder = env.machine._machines().prepare_metadata(agent.id)

    def budget() -> Any:
        return json.loads((folder / "budget.json").read_text())["daily_usd"]

    definition = _with(agent, budget={"daily_usd": 3.0})
    await env.h.agents.update(agent.id, definition)
    await _settled(env, agent, 2)
    assert (_snaps(env, agent.id), await _wakes(env, agent.id)) == ([], [])
    assert budget() == 3.0
    # A brief and then a budget before the app looks: the brief counts.
    async with env.machine._agent_lock(agent.id):
        for usd in (3.0, 4.0):
            data = json.loads(definition.to_json())
            data["operator_instructions"] = "Keep the logs short."
            data["budget"]["daily_usd"] = usd
            await env.h.agents.update(
                agent.id, AgentDefinition.from_json(json.dumps(data))
            )
    await _settled(env, agent, 4)
    assert len(_snaps(env, agent.id)) == 1
    assert await _wakes(env, agent.id) == [(4, ["operator_instructions"])]
    assert budget() == 4.0
    # The version of the brief is there: the next budget makes none. Nor does
    # it without the record, which goes away some time after the version.
    await env.h.db.run(
        lambda c: c.execute(
            "DELETE FROM machine_versions WHERE agent_id = ?", (agent.id,)
        )
    )
    data["budget"]["daily_usd"] = 5.0
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    await _settled(env, agent, 5)
    assert len(_snaps(env, agent.id)) == 1
    assert len(await _wakes(env, agent.id)) == 1


async def test_a_change_just_before_a_stop_wakes_the_agent_after_the_start(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    brief = _with(agent, operator_instructions="Keep the logs short.")
    # The app stops after the save: no step of the app sees the change.
    await env.h.db.run(lambda c: store.update_agent(c, agent.id, brief))
    for _ in range(2):
        await env.machine._reconcile({})
    assert await _wakes(env, agent.id) == [(2, ["operator_instructions"])]

    # The prune of the inbox does not make the old change new again.
    await env.h.db.run(lambda c: c.execute("DELETE FROM machine_inbox"))
    await env.machine._reconcile({})
    changed = _with(agent, operator_instructions="Keep the logs short.", name="Box")
    await env.h.agents.update(agent.id, changed)
    await _settled(env, agent, 3)
    assert await _wakes(env, agent.id) == [(3, ["name"])]


async def test_a_full_inbox_delays_the_wake(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    agent = await env.machine_agent()
    monkeypatch.setattr(inbox, "MAX_WAITING_ITEMS", 0)
    brief = _with(agent, operator_instructions="Keep the logs short.")
    await env.h.agents.update(agent.id, brief)
    refused = "no definition wake item"
    await wait_until(lambda: any(refused in r.getMessage() for r in caplog.records))
    assert await _wakes(env, agent.id) == []
    monkeypatch.undo()
    await env.h.agents.set_enabled(agent.id, False)
    await env.h.agents.set_enabled(agent.id, True)
    await _settled(env, agent, 2)
    assert await _wakes(env, agent.id) == [(2, ["operator_instructions"])]


@pytest.mark.parametrize(
    "change",
    [
        {"concurrency": {"max_unanswered": 7}},
        {"on_failure": {"mode": "fixed", "value": "off"}},
        {"machine": {"notify_critical": True}},
    ],
    ids=lambda c: next(iter(c)),
)
async def test_a_field_that_the_agent_cannot_see_wakes_nobody(
    env: Env, change: dict[str, Any]
) -> None:
    """The app reads these fields. No route and no file of the machine has
    them, so the agent can do nothing with the wake."""
    agent = await env.machine_agent()
    meta = Path(env.machine._machines().config.root_dir) / "run"

    async def seen() -> list[Any]:
        found: list[Any] = [
            await env.channel(agent.id, "GET", path)
            for path in ("/self", "/self/scope")
        ]
        for path in sorted((meta / f"hagent-{agent.id}").glob("[!.]*.*")):
            text = path.read_text()
            if path.suffix == ".json":
                found.append({**json.loads(text), "definition_version": 0})
            else:
                found.append(text)
        return found

    before = await seen()
    await env.h.agents.update(agent.id, _with(agent, **change))
    await _settled(env, agent, 2)
    assert (await env.h.agents.get(agent.id)).version == 2
    assert await seen() == before
    assert await _wakes(env, agent.id) == []


async def test_the_agent_sees_its_provider_tools(env: Env) -> None:
    """TASK-293.5: a change wakes the agent, and the relay reads the new list and the
    egress list."""
    agent = await env.machine_agent()
    _, facts = await env.channel(agent.id, "GET", "/self")
    assert facts["provider_tools"] == []
    assert await env.machine._provider_access(agent.id) == ProviderAccess()
    changed = {"provider_tools": ["web_search", "mcp"], "egress": ["a.example:443"]}
    await env.h.agents.update(agent.id, _with(agent, machine=changed))
    await _settled(env, agent, 2)
    [(version, fields)] = await _wakes(env, agent.id)
    assert (version, set(fields)) == (2, {"machine.egress", "machine.provider_tools"})
    _, facts = await env.channel(agent.id, "GET", "/self")
    assert facts["provider_tools"] == ["web_search", "mcp"]
    assert await env.machine._provider_access(agent.id) == ProviderAccess(
        frozenset({"web_search", "mcp"}), (parse_entry("a.example:443"),)
    )


async def test_a_new_choice_for_the_template_alone_wakes_nobody(env: Env) -> None:
    """TASK-297: the agent program looks at ``template.json`` by itself. A wake cost a
    model call for each switch. A version of the machine still protects its files."""
    agent = await env.machine_agent()
    changed = {"template": {"skills": {"charts": False}}}
    await env.h.agents.update(agent.id, _with(agent, machine=changed))
    await _settled(env, agent, 2)
    assert await _wakes(env, agent.id) == []
    # With another field, the wake names both.
    both = {"template": {"skills": {"charts": True}}, "egress": ["a.example:443"]}
    await env.h.agents.update(agent.id, _with(agent, machine=both))
    await _settled(env, agent, 3)
    [(version, fields)] = await _wakes(env, agent.id)
    assert (version, fields) == (3, ["machine.egress", "machine.template"])


async def test_a_change_of_the_egress_list_wakes_the_agent(env: Env) -> None:
    """TASK-210.39: ``GET /self`` shows the list, so the agent can use it. The
    other field of ``machine`` stays out of the wake."""
    agent = await env.machine_agent()
    changed = {"egress": ["a.example:443"], "notify_critical": True}
    await env.h.agents.update(agent.id, _with(agent, machine=changed))
    await _settled(env, agent, 2)
    assert await _wakes(env, agent.id) == [(2, ["machine.egress"])]
    _, facts = await env.channel(agent.id, "GET", "/self")
    assert facts["egress"] == {"allow": ["a.example:443"]}
