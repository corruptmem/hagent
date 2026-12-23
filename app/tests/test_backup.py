"""The parts of the export (TASK-135, TASK-209.3): the git write gate, the
consistent database copies and the control socket."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from hagent_app.app import App
from hagent_app.backup import control
from hagent_app.backup.control import BackupComponent, send
from hagent_app.backup.gate import GIT_WRITES, PauseTimeoutError, WriteGate
from hagent_app.backup.snapshot import SnapshotError, copy_database, database_files
from hagent_app.config import Config
from helpers.fake_ha import FakeHA
from helpers.jump_clock import jump_clock
from helpers.wait import WAIT_SECONDS


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """A short folder for the control socket: a Unix socket path has at
    most 107 bytes, and the pytest folders can be longer."""
    with tempfile.TemporaryDirectory(prefix="hagent-", dir="/tmp") as path:
        yield Path(path)


def _paused() -> bool:
    return GIT_WRITES.paused


# ------------------------------------------------------------------ gate


async def test_a_pause_waits_for_the_running_write_and_holds_new_ones() -> None:
    gate = WriteGate()
    release = asyncio.Event()
    order: list[str] = []

    async def first() -> None:
        async with gate.write():
            order.append("first runs")
            await release.wait()
        order.append("first ends")

    async def second() -> None:
        async with gate.write():
            order.append("second runs")

    task = asyncio.create_task(first())
    await asyncio.sleep(0)
    pause = asyncio.create_task(gate.pause(3600))
    await asyncio.sleep(0.01)
    assert not pause.done()
    later = asyncio.create_task(second())
    release.set()
    await pause
    order.append("paused")
    await asyncio.sleep(0.01)
    assert order == ["first runs", "first ends", "paused"]
    assert gate.active == 0
    gate.resume()
    await asyncio.gather(task, later)
    assert order[-1] == "second runs"


async def test_a_pause_that_waits_too_long_fails_and_opens_the_gate() -> None:
    gate = WriteGate()
    hold = asyncio.Event()

    async def writer() -> None:
        async with gate.write():
            await hold.wait()

    task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    with pytest.raises(PauseTimeoutError):
        await gate.pause(0.05)
    assert not gate.paused
    hold.set()
    await task


async def test_a_git_write_waits_for_the_pause() -> None:
    ran: list[str] = []

    async def write() -> None:
        async with GIT_WRITES.write():
            ran.append("write")

    await GIT_WRITES.pause(5)
    try:
        task = asyncio.create_task(write())
        await asyncio.sleep(0.05)
        assert ran == []
    finally:
        GIT_WRITES.resume()
    await asyncio.wait_for(task, WAIT_SECONDS)
    assert ran == ["write"]


# ------------------------------------------------------- database copies


def _wal_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES ('committed')")
    return conn


def test_a_copy_holds_only_committed_data_during_a_write(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO t VALUES ('open')")
        target = tmp_path / "copy" / "hagent.db"
        target.parent.mkdir()
        copy_database(database, target)
        conn.execute("COMMIT")
    finally:
        conn.close()
    assert target.stat().st_mode & 0o777 == 0o600
    copy = sqlite3.connect(target)
    try:
        assert copy.execute("SELECT v FROM t").fetchall() == [("committed",)]
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        copy.close()
    # The copy is a single file: no WAL file next to it.
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]


def test_a_failed_copy_keeps_the_old_target(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    database.write_bytes(b"not a database" * 100)
    target = tmp_path / "copy.db"
    target.write_text("old")
    with pytest.raises(SnapshotError):
        copy_database(database, target)
    assert target.read_text() == "old"
    assert not target.with_name("copy.db.tmp").exists()


# --------------------------------------------------- the control socket


def _config(fake_ha: FakeHA, data_dir: Path) -> Config:
    return Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data_dir)


@pytest.fixture
async def running(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> AsyncIterator[tuple[App, BackupComponent, Path]]:
    sock = sock_dir / "run" / "control.sock"
    data = tmp_path / "data"
    component = BackupComponent(sock)
    app = App(_config(fake_ha, data), [component])
    await app.start()
    try:
        yield app, component, sock
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def test_the_socket_pauses_and_resumes_the_git_writes(
    running: tuple[App, BackupComponent, Path],
) -> None:
    _, _, sock = running
    assert oct(sock.stat().st_mode & 0o777) == "0o600"
    assert await send(sock, "pause") == {"ok": True}
    assert _paused()
    assert await send(sock, "resume") == {"ok": True}
    assert not _paused()


async def test_a_pause_fails_when_a_write_does_not_end(
    running: tuple[App, BackupComponent, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, sock = running
    monkeypatch.setattr(control, "PAUSE_WAIT_SECONDS", 0.1)
    hold = asyncio.Event()

    async def writer() -> None:
        async with GIT_WRITES.write():
            await hold.wait()

    task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    try:
        answer = await send(sock, "pause")
        assert answer is not None
        assert answer["ok"] is False
        assert not _paused()
    finally:
        hold.set()
        await task


async def test_a_pause_ends_by_itself(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An export that ends without ``resume`` does not stop the git writes
    for good."""
    sock = sock_dir / "control.sock"
    app = App(
        _config(fake_ha, tmp_path / "data"), [BackupComponent(sock, max_pause=600)]
    )
    await app.start()
    try:
        assert await send(sock, "pause") == {"ok": True}
        assert _paused()
        with jump_clock(monkeypatch):
            await asyncio.sleep(601)
        assert not _paused()
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def test_the_files_of_an_old_ha_backup_change_nothing(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    """The data folder of an updated install can hold the token, the marker
    and a snapshot of the removed HA backup. The start keeps the live
    database and does not pause."""
    data = tmp_path / "data"
    config = _config(fake_ha, data)
    app = App(config, [])
    first = (await app.start()).installation_id
    await app.stop()
    (data / "backup-token").write_text("0" * 32)
    (data / "backup").mkdir()
    (data / "backup" / "hagent.db.snapshot").write_text("old")
    marker = {"time": 0, "token": "1" * 32, "files": {}}
    (data / "backup" / "marker.json").write_text(json.dumps(marker))
    app = App(config, [BackupComponent(sock_dir / "c.sock")])
    try:
        assert (await app.start()).installation_id == first
        assert not _paused()
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def test_the_app_stop_ends_a_pause(
    running: tuple[App, BackupComponent, Path],
) -> None:
    app, _, sock = running
    assert await send(sock, "pause") == {"ok": True}
    await app.stop()
    assert not _paused()
    assert not sock.exists()


async def test_an_unknown_command_is_refused(
    running: tuple[App, BackupComponent, Path],
) -> None:
    _, _, sock = running
    answer = await send(sock, "drop")
    assert answer is not None
    assert answer["ok"] is False


def test_the_database_files_hold_the_scheduler_store(tmp_path: Path) -> None:
    config = Config(
        ha_url="ws://x",
        ha_token="",
        data_dir=tmp_path,
        options={"scheduler": {"job_store": "jobs.sqlite"}},
    )
    assert database_files(config) == [
        tmp_path / "hagent.db",
        tmp_path / "jobs.sqlite",
    ]
