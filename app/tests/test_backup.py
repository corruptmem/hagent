"""Hot backups (TASK-135): the git write gate, the database snapshots, the
restore at start and the backup commands of the Supervisor."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from hagent_app.app import App, AppContext
from hagent_app.backup import control
from hagent_app.backup import snapshot as snap
from hagent_app.backup.__main__ import main as backup_main
from hagent_app.backup.control import BackupComponent, send
from hagent_app.backup.gate import GIT_WRITES, PauseTimeoutError, WriteGate
from hagent_app.backup.snapshot import (
    link_snapshots,
    make_snapshot,
    restore_or_clear,
    snapshot_path,
)
from hagent_app.config import Config
from hagent_app.repos.git import Git, Identity
from helpers.fake_ha import FakeHA

AUTHOR = Identity("agent", "agent@hagent.invalid")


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
    pause = asyncio.create_task(gate.pause(5))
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


async def test_git_writes_wait_for_the_pause_and_reads_do_not(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "tree").mkdir()
    git = Git(tmp_path / "git", tmp_path / "tree", home)
    await git.init()
    (tmp_path / "tree" / "a.txt").write_text("a\n")
    await git.run("add", "a.txt")
    first = await git.commit(AUTHOR, "first")
    await GIT_WRITES.pause(5)
    try:
        commit = asyncio.create_task(
            git.commit_files(AUTHOR, "second", {"a.txt": b"b\n"})
        )
        await asyncio.sleep(0.3)
        assert not commit.done()
        # A read runs during the pause.
        assert await git.head() == first
        assert await git.text("log", "--format=%s") == "first\n"
    finally:
        GIT_WRITES.resume()
    second = await asyncio.wait_for(commit, 10)
    assert second is not None
    assert await git.head() == second


# ------------------------------------------------------------- snapshots


def _wal_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES ('committed')")
    return conn


def test_a_snapshot_holds_only_committed_data_during_a_write(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO t VALUES ('open')")
        target = make_snapshot(database)
        conn.execute("COMMIT")
    finally:
        conn.close()
    assert target == tmp_path / "backup" / "hagent.db.snapshot"
    assert target.stat().st_mode & 0o777 == 0o600
    copy = sqlite3.connect(target)
    try:
        assert copy.execute("SELECT v FROM t").fetchall() == [("committed",)]
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        copy.close()
    # The snapshot is a single file: no WAL file next to it.
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]


def test_a_snapshot_of_a_missing_database_is_none(tmp_path: Path) -> None:
    assert make_snapshot(tmp_path / "scheduler.sqlite") is None


def test_the_start_removes_the_link_of_a_clean_stop(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    assert link_snapshots([database]) == 1
    assert snapshot_path(database).samefile(database)
    assert restore_or_clear([database]) == []
    assert not snapshot_path(database).exists()
    assert database.exists()


def test_a_database_with_wal_data_gets_no_link(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    database.write_bytes(b"x")
    Path(f"{database}-wal").write_bytes(b"pending")
    assert link_snapshots([database]) == 0
    assert not snapshot_path(database).exists()


def test_a_clean_stop_removes_an_older_snapshot_that_it_cannot_link(
    tmp_path: Path,
) -> None:
    """A backup without ``backup_post``, then a clean stop that leaves WAL
    data: the next start keeps the newer database."""
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    make_snapshot(database)
    conn.execute("INSERT INTO t VALUES ('newer')")
    Path(f"{database}-journal").write_bytes(b"pending")
    assert link_snapshots([database]) == 0
    assert not snapshot_path(database).exists()
    Path(f"{database}-journal").unlink()
    assert restore_or_clear([database]) == []
    rows = conn.execute("SELECT v FROM t").fetchall()
    conn.close()
    assert rows == [("committed",), ("newer",)]


def test_the_start_restores_a_snapshot_without_a_database(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    make_snapshot(database)
    database.unlink()
    Path(f"{database}-shm").write_bytes(b"old")
    assert restore_or_clear([database]) == ["hagent.db"]
    assert not snapshot_path(database).exists()
    assert not Path(f"{database}-shm").exists()
    conn = sqlite3.connect(database)
    try:
        assert conn.execute("SELECT v FROM t").fetchall() == [("committed",)]
    finally:
        conn.close()


def test_the_start_prefers_the_snapshot_to_a_restored_live_copy(
    tmp_path: Path,
) -> None:
    """A backup that holds the live file too (the exclude patterns did not
    match): the consistent snapshot wins."""
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    make_snapshot(database)
    conn.execute("INSERT INTO t VALUES ('after the snapshot')")
    conn.close()
    assert restore_or_clear([database]) == ["hagent.db"]
    conn = sqlite3.connect(database)
    try:
        assert conn.execute("SELECT v FROM t").fetchall() == [("committed",)]
    finally:
        conn.close()


# ------------------------------------------------------- app and restore


def _config(fake_ha: FakeHA, data_dir: Path) -> Config:
    return Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data_dir)


async def test_a_backup_of_the_stopped_app_restores(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """A clean stop links the closed database as its snapshot. A restore of
    a backup that holds only the snapshot (the live files are excluded)
    brings the data back."""
    data = tmp_path / "data"
    config = _config(fake_ha, data)
    app = App(config, [])
    first = (await app.start()).installation_id
    await app.stop()
    assert snapshot_path(config.database_path).samefile(config.database_path)
    # The restore: only what the backup holds.
    for name in ("hagent.db", "hagent.db-wal", "hagent.db-shm"):
        (data / name).unlink(missing_ok=True)
    app = App(config, [])
    try:
        assert (await app.start()).installation_id == first
        assert not snapshot_path(config.database_path).exists()
    finally:
        await app.stop()


# --------------------------------------------------- the control socket


@pytest.fixture
async def running(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[App, BackupComponent, Path]]:
    sock = sock_dir / "run" / "control.sock"
    data = tmp_path / "data"
    monkeypatch.setenv(control.SOCKET_ENV, str(sock))
    monkeypatch.setenv("HAGENT_DATA_DIR", str(data))
    monkeypatch.setenv("HAGENT_HA_TOKEN", "unused")
    component = BackupComponent(sock)
    app = App(_config(fake_ha, data), [component])
    await app.start()
    try:
        yield app, component, sock
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def _cli(command: str) -> int:
    # The command runs its own event loop, as in the container.
    return await asyncio.to_thread(backup_main, [command])


async def test_pre_pauses_and_snapshots_and_post_resumes(
    running: tuple[App, BackupComponent, Path],
) -> None:
    app, _, sock = running
    ctx: AppContext | None = app.ctx
    assert ctx is not None
    await ctx.db.run(
        lambda c: c.execute(
            "INSERT INTO app_info (key, value) VALUES ('during', 'backup')"
        )
    )
    assert sock.exists()
    assert oct(sock.stat().st_mode & 0o777) == "0o600"
    assert await _cli("pre") == 0
    assert _paused()
    target = snapshot_path(ctx.config.database_path)
    copy = sqlite3.connect(target)
    try:
        row = copy.execute("SELECT value FROM app_info WHERE key = 'during'")
        assert row.fetchone() == ("backup",)
    finally:
        copy.close()
    # The app goes on to write the database during the backup.
    await ctx.db.run(
        lambda c: c.execute("INSERT INTO app_info (key, value) VALUES ('x', 'y')")
    )
    assert await _cli("post") == 0
    assert not _paused()
    assert not target.exists()


async def test_pre_without_a_running_app_makes_the_snapshot(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv(control.SOCKET_ENV, str(tmp_path / "none.sock"))
    monkeypatch.setenv("HAGENT_DATA_DIR", str(data))
    monkeypatch.setenv("HAGENT_HA_TOKEN", "unused")
    config = _config(fake_ha, data)
    app = App(config, [])
    await app.start()
    await app.stop()
    snapshot_path(config.database_path).unlink()
    assert await _cli("pre") == 0
    assert snapshot_path(config.database_path).exists()
    assert not _paused()
    assert await _cli("post") == 0
    assert not snapshot_path(config.database_path).exists()


async def test_pre_fails_and_resumes_when_a_write_does_not_end(
    running: tuple[App, BackupComponent, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(control, "PAUSE_WAIT_SECONDS", 0.1)
    hold = asyncio.Event()

    async def writer() -> None:
        async with GIT_WRITES.write():
            await hold.wait()

    task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    try:
        assert await _cli("pre") == 1
        assert not _paused()
    finally:
        hold.set()
        await task


async def test_a_pause_ends_by_itself_and_removes_the_snapshots(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    sock = sock_dir / "control.sock"
    data = tmp_path / "data"
    component = BackupComponent(sock, max_pause=0.1)
    config = _config(fake_ha, data)
    app = App(config, [component])
    await app.start()
    try:
        assert await send(sock, "pause") == {"ok": True}
        make_snapshot(config.database_path)
        assert _paused()
        for _ in range(100):
            if not _paused() and not snapshot_path(config.database_path).exists():
                break
            await asyncio.sleep(0.02)
        assert not _paused()
        assert not snapshot_path(config.database_path).exists()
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
    assert snap.database_files(config) == [
        tmp_path / "hagent.db",
        tmp_path / "jobs.sqlite",
    ]
