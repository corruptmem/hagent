"""Hot backups (TASK-135): the git write gate, the database snapshots, the
restore at start and the backup commands of the Supervisor."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from hagent_app.app import App, AppContext
from hagent_app.backup import __main__ as backup_cli
from hagent_app.backup import control
from hagent_app.backup import snapshot as snap
from hagent_app.backup.__main__ import main as backup_main
from hagent_app.backup.control import BackupComponent, send
from hagent_app.backup.gate import GIT_WRITES, PauseTimeoutError, WriteGate
from hagent_app.backup.snapshot import (
    SNAPSHOT_KEEP_SECONDS,
    TOKEN_FILE,
    SnapshotError,
    Start,
    begin_backup,
    end_backup,
    ensure_token,
    make_snapshot,
    prepare_start,
    read_marker,
    refresh_snapshots,
    snapshot_path,
    token_path,
)
from hagent_app.config import Config
from hagent_app.repos.git import Git, Identity
from helpers.fake_ha import FakeHA
from helpers.jump_clock import jump_clock
from helpers.wait import WAIT_SECONDS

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
    second = await asyncio.wait_for(commit, WAIT_SECONDS)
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


def _rows(database: Path) -> list[str]:
    conn = sqlite3.connect(database)
    try:
        return [r[0] for r in conn.execute("SELECT v FROM t ORDER BY rowid")]
    finally:
        conn.close()


def _pre(data: Path, databases: list[Path]) -> None:
    """What ``backup_pre`` does to the files: the marker, then the
    snapshots."""
    begin_backup(data, databases)
    for database in databases:
        make_snapshot(database)


def _restore(data: Path, backup: Path) -> None:
    """A Supervisor restore: remove the data folder, then copy the backup
    into it (new files, so new inodes). The backup has no instance token."""
    shutil.rmtree(data)
    shutil.copytree(backup, data)


def _backup(data: Path, backup: Path) -> None:
    """A Supervisor backup: copy the data folder without the excluded
    instance token."""
    shutil.copytree(data, backup, ignore=shutil.ignore_patterns(TOKEN_FILE))


def test_a_start_without_a_snapshot_keeps_the_live_file_and_makes_a_token(
    tmp_path: Path,
) -> None:
    """The first start after the upgrade: no token, no snapshot."""
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    assert prepare_start(tmp_path, [database]) is Start.NONE
    assert _rows(database) == ["committed"]
    assert token_path(tmp_path).exists()


def test_a_crash_during_a_backup_keeps_the_newer_live_database(
    tmp_path: Path,
) -> None:
    """``backup_pre``, more writes, then a crash and a start before
    ``backup_post``: the start keeps the live file and the snapshot."""
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    ensure_token(tmp_path)
    _pre(tmp_path, [database])
    conn.execute("INSERT INTO t VALUES ('after the snapshot')")
    conn.close()
    assert prepare_start(tmp_path, [database]) is Start.BACKUP
    assert _rows(database) == ["committed", "after the snapshot"]
    # The copy of the data folder can still run: the snapshot stays.
    assert _rows(snapshot_path(database)) == ["committed"]
    assert read_marker(tmp_path) is not None


def test_a_new_device_number_after_a_reboot_is_no_restore(tmp_path: Path) -> None:
    """Re-review R1: a reboot can give the data disk another device number.
    With the same token and inode the start keeps the live database."""
    import json  # noqa: PLC0415

    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    ensure_token(tmp_path)
    _pre(tmp_path, [database])
    conn.execute("INSERT INTO t VALUES ('after the snapshot')")
    conn.close()
    path = snap.marker_path(tmp_path)
    body = json.loads(path.read_text())
    body["files"] = {k: [v[0] + 1, v[1]] for k, v in body["files"].items()}
    path.write_text(json.dumps(body))
    assert prepare_start(tmp_path, [database]) is Start.BACKUP
    assert _rows(database) == ["committed", "after the snapshot"]


def test_a_start_removes_a_left_temporary_snapshot(tmp_path: Path) -> None:
    """Re-review R2: a copy that a timeout ended leaves a temporary file."""
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    temp = snapshot_path(database)
    temp.parent.mkdir(parents=True, exist_ok=True)
    left = temp.with_name(temp.name + ".tmp")
    left.write_bytes(b"partial")
    prepare_start(tmp_path, [database])
    assert not left.exists()


def test_a_crash_during_a_backup_without_a_token_at_pre(tmp_path: Path) -> None:
    """``backup_pre`` makes the token when it is missing."""
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    _pre(tmp_path, [database])
    assert prepare_start(tmp_path, [database]) is Start.BACKUP


def test_a_restore_of_a_hot_backup_uses_the_snapshot(tmp_path: Path) -> None:
    """The backup holds the live file (a torn copy, here newer data that is
    not in the snapshot) and the snapshot. The restore uses the snapshot."""
    data, backup = tmp_path / "data", tmp_path / "backup"
    data.mkdir()
    database = data / "hagent.db"
    conn = _wal_db(database)
    ensure_token(data)
    _pre(data, [database])
    conn.execute("INSERT INTO t VALUES ('during the copy')")
    _backup(data, backup)
    conn.close()
    _restore(data, backup)
    assert prepare_start(data, [database]) is Start.RESTORED
    assert _rows(database) == ["committed"]
    assert read_marker(data) is None
    assert not snapshot_path(database).exists()
    assert not Path(f"{database}-wal").exists()
    assert token_path(data).exists()
    # The next start is a normal start.
    assert prepare_start(data, [database]) is Start.NONE


def test_a_restore_with_the_same_inode_but_no_token_is_a_restore(
    tmp_path: Path,
) -> None:
    """A file system can give a new file the inode of a removed file. The
    missing token still shows the restore."""
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    _pre(tmp_path, [database])
    conn.execute("INSERT INTO t VALUES ('torn')")
    conn.close()
    token_path(tmp_path).unlink()
    assert prepare_start(tmp_path, [database]) is Start.RESTORED
    assert _rows(database) == ["committed"]


def test_a_restore_with_the_token_but_a_new_inode_is_a_restore(
    tmp_path: Path,
) -> None:
    """If the exclude pattern of the token did not match, the new inode of
    the restored file still shows the restore."""
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    _pre(tmp_path, [database])
    conn.execute("INSERT INTO t VALUES ('torn')")
    conn.close()
    copy = tmp_path / "copy.db"
    shutil.copyfile(database, copy)
    copy.replace(database)
    assert prepare_start(tmp_path, [database]) is Start.RESTORED
    assert _rows(database) == ["committed"]


def test_a_restore_of_a_backup_of_the_stopped_app_uses_the_live_file(
    tmp_path: Path,
) -> None:
    """No ``backup_pre``, no snapshot: the closed live file (with its WAL
    file after a crash) is the database."""
    data, backup = tmp_path / "data", tmp_path / "backup"
    data.mkdir()
    database = data / "hagent.db"
    conn = _wal_db(database)
    ensure_token(data)
    conn.execute("INSERT INTO t VALUES ('in the wal')")
    # A crash: the WAL file stays. The copy holds it.
    _backup(data, backup)
    conn.close()
    _restore(data, backup)
    assert Path(f"{database}-wal").exists()
    assert prepare_start(data, [database]) is Start.NONE
    assert _rows(database) == ["committed", "in the wal"]


def test_a_stop_after_a_crashed_backup_renews_the_snapshot(tmp_path: Path) -> None:
    """A crash during a backup, the app stays down, a later backup of the
    stopped app, then a restore: the renewed snapshot holds each write."""
    data, backup = tmp_path / "data", tmp_path / "backup"
    data.mkdir()
    database = data / "hagent.db"
    conn = _wal_db(database)
    ensure_token(data)
    _pre(data, [database])
    conn.execute("INSERT INTO t VALUES ('after the snapshot')")
    conn.close()
    # The s6 finish script (``python -m hagent_app.backup stopped``).
    assert refresh_snapshots(data, [database], time.monotonic() + 10) == 1
    _backup(data, backup)
    _restore(data, backup)
    assert prepare_start(data, [database]) is Start.RESTORED
    assert _rows(database) == ["committed", "after the snapshot"]


def test_no_marker_means_no_renewal(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    assert refresh_snapshots(tmp_path, [database]) == 0
    assert not snapshot_path(database).exists()


def test_a_renewal_replaces_the_file_and_an_open_reader_keeps_the_old_one(
    tmp_path: Path,
) -> None:
    """A copy of the folder that reads the snapshot during a renewal reads
    one consistent file: the old one."""
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    _pre(tmp_path, [database])
    target = snapshot_path(database)
    before = target.read_bytes()
    with target.open("rb") as reader:
        conn.execute("INSERT INTO t VALUES ('newer')")
        conn.close()
        assert refresh_snapshots(tmp_path, [database]) == 1
        assert reader.read() == before
    assert _rows(target) == ["committed", "newer"]


def test_a_snapshot_with_a_deadline_stops_and_keeps_the_old_one(
    tmp_path: Path,
) -> None:
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    conn.executemany("INSERT INTO t VALUES (?)", [("x" * 1000,)] * 20_000)
    conn.close()
    old = make_snapshot(database)
    assert old is not None
    before = old.read_bytes()
    with pytest.raises(SnapshotError, match="did not end in time"):
        make_snapshot(database, deadline=time.monotonic() - 1)
    assert old.read_bytes() == before
    assert not old.with_name(old.name + ".tmp").exists()


def test_a_start_removes_the_snapshots_of_an_old_backup(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    _pre(tmp_path, [database])
    later = time.time() + SNAPSHOT_KEEP_SECONDS + 1
    assert prepare_start(tmp_path, [database], now=later) is Start.NONE
    assert not snapshot_path(database).exists()
    assert read_marker(tmp_path) is None
    assert token_path(tmp_path).exists()


def test_a_snapshot_without_a_marker_never_replaces_a_live_file(
    tmp_path: Path,
) -> None:
    database = tmp_path / "hagent.db"
    conn = _wal_db(database)
    make_snapshot(database)
    conn.execute("INSERT INTO t VALUES ('newer')")
    conn.close()
    assert prepare_start(tmp_path, [database]) is Start.NONE
    assert _rows(database) == ["committed", "newer"]
    assert not snapshot_path(database).exists()


def test_a_snapshot_without_a_marker_and_without_a_live_file_is_used(
    tmp_path: Path,
) -> None:
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    make_snapshot(database)
    database.unlink()
    Path(f"{database}-shm").write_bytes(b"old")
    assert prepare_start(tmp_path, [database]) is Start.RESTORED
    assert _rows(database) == ["committed"]
    assert not Path(f"{database}-shm").exists()


def test_the_snapshot_removal_keeps_the_token(tmp_path: Path) -> None:
    database = tmp_path / "hagent.db"
    _wal_db(database).close()
    _pre(tmp_path, [database])
    token = token_path(tmp_path).read_text()
    assert end_backup(tmp_path, [database]) is not None
    assert not snapshot_path(database).exists()
    assert read_marker(tmp_path) is None
    assert token_path(tmp_path).read_text() == token


# ------------------------------------------------------- app and restore


def _config(fake_ha: FakeHA, data_dir: Path) -> Config:
    return Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data_dir)


async def test_a_restore_of_a_hot_backup_of_the_app(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The full app: a backup with a snapshot, a write after it, and a
    restore. The app starts with the data of the snapshot, and with no
    pause of the git writes."""
    data, backup = tmp_path / "data", tmp_path / "backup"
    config = _config(fake_ha, data)
    app = App(config, [])
    first = (await app.start()).installation_id
    ctx = app.ctx
    assert ctx is not None
    databases = snap.database_files(config)
    await asyncio.to_thread(_pre, data, databases)
    await ctx.db.run(
        lambda c: c.execute("INSERT INTO app_info (key, value) VALUES ('late', '1')")
    )
    await asyncio.to_thread(_backup, data, backup)
    await app.stop()
    _restore(data, backup)
    app = App(config, [BackupComponent(tmp_path / "none" / "c.sock")])
    try:
        ctx = await app.start()
        assert ctx.installation_id == first
        late = await ctx.db.run(
            lambda c: c.execute("SELECT 1 FROM app_info WHERE key = 'late'").fetchone()
        )
        assert late is None
        assert not _paused()
        assert read_marker(data) is None
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def test_a_restart_during_a_backup_keeps_the_pause(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    """A clean stop and a start during a backup: the app keeps its data,
    renews the snapshot at the stop, and starts with the git writes
    paused until ``resume``."""
    data = tmp_path / "data"
    config = _config(fake_ha, data)
    sock = sock_dir / "control.sock"
    app = App(config, [BackupComponent(sock)])
    ctx = await app.start()
    databases = snap.database_files(config)
    assert await send(sock, "pause") == {"ok": True}
    await asyncio.to_thread(_pre, data, databases)
    await ctx.db.run(
        lambda c: c.execute("INSERT INTO app_info (key, value) VALUES ('late', '1')")
    )
    await app.stop()
    app = App(config, [BackupComponent(sock)])
    try:
        ctx = await app.start()
        assert _paused()
        late = await ctx.db.run(
            lambda c: c.execute("SELECT 1 FROM app_info WHERE key = 'late'").fetchone()
        )
        assert late is not None
        copy = sqlite3.connect(snapshot_path(config.database_path))
        try:
            row = copy.execute("SELECT 1 FROM app_info WHERE key = 'late'")
            assert row.fetchone() == (1,)
        finally:
            copy.close()
        assert await send(sock, "resume") == {"ok": True}
        assert not _paused()
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def test_a_start_after_the_pause_time_does_not_pause(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    config = _config(fake_ha, data)
    app = App(config, [])
    await app.start()
    await app.stop()
    await asyncio.to_thread(_pre, data, snap.database_files(config))
    app = App(config, [BackupComponent(sock_dir / "c.sock", max_pause=0.0)])
    try:
        await app.start()
        assert not _paused()
        assert snapshot_path(config.database_path).exists()
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def test_a_marker_from_the_future_pauses_at_most_max_pause(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review R3: a clock that went back gives a negative marker age.
    The pause still ends after ``max_pause``."""
    import json  # noqa: PLC0415

    data = tmp_path / "data"
    config = _config(fake_ha, data)
    app = App(config, [])
    await app.start()
    await app.stop()
    await asyncio.to_thread(_pre, data, snap.database_files(config))
    path = snap.marker_path(data)
    body = json.loads(path.read_text())
    body["time"] = time.time() + 3600
    path.write_text(json.dumps(body))
    app = App(config, [BackupComponent(sock_dir / "c.sock", max_pause=600)])
    try:
        await app.start()
        assert _paused()
        with jump_clock(monkeypatch):
            await asyncio.sleep(601)
        assert not _paused()
    finally:
        await app.stop()
        GIT_WRITES.resume()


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
    assert read_marker(ctx.config.data_dir) is None


async def test_pre_without_a_running_app_makes_the_snapshot(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv(control.SOCKET_ENV, str(sock_dir / "none.sock"))
    monkeypatch.setenv("HAGENT_DATA_DIR", str(data))
    monkeypatch.setenv("HAGENT_HA_TOKEN", "unused")
    config = _config(fake_ha, data)
    app = App(config, [])
    await app.start()
    await app.stop()
    assert not snapshot_path(config.database_path).exists()
    assert await _cli("pre") == 0
    assert snapshot_path(config.database_path).exists()
    assert read_marker(data) is not None
    assert not _paused()
    assert await _cli("post") == 0
    assert not snapshot_path(config.database_path).exists()
    assert read_marker(data) is None


async def test_the_stopped_command_renews_the_snapshots(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The s6 finish script after an exit with an error."""
    data = tmp_path / "data"
    monkeypatch.setenv("HAGENT_DATA_DIR", str(data))
    monkeypatch.setenv("HAGENT_HA_TOKEN", "unused")
    config = _config(fake_ha, data)
    app = App(config, [])
    await app.start()
    await app.stop()
    # No backup: nothing to do.
    assert await _cli("stopped") == 0
    assert not snapshot_path(config.database_path).exists()
    await asyncio.to_thread(_pre, data, snap.database_files(config))
    conn = sqlite3.connect(config.database_path)
    with conn:
        conn.execute("INSERT INTO app_info (key, value) VALUES ('late', '1')")
    conn.close()
    assert await _cli("stopped") == 0
    copy = sqlite3.connect(snapshot_path(config.database_path))
    try:
        row = copy.execute("SELECT 1 FROM app_info WHERE key = 'late'")
        assert row.fetchone() == (1,)
    finally:
        copy.close()


async def test_pre_fails_removes_the_marker_and_resumes(
    running: tuple[App, BackupComponent, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _, _ = running

    def broken(database: Path, deadline: float | None = None) -> Path | None:
        msg = "disk full"
        raise SnapshotError(msg)

    monkeypatch.setattr(backup_cli, "make_snapshot", broken)
    assert await _cli("pre") == 1
    assert not _paused()
    assert read_marker(app.config.data_dir) is None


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


async def test_a_pause_ends_by_itself_and_keeps_the_snapshots(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The expiry resumes the git writes. A slow copy can still read the
    snapshots, so they stay."""
    sock = sock_dir / "control.sock"
    data = tmp_path / "data"
    component = BackupComponent(sock, max_pause=600)
    config = _config(fake_ha, data)
    app = App(config, [component])
    await app.start()
    try:
        assert await send(sock, "pause") == {"ok": True}
        _pre(data, snap.database_files(config))
        assert _paused()
        with jump_clock(monkeypatch):
            await asyncio.sleep(601)
        assert not _paused()
        assert snapshot_path(config.database_path).exists()
        assert read_marker(data) is not None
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
