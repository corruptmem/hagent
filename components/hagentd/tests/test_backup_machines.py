"""TASK-293.20: an export with the machines.

Each install runs the app parts with a fake Incus. Folders of the test stand for the
snapshots. GNU tar, the program that Incus runs, reads the archives.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import tarfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App
from hagent_app.backup import export as ex
from hagent_app.backup import machines
from hagent_app.backup.__main__ import MISSING_MACHINES
from hagent_app.backup.__main__ import main as backup_main
from hagent_app.backup.control import BackupComponent
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http import HttpServer
from hagent_app.machine import export as archive
from hagent_app.machine import restores
from hagent_app.machine import versions as rules
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.export import ExportError, write_whole
from hagent_app.machine.export_control import ExportControl
from hagent_app.machine.export_process import whole_chunks
from hagent_app.machine.images import Image, Images, metadata_tar
from hagent_app.machine.incus import IMAGE_MARK, IncusClient, IncusError
from hagent_app.machine.lifecycle import MachineError, Machines, machine_name
from hagent_app.machine.states import StateRecords
from hagent_app.machine.versions import (
    PendingRevert,
    VersionError,
    _begin_revert,
)
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.images import TEST_IMAGE
from helpers.no_machines import NO_MACHINES
from helpers.router import make_router
from helpers.wait import wait_until

GIB = 1024**3


# ------------------------------------------------------------- the archive


def _write(root: Path, out: Path, max_bytes: int = GIB) -> int:
    with out.open("wb") as file:
        return write_whole(root, file, max_bytes)


def _unpack(path: Path, into: Path) -> None:
    """As Incus 6.0 unpacks an image. Root has ``-p`` as its default."""
    into.mkdir()
    program = shutil.which("tar")
    assert program is not None
    subprocess.run(  # noqa: S603 - the tar program of the host
        [
            program,
            *("--restrict", "--force-local", "-pC", str(into), "--numeric-owner"),
            *("--xattrs-include=*", "-zxf", str(path)),
        ],
        check=True,
        capture_output=True,
    )


def _tree(root: Path) -> dict[bytes, tuple[Any, ...]]:
    """The facts of each file below ``root``."""
    found: dict[bytes, tuple[Any, ...]] = {}
    top = os.fsencode(root)
    paths = [top]
    for current, dirs, files in os.walk(top):
        paths += [current + b"/" + n for n in dirs + files]
    for path in paths:
        facts = os.lstat(path)
        content: Any = None
        if stat.S_ISLNK(facts.st_mode):
            content = os.readlink(path)  # noqa: PTH115 - a path of bytes
        elif stat.S_ISREG(facts.st_mode) and facts.st_size < GIB:
            content = Path(os.fsdecode(path)).read_bytes()
        found[path.removeprefix(top)] = (
            facts.st_mode,
            facts.st_uid,
            facts.st_gid,
            # GNU tar can write into a folder after it set the time of it.
            0 if stat.S_ISDIR(facts.st_mode) else round(facts.st_mtime, 3),
            facts.st_nlink if stat.S_ISREG(facts.st_mode) else 0,
            facts.st_size if stat.S_ISREG(facts.st_mode) else 0,
            content,
            {
                n: os.getxattr(path, n, follow_symlinks=False)
                for n in os.listxattr(path, follow_symlinks=False)
            },
        )
    return found


def test_the_archive_gives_the_same_file_system_back(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("app token")
    root = tmp_path / "rootfs"
    (root / "etc/deep").mkdir(parents=True)
    (root / "empty").mkdir(mode=0o700)
    root.chmod(0o751)
    program = root / "etc/program"
    program.write_bytes(b"\x7fELF" * 2000)
    program.chmod(0o4755)
    os.setxattr(program, "user.plain", b"text")
    os.setxattr(program, "user.a=b%", b"\xff\0=\n")
    os.setxattr(program, "user.a\tb", b"tab")
    os.setxattr(program, "user.a\nb", b"line")
    os.setxattr(root / "etc", "user.folder", b"1")
    # Read by the user, the group 33 and all others.
    entries = [(1, 6, -1), (2, 4, 33), (4, 4, -1), (16, 4, -1), (32, 4, -1)]
    acl = (2).to_bytes(4, "little") + b"".join(
        kind.to_bytes(2, "little")
        + rights.to_bytes(2, "little")
        + (who % 2**32).to_bytes(4, "little")
        for kind, rights, who in entries
    )
    (root / "etc/acl").write_text("x")
    os.setxattr(root / "etc/acl", "system.posix_acl_access", acl)
    os.link(program, root / "etc/deep/same")
    (root / "leak").symlink_to(tmp_path / "secret")
    (root / "leak-dir").symlink_to(tmp_path)
    Path(os.fsdecode(os.fsencode(root) + b"/bad\xff\n name")).write_text("odd")
    (root / ("long" * 60)).write_text("long name")
    os.mkfifo(root / "pipe")
    os.utime(root / "etc/deep/same", (0, 1_000_000_000))
    before = _tree(root)
    data = _write(root, tmp_path / "a.tar.gz")
    assert data == 8000 + 1 + 3 + 9
    _unpack(tmp_path / "a.tar.gz", tmp_path / "back")
    assert _tree(tmp_path / "back") == before
    assert b"app token" not in (tmp_path / "a.tar.gz").read_bytes()


def test_a_sparse_file_keeps_its_holes(tmp_path: Path) -> None:
    root = tmp_path / "rootfs"
    root.mkdir()
    size = 1024 * GIB + 7
    with (root / "sparse").open("wb") as file:
        file.write(b"head")
        file.seek(GIB)
        file.write(b"x" * 5000)
        file.seek(size - 7)
        file.write(b"theend!")
    os.link(root / "sparse", root / "z-same")
    with (root / "only-hole").open("wb") as file:
        file.truncate(1024 * GIB)
    assert _write(root, tmp_path / "a.tar.gz") < 1024**2
    _unpack(tmp_path / "a.tar.gz", tmp_path / "back")
    back = tmp_path / "back/sparse"
    assert back.stat().st_size == size
    assert back.stat().st_blocks < 4096
    assert back.stat().st_ino == (tmp_path / "back/z-same").stat().st_ino
    with back.open("rb") as file:
        assert file.read(5) == b"head\0"
        file.seek(GIB)
        assert file.read(5001) == b"x" * 5000 + b"\0"
        file.seek(size - 8)
        assert file.read() == b"\0theend!"
    hole = (tmp_path / "back/only-hole").stat()
    assert (hole.st_size, hole.st_blocks) == (1024 * GIB, 0)


def test_the_holes_after_many_parts_are_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "rootfs"
    root.mkdir()
    with (root / "parts").open("wb") as file:
        for n in range(10):
            file.seek(n * 64 * 1024)
            file.write(b"%d" % n)
    monkeypatch.setattr(archive, "MAX_PARTS", 3)
    data = _write(root, tmp_path / "a.tar.gz")
    assert data == 2 * 4096 + 7 * 64 * 1024 + 1
    _unpack(tmp_path / "a.tar.gz", tmp_path / "back")
    assert (tmp_path / "back/parts").read_bytes() == (root / "parts").read_bytes()


def test_the_archive_leaves_out_what_no_machine_can_use(tmp_path: Path) -> None:
    root = tmp_path / "rootfs"
    root.mkdir()
    os.mknod(root / "socket", stat.S_IFSOCK | 0o600)
    (root / "file").write_text("x")
    _write(root, tmp_path / "a.tar.gz")
    with tarfile.open(tmp_path / "a.tar.gz") as tar:
        assert tar.getnames() == [".", "file"]


def test_an_attribute_that_no_archive_can_hold_is_an_error(tmp_path: Path) -> None:
    """GNU tar takes only a name in UTF-8. The error names the file, so a person can
    remove the attribute."""
    root = tmp_path / "rootfs"
    (root / "srv").mkdir(parents=True)
    (root / "srv/file").write_text("x")
    os.setxattr(root / "srv/file", os.fsdecode(b"user.\xff"), b"value")
    with pytest.raises(ExportError, match="srv/file"):
        _write(root, tmp_path / "a.tar.gz")


def test_the_data_of_an_archive_has_a_limit(tmp_path: Path) -> None:
    root = tmp_path / "rootfs"
    root.mkdir()
    for name in "abc":
        (root / name).write_bytes(b"x" * 1000)
    assert _write(root, tmp_path / "a.tar.gz", 3000) == 3000
    with pytest.raises(ExportError) as caught:
        _write(root, tmp_path / "a.tar.gz", 2999)
    assert caught.value.code == "too_large"


async def test_the_process_gives_the_archive_and_its_data(tmp_path: Path) -> None:
    root = tmp_path / "rootfs"
    root.mkdir()
    (root / "file").write_bytes(b"x" * 1000)
    done: dict[str, int] = {}
    raw = b"".join([chunk async for chunk in whole_chunks(root, done)])
    assert done == {"data": 1000}
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        assert tar.getnames() == [".", "file"]
    with pytest.raises(ExportError):
        _ = [c async for c in whole_chunks(tmp_path / "none", {})]


# ------------------------------------------------------- the whole way


@dataclass
class Install:
    """The app parts with the machines of one host."""

    data: Path
    fake: FakeIncus
    machine: MachineComponent
    agents: AgentsComponent
    control: Path

    def name(self, agent_id: str) -> str:
        return machine_name(self.machine._machines().config, agent_id)

    def snaps(self, agent_id: str) -> list[str]:
        return [s["name"] for s in self.fake.snaps.get(self.name(agent_id), [])]

    async def add(self, name: str, *, runs: bool = True) -> str:
        agent = await self.agents.service().create(
            AgentDefinition.from_json(json.dumps(definition(name=name)))
        )
        if runs:
            await self.runs(agent.id)
        return agent.id

    async def runs(self, agent_id: str) -> None:
        name = self.name(agent_id)
        await wait_until(
            lambda: self.fake.instances.get(name, {}).get("status") == "Running"
        )


@asynccontextmanager
async def _install(fake_ha: FakeHA, data: Path) -> AsyncIterator[Install]:
    """The parts of the app that this feature needs, on the data folder ``data``."""
    async with short_dir() as folder, fake_incus(folder) as fake:
        config = Config(
            ha_url=fake_ha.url,
            ha_token=fake_ha.token,
            data_dir=data,
            options={
                "machine": {
                    "incus_socket": fake.socket,
                    "root_dir": str(folder / "m"),
                    "pool_dir": str(data.parent / f"{data.name}-pool"),
                    "origin_host": "127.0.0.1",
                }
            },
        )
        (folder / "m").mkdir()
        http = HttpServer(host="127.0.0.1", port=0)
        agents = AgentsComponent(http.events)
        router = make_router()
        router.agent_events = http.events
        machine = MachineComponent(router.harnesses)
        backup = BackupComponent(folder / "control.sock")
        backup.handlers[machines.COMMAND] = ExportControl(machine.export_parts)
        await asyncio.to_thread(DESCRIPTORS.check, config)
        app = App(config, [backup, agents, machine, router, http])
        # The app does this check in the loop of the fake Incus.
        with patch.object(DESCRIPTORS, "check"):
            await app.start()
        try:
            yield Install(data, fake, machine, agents, folder / "control.sock")
        finally:
            await app.stop()
            await asyncio.to_thread(DESCRIPTORS.check, NO_MACHINES)


def _snapshots(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str, dict[str, str]], None]:
    """Give each new version of a machine the files of the test, as btrfs does."""
    files: dict[str, dict[str, str]] = {}
    machines_ = install.machine._machines()
    real = machines_.snapshot

    async def snapshot(agent_id: str, name: str) -> bool:
        grew = await real(agent_id, name)
        if agent_id in files:
            root = Path(machines_.paths(agent_id).snapshots_dir) / name / "rootfs"
            for path, text in files[agent_id].items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
        return grew

    monkeypatch.setattr(machines_, "snapshot", snapshot)
    return files.__setitem__


@pytest.fixture(autouse=True)
def _space(monkeypatch: pytest.MonkeyPatch) -> None:
    """A small ``/tmp`` of the test host is no fault here."""
    monkeypatch.setattr(machines, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(restores, "KEEP_FREE_BYTES", 0)


async def _cli(
    monkeypatch: pytest.MonkeyPatch, install: Install | None, data: Path, *argv: str
) -> int:
    """The command in its own event loop, as in the container."""
    monkeypatch.setenv("HAGENT_DATA_DIR", str(data))
    if install is not None:
        monkeypatch.setenv("HAGENT_CONTROL_SOCKET", str(install.control))
    return await asyncio.to_thread(backup_main, list(argv))


def _index(file: Path) -> machines.Index:
    with tarfile.open(file) as tar:
        assert tar.getmembers()[-1].name == machines.INDEX
        return machines.read_index(tar)


@dataclass
class Started:
    """What Incus had when the app started a machine for the first time."""

    images: dict[str, tuple[bytes, bytes]]
    base: dict[str, str]
    files: dict[str, list[str]]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Started:
    found = Started({}, {}, {})
    start, send = Machines.start, IncusClient.import_image

    async def first(self: Machines, agent_id: str) -> Any:
        if agent_id not in found.base:
            paths = self.paths(agent_id)
            config = (await self._incus.instance(paths.machine))["config"]
            found.base[agent_id] = config["volatile.base_image"]
        return await start(self, agent_id)

    async def import_image(
        self: IncusClient, metadata: bytes, path: Path, fingerprint: str, *more: Any
    ) -> None:
        await send(self, metadata, path, fingerprint, *more)
        archived = await asyncio.to_thread(path.read_bytes)
        found.images[fingerprint] = (metadata, archived)

    monkeypatch.setattr(Machines, "start", first)
    monkeypatch.setattr(IncusClient, "import_image", import_image)
    return found


def _fingerprint(raw: bytes) -> tuple[str, bytes]:
    metadata = metadata_tar(hashlib.sha256(raw).hexdigest(), restored=True)
    return hashlib.sha256(metadata + raw).hexdigest(), metadata


async def test_an_export_brings_each_machine_to_a_new_host(  # noqa: PLR0915 - one way
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    started: Started,
) -> None:
    file = tmp_path / "out/export.tar.gz"
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        heating, lights = await old.add("Heating"), await old.add("Lights")
        broken = await old.add("Broken")
        fill(heating, {"srv/agent/notes": "the boiler", "etc/hosts": "own"})
        fill(lights, {"srv/agent/notes": "the lamps"})
        # A stopped machine is the same as one that runs. The machine ``Broken``
        # has no files that the app can see. ``New`` has no machine yet: hagent makes
        # none in the maintenance mode.
        await old.machine._machines().stop(lights)
        old.machine.gate.close()
        new = await old.add("New", runs=False)
        versions = old.machine.versions
        assert versions is not None
        kept = [(await versions.save_for_operator(heating, n)).id for n in "abc"]
        status = await _cli(
            monkeypatch, old, old.data, "export", "--machines", "--output", str(file)
        )
        assert status == MISSING_MACHINES
        # The versions of the export are gone, and no other one is.
        assert old.snaps(heating) == kept
        assert old.snaps(lights) == old.snaps(broken) == []
    assert file.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in file.parent.iterdir()] == [file.name]
    index = _index(file)
    assert {m.agent for m in index.machines} == {heating, lights}
    assert all(m.version.startswith("export-") for m in index.machines)
    (failed,) = index.failed
    assert (failed.agent, failed.name) == (broken, "Broken")
    assert "snapshots of the pool" in failed.error
    assert index.none == [machines.Agent(new, "New")]
    assert f"NOT in the export: the machine of Broken ({broken})" in caplog.text

    caplog.clear()
    data = tmp_path / "new"
    status = await _cli(monkeypatch, None, data, "restore", str(file))
    assert status == MISSING_MACHINES
    assert f"the machine of Broken ({broken})" in caplog.text
    waiting = data / machines.RESTORE_DIR
    raw = {a: (waiting / f"{a}.tar.gz").read_bytes() for a in (heating, lights)}
    assert (waiting / f"{heating}.tar.gz").stat().st_mode & 0o777 == 0o600

    # The new host: each machine comes from its archive before its first start.
    started.base.clear()
    async with _install(fake_ha, data) as back:
        for agent in (heating, lights, new):
            await back.runs(agent)
        for agent, archived in raw.items():
            fingerprint, metadata = _fingerprint(archived)
            assert started.base[agent] == fingerprint
            assert started.images[fingerprint] == (metadata, archived)
        # It had no machine, so it gets the published image.
        assert started.base[new] == TEST_IMAGE
        # The export names its machine and does not hold it: a person decides.
        await wait_until(lambda: broken in back.machine._failed)
        assert broken not in started.base
        assert back.name(broken) not in back.fake.instances
        # The archives and the images hold private data.
        await wait_until(
            lambda: [p.name for p in waiting.iterdir()] == [f"{broken}.json"]
        )
        assert set(back.fake.images) == {TEST_IMAGE}
    with tarfile.open(fileobj=io.BytesIO(raw[heating])) as tar:
        notes = tar.extractfile("srv/agent/notes")
        assert notes is not None
        assert notes.read() == b"the boiler"
    # No template: the machine keeps its own /etc/hosts.
    with tarfile.open(fileobj=io.BytesIO(metadata)) as tar:
        text = tar.extractfile("metadata.yaml")
        assert text is not None
        assert "templates" not in json.loads(text.read())


@dataclass
class Exported:
    file: Path
    agent: str


@pytest.fixture
async def exported(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Exported:
    """An export with one machine. The maintenance mode is on: no machine runs, and
    the app still gives its versions."""
    file = tmp_path / "export.tar.gz"
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        agent = await old.add("Heating")
        fill(agent, {"notes": "the boiler"})
        await old.machine._machines().stop(agent)
        old.machine.gate.close()
        arguments = ("export", "--machines", "--output", str(file))
        assert await _cli(monkeypatch, old, old.data, *arguments) == 0
    return Exported(file, agent)


async def test_a_machine_that_fails_never_starts_from_another_image(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    started: Started,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    file = data / machines.RESTORE_DIR / f"{agent}.tar.gz"
    raw = file.read_bytes()
    monkeypatch.setattr(restores, "KEEP_FREE_BYTES", 2**60)
    (tmp_path / "new-pool").mkdir()
    async with _install(fake_ha, data) as back:
        component = back.machine

        async def fails(text: str) -> None:
            with pytest.raises(MachineError, match=text):
                await component._make_run(agent)
            assert back.fake.instances == {}
            assert file.exists()

        await wait_until(lambda: agent in component._failed)
        await fails("the pool has")
        monkeypatch.setattr(restores, "KEEP_FREE_BYTES", 0)
        back.fake.import_error = "no space left on device"
        await fails("no space left on device")
        back.fake.import_error = None
        file.write_bytes(raw[:-1])
        await fails("damaged")
        file.write_bytes(raw)
        # The next start of the agent tries again.
        await component._make_run(agent)
        assert started.base == {agent: _fingerprint(raw)[0]}
        assert not file.exists()


def _spoil(fault: str, file: Path) -> Callable[[], None]:
    """Make the lookup of the archive ``file`` fail. The result repairs it."""
    folder, away = file.parent, file.parent.parent / "away"
    match fault:
        case "no access":
            folder.chmod(0)
            return lambda: folder.chmod(0o700)
        case "a file for the folder":
            folder.rename(away)
            folder.write_text("x")

            def back() -> None:
                folder.unlink()
                away.rename(folder)

            return back
        case _:
            file.rename(away)
            if fault == "a folder":
                file.mkdir()
            elif fault == "a link":
                file.symlink_to("nowhere")

            def put() -> None:
                if fault == "a folder":
                    file.rmdir()
                else:
                    file.unlink(missing_ok=True)
                away.rename(file)

            return put


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read each folder")
@pytest.mark.parametrize(
    "fault", ["missing", "no access", "a folder", "a link", "a file for the folder"]
)
async def test_an_archive_that_the_app_cannot_find_stops_the_start(  # noqa: PLR0913, PLR0917 - fixtures
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    started: Started,
    fault: str,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    file = data / machines.RESTORE_DIR / f"{agent}.tar.gz"
    raw = file.read_bytes()
    repair = _spoil(fault, file)
    try:
        async with _install(fake_ha, data) as back:
            with pytest.raises(MachineError, match="restore_failed"):
                await back.machine._make_run(agent)
            assert back.fake.instances == {}
            repair()
            await back.machine._make_run(agent)
            assert started.base == {agent: _fingerprint(raw)[0]}
    finally:
        if fault == "no access" and file.parent.exists():
            file.parent.chmod(0o700)


@pytest.mark.usefixtures("real_images")
async def test_a_machine_that_the_export_misses_waits_for_a_person(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start gives the reason of the export. After a person removes the file, the
    agent takes its pinned image. An agent from before the image records has none."""
    file, data = tmp_path / "export.tar.gz", tmp_path / "new"
    with patch.object(Images, "of_agent", _published):
        async with _install(fake_ha, tmp_path / "old") as old:
            agent = await old.add("Heating")
            arguments = ("export", "--machines", "--output", str(file))
            status = await _cli(monkeypatch, old, old.data, *arguments)
            assert status == MISSING_MACHINES
    status = await _cli(monkeypatch, None, data, "restore", str(file))
    assert status == MISSING_MACHINES
    async with _install(fake_ha, data) as back:
        with pytest.raises(MachineError, match="snapshots of the pool") as caught:
            await back.machine._make_run(agent)
        note = data / machines.RESTORE_DIR / f"{agent}.json"
        assert str(note) in str(caught.value)
        assert back.fake.instances == {}
        await asyncio.to_thread(note.unlink)
        with pytest.raises(MachineError, match="image_unknown"):
            await back.machine._make_run(agent)
        assert back.fake.instances == {}
        with patch.object(Images, "of_agent", _published):
            await back.machine._make_run(agent)


async def _published(_self: Images, _agent_id: str) -> Image:
    return Image(TEST_IMAGE, 1)


async def test_an_image_from_an_earlier_restore_goes_too(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    started: Started,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    waiting = data / machines.RESTORE_DIR
    fingerprint, _ = _fingerprint((waiting / f"{agent}.tar.gz").read_bytes())
    monkeypatch.setattr(MachineComponent, "converge", _no_converge)
    async with _install(fake_ha, data) as back:
        back.fake.images[fingerprint] = {"properties": {IMAGE_MARK: "true"}}
        restores_ = back.machine.restores
        assert restores_ is not None
        assert await restores_._incus.own_image(fingerprint)
        await back.machine._make_run(agent)
        assert started.base == {agent: fingerprint}
        assert started.images == {}
        assert list(waiting.iterdir()) == []
        assert set(back.fake.images) == {TEST_IMAGE}


async def test_a_restore_goes_on_after_the_app_stopped_in_the_middle(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    started: Started,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    waiting = data / machines.RESTORE_DIR

    async def nothing(*_: Any) -> None:
        """The app stops after the create, before the clean-up."""

    finish = restores.MachineRestores.finish
    monkeypatch.setattr(restores.MachineRestores, "finish", nothing)
    async with _install(fake_ha, data) as back:
        await back.runs(agent)
        # The start of the app can still run: the machine runs before its end. The
        # caller of ``_make_run`` holds this lock. Without it, two clean-ups run at
        # the same time, and the second one can end before the files are gone.
        async with back.machine._agent_lock(agent):
            assert len(list(waiting.iterdir())) == 3
            assert len(back.fake.images) == 2
            monkeypatch.setattr(restores.MachineRestores, "finish", finish)
            await back.machine._make_run(agent)
        assert list(waiting.iterdir()) == []
        assert set(back.fake.images) == {TEST_IMAGE}
        assert len(started.images) == 1


@pytest.mark.usefixtures("started")
async def test_the_next_start_removes_an_image_that_incus_did_not_delete(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    waiting = data / machines.RESTORE_DIR

    async def refuses(*_: Any) -> bool:
        raise IncusError(500, "Incus is busy")

    delete = IncusClient.delete_image
    monkeypatch.setattr(IncusClient, "delete_image", refuses)
    async with _install(fake_ha, data) as back:
        await back.runs(agent)
        async with back.machine._agent_lock(agent):
            # The private files are gone. The ID of the image stays for later.
            assert [file.suffix for file in waiting.iterdir()] == [".image"]
            assert len(back.fake.images) == 2
            monkeypatch.setattr(IncusClient, "delete_image", delete)
            await back.machine._make_run(agent)
        assert list(waiting.iterdir()) == []
        assert set(back.fake.images) == {TEST_IMAGE}


async def test_a_machine_that_exists_stays(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    waiting = data / machines.RESTORE_DIR
    away = tmp_path / "away"
    waiting.rename(away)
    async with _install(fake_ha, data) as back:
        await back.runs(agent)
        away.rename(waiting)
        await back.machine._make_run(agent)
        await back.machine._make_run(agent)
        config = back.fake.instances[back.name(agent)]["config"]
        assert config["volatile.base_image"] == TEST_IMAGE
        assert (waiting / f"{agent}.tar.gz").exists()
        assert caplog.text.count("had a machine before the restore") == 1
        # The files go with the agent.
        await back.agents.service().delete(agent)
        await wait_until(lambda: list(waiting.iterdir()) == [])


async def test_a_machine_that_waits_is_named_in_an_export(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
) -> None:
    """Its files are only in the restore folder, which no export holds."""
    data, again = tmp_path / "new", tmp_path / "again.tar.gz"
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    monkeypatch.setattr(MachineComponent, "converge", _no_converge)
    async with _install(fake_ha, data) as back:
        arguments = ("export", "--machines", "--output", str(again))
        status = await _cli(monkeypatch, back, data, *arguments)
    assert status == MISSING_MACHINES
    (failed,) = _index(again).failed
    assert "waits for its first start" in failed.error
    with tarfile.open(again) as tar:
        assert not any(machines.RESTORE_DIR in name for name in tar.getnames())


async def _no_converge(*_: Any, **__: Any) -> None:
    return


async def test_the_machines_need_the_running_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("HAGENT_CONTROL_SOCKET", str(tmp_path / "none.sock"))
    await (await Database.open(tmp_path / "hagent.db")).close()
    file = tmp_path / "out/export.tar.gz"
    arguments = ("export", "--machines", "--output", str(file))
    assert await _cli(monkeypatch, None, tmp_path, *arguments) == 1
    assert "the app does not run" in caplog.text
    assert not file.parent.exists()


async def test_a_full_disk_fails_the_machines_and_not_the_export(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "export.tar.gz"
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        agent = await old.add("Heating")
        fill(agent, {"notes": "x"})
        monkeypatch.setattr(machines, "KEEP_FREE_BYTES", 2**60)
        arguments = ("export", "--machines", "--output", str(file))
        assert await _cli(monkeypatch, old, old.data, *arguments) == MISSING_MACHINES
        assert old.snaps(agent) == []
    assert "MiB free" in _index(file).failed[0].error
    # The rest of the export is valid.
    result = ex.restore(file, tmp_path / "new")
    assert result.manifest["agents"][0]["id"] == agent
    waiting = tmp_path / "new" / machines.RESTORE_DIR
    assert [p.name for p in waiting.iterdir()] == [f"{agent}.json"]


async def test_the_app_refuses_files_with_the_user_ids_of_the_host(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    async with _install(fake_ha, tmp_path / "old") as old:
        agent = await old.add("Heating")
        config = old.fake.instances[old.name(agent)]["config"]
        config["volatile.last_state.idmap"] = '[{"Hostid": 500000000}]'
        answer = await _order(old, "save", agent)
        assert not answer["ok"]
        assert "user IDs of the host" in answer["error"]
        control = ExportControl(old.machine.export_parts)
        for bad in ("", "[]", "{}", '{"do": "save"}', '{"do": "other", "agent": "x"}'):
            assert not (await control(bad))["ok"]
        assert old.snaps(agent) == []


async def _claim(install: Install) -> dict[str, Any]:
    """What an export says about its database."""
    file = install.data / "hagent.db"
    db = install.machine._db
    assert db is not None
    query = "SELECT value FROM app_info WHERE key = 'installation_id'"
    return {
        "device": file.stat().st_dev,
        "inode": file.stat().st_ino,
        "installation": await db.run(lambda c: c.execute(query).fetchone()[0]),
    }


async def _order(install: Install, do: str, agent: str, **more: str) -> dict[str, Any]:
    """One step of the export of a machine."""
    body = {"do": do, "agent": agent, "app": await _claim(install), **more}
    return await ExportControl(install.machine.export_parts)(json.dumps(body))


async def _save(install: Install, agent: str) -> str:
    answer = await _order(install, "save", agent)
    assert answer["ok"], answer
    return str(answer["version"])


async def test_the_snapshot_of_an_export_is_no_version(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retention does not count it, no list shows it, and a save of the agent and the
    hourly task leave it alone while the export reads it."""
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        agent = await old.add("Heating")
        fill(agent, {"notes": "x"})
        versions = old.machine.versions
        assert versions is not None
        before: list[str] = []
        for keep in (1, 2):
            versions._config = replace(versions._config, versions_operator=keep)
            new = await versions.save_for_operator(agent, "Export")
            own = [*before, new.id]
            temporary = await _save(old, agent)
            await versions.save(agent, "agent")
            await versions.tick([agent])
            assert temporary in old.snaps(agent)
            listed = (await versions.listing(agent)).versions
            assert [v.id for v in reversed(listed) if v.reason == "operator"] == own
            assert temporary not in {v.id for v in listed}
            with pytest.raises(VersionError):
                await versions.delete(agent, temporary)
            for name, good in ((own[0], False), (temporary, True)):
                answer = await _order(old, "delete", agent, version=name)
                assert answer["ok"] is good
            assert temporary not in old.snaps(agent)
            assert set(own) <= set(old.snaps(agent))
            before = own


async def test_the_hourly_task_removes_the_snapshot_of_a_killed_export(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        agent = await old.add("Heating")
        fill(agent, {"notes": "x"})
        versions = old.machine.versions
        assert versions is not None
        own = (await versions.save_for_operator(agent, "mine")).id
        left = await _save(old, agent)
        # One archive can take four hours. The clock of the host has no part in it.
        clock = [0.0]
        monkeypatch.setattr(rules, "_monotonic", lambda: clock[0])
        rules_start = versions._exports[left] = 0.0
        far = datetime.now(UTC) + timedelta(days=300)
        monkeypatch.setattr(versions, "_clock", lambda: far)
        clock[0] = rules_start + 4 * 3600
        await versions.tick([agent])
        assert left in old.snaps(agent)
        # A new app does not know when it began.
        versions._exports.clear()
        await versions.tick([agent])
        clock[0] += 5 * 3600
        await versions.tick([agent])
        assert left in old.snaps(agent)
        clock[0] += 2 * 3600
        await versions.tick([agent])
        assert left not in old.snaps(agent)
        assert own in old.snaps(agent)


async def test_an_export_accounts_for_each_agent_of_its_database(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The app goes on beside the export: it makes one agent before the copy of the
    database, and it deletes one after the copy."""
    file = tmp_path / "export.tar.gz"
    pause, resume = ex._pause, ex._resume
    loop = asyncio.get_running_loop()
    caplog.set_level("INFO")
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        here, gone = await old.add("Here"), await old.add("Gone")
        fill(here, {"notes": "x"})
        fill(gone, {"notes": "x"})
        late: list[str] = []

        async def first(path: Path) -> bool:
            done = asyncio.run_coroutine_threadsafe(old.add("Late"), loop)
            late.append(await asyncio.wrap_future(done))
            fill(late[0], {"notes": "x"})
            return await pause(path)

        async def then(path: Path) -> None:
            await resume(path)
            work = old.agents.service().delete(gone)
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(work, loop))
            name = old.name(gone)
            await wait_until(lambda: name not in old.fake.instances)

        monkeypatch.setattr(ex, "_pause", first)
        monkeypatch.setattr(ex, "_resume", then)
        arguments = ("export", "--machines", "--output", str(file))
        assert await _cli(monkeypatch, old, old.data, *arguments) == MISSING_MACHINES
    index = _index(file)
    assert {m.agent for m in index.machines} == {here, late[0]}
    assert [(f.agent, f.name) for f in index.failed] == [(gone, "Gone")]
    assert index.none == []
    # The result names both.
    assert f"in the export: the machine of Late ({late[0]})" in caplog.text
    assert f"NOT in the export: the machine of Gone ({gone})" in caplog.text


async def test_an_export_takes_no_disk_in_the_middle_of_a_revert(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        agent = await old.add("Heating")
        fill(agent, {"notes": "x"})
        versions = old.machine.versions
        assert versions is not None
        revert = PendingRevert("a", "b", False, "2026-12-30T00:00:00Z", "own")
        await versions._db.run(lambda c: _begin_revert(c, agent, revert))
        answer = await _order(old, "save", agent)
        assert not answer["ok"]
        assert "revert" in answer["error"]
        assert old.snaps(agent) == []


async def test_a_machine_that_incus_lost_is_named(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    async with _install(fake_ha, tmp_path / "old") as old:
        agent = await old.add("Heating")
        marks = "SELECT COUNT(*) FROM machine_state_marks"
        records = old.machine.records
        assert records is not None
        await records.look()
        db = old.machine._db
        assert db is not None
        assert await db.run(lambda c: c.execute(marks).fetchone()[0]) == 1
        del old.fake.instances[old.name(agent)]
        answer = await _order(old, "save", agent)
        assert not answer["ok"]
        assert "Incus does not have it now" in answer["error"]


@pytest.mark.parametrize("arguments", [(), ("--machines",)])
@pytest.mark.parametrize("identity", [(), ("--new-identity",)])
async def test_an_export_refuses_the_app_of_another_data_folder(  # noqa: PLR0913, PLR0917 - fixtures
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    caplog: pytest.LogCaptureFixture,
    arguments: tuple[str, ...],
    identity: tuple[str, ...],
) -> None:
    """Both have the same agents, and the machines are different."""
    new, file = tmp_path / "new", tmp_path / "mixed.tar.gz"
    argv = ("restore", str(exported.file), *identity)
    assert await _cli(monkeypatch, None, new, *argv) == 0
    async with _install(fake_ha, new) as other:
        await other.runs(exported.agent)
        fill = _snapshots(other, monkeypatch)
        fill(exported.agent, {"notes": "of another machine"})
        argv = ("export", *arguments, "--output", str(file))
        assert await _cli(monkeypatch, other, tmp_path / "old", *argv) == 1
        assert "another data folder" in caplog.text
        assert not file.exists()
        assert other.snaps(exported.agent) == []
        # Its own folder is good.
        assert await _cli(monkeypatch, other, new, *argv) == 0


async def test_each_step_of_an_export_names_its_database(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another app can take the socket in the middle of an export."""
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        agent = await old.add("Heating")
        fill(agent, {"notes": "x"})
        good = await _claim(old)
        wrong: tuple[Any, ...] = (
            good | {"inode": good["inode"] + 1},
            good | {"device": good["device"] + 1},
            good | {"installation": "other"},
            {},
            None,
        )
        control = ExportControl(old.machine.export_parts)
        for app in wrong:
            order = {"do": "save", "agent": agent, "app": app}
            assert not (await control(json.dumps(order)))["ok"], app
        assert old.snaps(agent) == []


@pytest.mark.parametrize("trace", ["version", "mark", "start"])
async def test_an_agent_with_a_trace_of_a_machine_is_not_new(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: Started,
    trace: str,
) -> None:
    file, data = tmp_path / "export.tar.gz", tmp_path / "new"
    async with _install(fake_ha, tmp_path / "old") as old:
        agent = await old.add("Heating")
        versions, db = old.machine.versions, old.machine._db
        assert versions is not None
        assert db is not None
        if trace == "version":
            await versions.save_for_operator(agent, "mine")
        kept = {"version": "machine_versions", "mark": "machine_state_marks"}.get(trace)
        if trace == "mark":
            assert old.machine.records is not None
            await old.machine.records.look()
        monkeypatch.setattr(StateRecords, "look", _no_converge)

        def forget(conn: sqlite3.Connection) -> None:
            for table in (
                *("machine_versions", "machine_state_marks", "machine_states"),
                *(["machine_provisioned"] if kept else []),
            ):
                if table != kept:
                    conn.execute(f"DELETE FROM {table}")  # noqa: S608 - a constant

        await db.run(forget)
        old.machine.gate.close()
        del old.fake.instances[old.name(agent)]
        argv = ("export", "--machines", "--output", str(file))
        assert await _cli(monkeypatch, old, old.data, *argv) == MISSING_MACHINES
    assert [f.agent for f in _index(file).failed] == [agent]
    assert await _cli(monkeypatch, None, data, "restore", str(file)) == 3
    started.base.clear()
    async with _install(fake_ha, data) as back:
        with pytest.raises(MachineError, match="restore_failed"):
            await back.machine._make_run(agent)
        assert started.base == {}


async def test_the_restore_also_looks_for_the_traces_of_a_machine(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The export says that the agent is new, and its database says more."""

    def change(name: str, data: bytes) -> bytes | None:
        if name.startswith("machines/"):
            return None
        if name == machines.INDEX:
            new = [{"agent": exported.agent, "name": "Heating"}]
            return json.dumps({"machines": [], "failed": [], "none": new}).encode()
        return data

    odd, data = tmp_path / "odd.tar.gz", tmp_path / "new"
    _changed(exported.file, odd, change)
    status = await _cli(monkeypatch, None, data, "restore", str(odd))
    assert status == MISSING_MACHINES
    assert "NOT in the export: the machine of Heating" in caplog.text
    async with _install(fake_ha, data) as back:
        with pytest.raises(MachineError, match="restore_failed"):
            await back.machine._make_run(exported.agent)
        assert back.fake.instances == {}


async def test_the_database_knows_a_machine_before_its_first_start(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    known: list[int] = []
    start = Machines.start
    async with _install(fake_ha, tmp_path / "old") as old:
        db = old.machine._db
        assert db is not None
        count = "SELECT COUNT(*) FROM machine_provisioned WHERE agent_id = ?"

        async def look(self: Machines, agent_id: str) -> Any:
            known.append(
                await db.run(lambda c: c.execute(count, (agent_id,)).fetchone()[0])
            )
            return await start(self, agent_id)

        monkeypatch.setattr(Machines, "start", look)
        agent = await old.add("Heating")
        assert known[0] == 1
        # The row goes with the agent.
        await old.agents.service().delete(agent)
        assert (await db.run(lambda c: c.execute(count, (agent,)).fetchone()[0])) == 0


async def test_a_snapshot_that_goes_away_gives_no_archive(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive of a folder that somebody deletes can miss files with no error."""
    file, write = tmp_path / "export.tar.gz", machines._write

    async def lose(root: Path, path: Path) -> tuple[str, int, int]:
        made = await write(root, path)
        await asyncio.to_thread(shutil.rmtree, root.parent)
        return made

    monkeypatch.setattr(machines, "_write", lose)
    async with _install(fake_ha, tmp_path / "old") as old:
        fill = _snapshots(old, monkeypatch)
        fill(await old.add("Heating"), {"notes": "x"})
        argv = ("export", "--machines", "--output", str(file))
        assert await _cli(monkeypatch, old, old.data, *argv) == MISSING_MACHINES
    assert "went away" in _index(file).failed[0].error


@pytest.mark.parametrize("kind", ["json", "image"])
@pytest.mark.parametrize("fault", ["a pipe", "a link", "a folder"])
async def test_a_restore_file_of_a_wrong_kind_stops_the_start_at_once(  # noqa: PLR0913, PLR0917 - fixtures
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    started: Started,
    kind: str,
    fault: str,
) -> None:
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    monkeypatch.setattr(MachineComponent, "converge", _no_converge)
    waiting = data / machines.RESTORE_DIR
    fingerprint, _ = _fingerprint((waiting / f"{agent}.tar.gz").read_bytes())
    path, away = waiting / f"{agent}.{kind}", tmp_path / "away"
    if path.exists():
        path.rename(away)
    else:
        away.write_text("of another program")
    before = away.read_text()
    match fault:
        case "a pipe":
            os.mkfifo(path)
        case "a link":
            path.symlink_to(away)
        case _:
            path.mkdir()
    async with _install(fake_ha, data) as back:
        try:
            async with asyncio.timeout(20):
                with pytest.raises(MachineError, match="restore_failed"):
                    await back.machine._make_run(agent)
        finally:
            if fault == "a pipe":
                # Let a reader go that waits.
                with suppress(OSError):
                    os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        assert back.fake.instances == {}
        assert away.read_text() == before
        if fault == "a folder":
            path.rmdir()
        else:
            path.unlink()
        if kind == "json":
            away.rename(path)
        await back.machine._make_run(agent)
        assert started.base == {agent: fingerprint}
        assert list(waiting.iterdir()) == []


async def test_the_archive_stays_until_the_first_good_start(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: Exported,
    started: Started,
) -> None:
    """Incus can show a new machine and take it back when its create fails late."""
    data, agent = tmp_path / "new", exported.agent
    assert await _cli(monkeypatch, None, data, "restore", str(exported.file)) == 0
    monkeypatch.setattr(MachineComponent, "converge", _no_converge)
    waiting = data / machines.RESTORE_DIR
    fingerprint, _ = _fingerprint((waiting / f"{agent}.tar.gz").read_bytes())
    start = Machines.start

    async def busy(*_: Any) -> None:
        raise IncusError(500, "the instance is busy")

    async with _install(fake_ha, data) as back:
        monkeypatch.setattr(Machines, "start", busy)
        for _ in range(2):
            with pytest.raises(IncusError):
                await back.machine._make_run(agent)
        del back.fake.instances[back.name(agent)]
        monkeypatch.setattr(Machines, "start", start)
        await back.machine._make_run(agent)
        assert started.base == {agent: fingerprint}
        assert list(waiting.iterdir()) == []


def _changed(source: Path, target: Path, change: Callable[[str, bytes], Any]) -> None:
    """Copy an export. ``change`` gives the new bytes of a member, or ``None``."""
    with tarfile.open(source) as old, tarfile.open(target, "w:gz") as new:
        for member in old:
            file = old.extractfile(member) if member.isreg() else None
            data = b"" if file is None else change(member.name, file.read())
            if data is None:
                continue
            if file is not None:
                member.size = len(data)
            new.addfile(member, io.BytesIO(data))


@pytest.mark.parametrize(
    "fault",
    [
        *("damaged", "lost", "no index", "bad index", "bad ID"),
        *("unnamed", "twice", "two lists", "unknown agent", "other format"),
        "unnamed archive",
    ],
)
async def test_a_restore_refuses_a_damaged_export(
    tmp_path: Path, exported: Exported, fault: str
) -> None:
    def change(name: str, data: bytes) -> bytes | None:
        if name.startswith("machines/"):
            return {"damaged": data[:-1] + b"x", "lost": None}.get(fault, data)
        if name == ex.MANIFEST and fault == "other format":
            return json.dumps(json.loads(data) | {"format": 1}).encode()
        if name == machines.INDEX:
            agent = exported.agent.encode()
            index = json.loads(data)
            (one,) = index["machines"]
            other = {"agent": "other", "name": "x", "error": "x"}
            changed = {
                "unnamed": {"machines": []},
                "unnamed archive": {
                    "machines": [],
                    "failed": [other | {"agent": exported.agent}],
                },
                "twice": {"machines": [one, one]},
                "two lists": {"none": [{"agent": exported.agent, "name": "x"}]},
                "unknown agent": {"failed": [other]},
            }
            if fault in changed:
                return json.dumps(index | changed[fault]).encode()
            return {
                "no index": None,
                "bad index": b"[]",
                "bad ID": data.replace(agent, b"../../x"),
            }.get(fault, data)
        return data

    bad = tmp_path / "bad.tar.gz"
    _changed(exported.file, bad, change)
    with pytest.raises(ex.ExportError):
        ex.restore(bad, tmp_path / "new")
    assert list((tmp_path / "new").iterdir()) == []
    assert not (tmp_path / "x.tar.gz").exists()


async def test_a_restore_takes_no_machine_from_the_data_folder(
    tmp_path: Path, exported: Exported
) -> None:
    """Only the index names the machines."""
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(exported.file) as old, tarfile.open(bad, "w:gz") as new:
        for member in old:
            new.addfile(member, old.extractfile(member) if member.isreg() else None)
            if member.name == ex.MANIFEST:
                info = tarfile.TarInfo(f"data/{machines.RESTORE_DIR}/other.tar.gz")
                info.size = 1
                new.addfile(info, io.BytesIO(b"x"))
    result = ex.restore(bad, tmp_path / "new")
    assert result.skipped == [f"data/{machines.RESTORE_DIR}/other.tar.gz"]
    found = sorted(p.name for p in (tmp_path / "new" / machines.RESTORE_DIR).iterdir())
    assert found == [f"{exported.agent}.json", f"{exported.agent}.tar.gz"]
