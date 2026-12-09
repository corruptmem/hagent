"""The database snapshots of a hot backup (TASK-135).

The Supervisor makes a hot backup: it copies ``/data`` while the app runs.
A copy of a SQLite file that changes during the copy can be inconsistent
(a **torn copy**). So the backup also holds a consistent copy of each
database. Terms:

- **Database file**: a SQLite file of the app: ``hagent.db`` and the job
  store of the scheduler (``scheduler.sqlite``). The backup holds each
  database file and its WAL file. A backup of a stopped app needs them:
  the closed files are consistent, also after a crash (SQLite recovers the
  WAL at the next open).
- **Snapshot**: a consistent copy of one database file in
  ``/data/backup``, named ``<file>.snapshot``. The SQLite online backup
  API makes it: the copy reads one consistent state of the database while
  the app goes on to write. A snapshot is always a new file that replaces
  the old one (no hard link, no write in place). So a copy of the folder
  reads the old snapshot or the new one, and each is consistent.
- **Marker**: ``/data/backup/marker.json``. ``backup_pre`` writes it before
  the snapshots: the time of the backup, the instance token, and the
  device and inode of each database file.
- **Instance token**: a random value in ``/data/backup-token``. The backup
  leaves this one file out (``backup_exclude``). A restore removes
  ``/data`` and writes the backup into it, so after a restore the token is
  missing, and each database file has a new inode.

Life of a snapshot:

1. ``backup_pre`` (``python -m hagent_app.backup pre``) writes the marker,
   then makes the snapshots. The Supervisor then copies ``/data``.
2. ``backup_post`` removes the snapshots and the marker.
3. When the marker exists at an app stop (a clean stop, or the s6
   ``finish`` script after an exit with an error), the app makes each
   snapshot again from the closed database (``refresh_snapshots``). A later
   backup of the stopped app then holds no snapshot that is older than the
   live file.
4. At start (``prepare_start``), a snapshot with a marker is a **restore**
   when the token is missing or different, or when the inode of a
   database file is not the inode in the marker. The start then moves each
   snapshot into the place of its database file: the live file of a hot
   backup can be a torn copy. In all other cases the start keeps the live
   database file: the app stopped or crashed during or after a backup.
   It never puts an older snapshot over a newer live database file.
"""

from __future__ import annotations

import contextlib
import enum
import json
import logging
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from hagent_app.config import Config

_LOG = logging.getLogger(__name__)

SNAPSHOT_DIR = "backup"
SNAPSHOT_SUFFIX = ".snapshot"
MARKER_FILE = "marker.json"
# The instance token. ``config.yaml`` leaves it out of each backup.
TOKEN_FILE = "backup-token"  # noqa: S105 - a file name, not a secret
# The files next to a database file that belong to it: the WAL file, the
# shared memory file (WAL mode) and the rollback journal.
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
# The most milliseconds that a snapshot waits for a lock of the app.
BUSY_TIMEOUT_MS = 10_000
# A start removes the snapshots and the marker of a backup that started
# this many seconds ago or earlier. No copy of ``/data`` takes this long.
SNAPSHOT_KEEP_SECONDS = 6 * 3600.0
# The pages of one step of a snapshot with a deadline.
_STEP_PAGES = 4096


class SnapshotError(Exception):
    """A snapshot is not complete or not consistent."""


@dataclass(frozen=True)
class Marker:
    """The marker of a backup: see the module documentation."""

    time: float
    token: str
    # The device and inode of each database file, by file name.
    files: dict[str, tuple[int, int]] = field(default_factory=dict)

    def age(self, now: float | None = None) -> float:
        """The seconds since ``backup_pre`` wrote the marker."""
        return (time.time() if now is None else now) - self.time


class Start(enum.Enum):
    """The result of ``prepare_start``."""

    # No snapshot: the start uses the live files.
    NONE = "none"
    # A restore: the start moved the snapshots into place.
    RESTORED = "restored"
    # A backup ran when the app stopped: the start keeps the live files and
    # the snapshots (a copy of ``/data`` can still run).
    BACKUP = "backup"


def database_files(config: Config) -> list[Path]:
    """The database files of the app, in the data folder."""
    from hagent_app.scheduler.config import (  # noqa: PLC0415 - import cycle
        SchedulerConfig,
    )

    job_store = config.section("scheduler", SchedulerConfig).job_store
    return [config.database_path, config.data_dir / job_store]


def snapshot_path(database: Path) -> Path:
    """The snapshot of ``database``."""
    return database.parent / SNAPSHOT_DIR / (database.name + SNAPSHOT_SUFFIX)


def marker_path(data_dir: Path) -> Path:
    """The marker of a backup."""
    return data_dir / SNAPSHOT_DIR / MARKER_FILE


def token_path(data_dir: Path) -> Path:
    """The instance token. The backup leaves it out."""
    return data_dir / TOKEN_FILE


def read_marker(data_dir: Path) -> Marker | None:
    """The marker, or ``None`` if it is missing or not valid."""
    try:
        raw = json.loads(marker_path(data_dir).read_text())
        files = {
            str(name): (int(ids[0]), int(ids[1]))
            for name, ids in dict(raw.get("files", {})).items()
        }
        return Marker(float(raw["time"]), str(raw["token"]), files)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, IndexError) as err:
        _LOG.warning("the backup marker is not valid: %s", err)
        return None


def _read_token(data_dir: Path) -> str | None:
    try:
        return token_path(data_dir).read_text().strip() or None
    except FileNotFoundError:
        return None


def ensure_token(data_dir: Path) -> str:
    """Return the instance token. Make it if it is missing."""
    token = _read_token(data_dir)
    if token is None:
        token = secrets.token_hex(16)
        _write_atomic(token_path(data_dir), token)
    return token


def _new_token(data_dir: Path) -> str:
    token = secrets.token_hex(16)
    _write_atomic(token_path(data_dir), token)
    return token


def begin_backup(data_dir: Path, databases: list[Path]) -> Marker:
    """Write the marker of a backup (``backup_pre``, before the snapshots)."""
    files: dict[str, tuple[int, int]] = {}
    for database in databases:
        with contextlib.suppress(FileNotFoundError):
            stat = database.stat()
            files[database.name] = (stat.st_dev, stat.st_ino)
    marker = Marker(time.time(), ensure_token(data_dir), files)
    body = {"time": marker.time, "token": marker.token, "files": marker.files}
    _write_atomic(marker_path(data_dir), json.dumps(body))
    return marker


def end_backup(data_dir: Path, databases: list[Path]) -> Marker | None:
    """Remove the snapshots, then the marker (``backup_post``, or a failed
    ``backup_pre``). Return the marker that it removed."""
    marker = read_marker(data_dir)
    remove_snapshots(databases)
    marker_path(data_dir).unlink(missing_ok=True)
    return marker


def make_snapshot(database: Path, deadline: float | None = None) -> Path | None:
    """Copy ``database`` to its snapshot with the online backup API.

    The copy holds one consistent state of the database, also while the app
    writes. It goes to a temporary file first, passes ``quick_check`` and
    then replaces the snapshot. Return the snapshot, or ``None`` if the
    database does not exist. Raise ``SnapshotError``.

    Without ``deadline``, the copy is one step: a write of the app during a
    copy in more steps restarts the copy. With ``deadline`` (a
    ``time.monotonic`` value, for a closed database only), the copy runs
    in steps and stops with ``SnapshotError`` at the deadline. The old
    snapshot then stays.
    """
    if not database.exists():
        return None
    target = snapshot_path(database)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    copy_database(database, target, deadline)
    return target


def copy_database(database: Path, target: Path, deadline: float | None = None) -> None:
    """Copy ``database`` to ``target`` with the online backup API.

    The snapshots and the export (``hagent_app.backup.export``) use it. The
    copy goes to a temporary file next to ``target`` first, passes
    ``quick_check`` and then replaces ``target`` (mode 0600). See
    ``make_snapshot`` for ``deadline``. Raise ``SnapshotError``.
    """
    temp = target.with_name(target.name + ".tmp")
    temp.unlink(missing_ok=True)

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if deadline is not None and time.monotonic() > deadline:
            msg = f"the snapshot of {database.name} did not end in time"
            raise SnapshotError(msg)

    try:
        source = sqlite3.connect(database)
        try:
            source.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            copy = sqlite3.connect(temp)
            try:
                if deadline is None:
                    source.backup(copy)
                else:
                    source.backup(copy, pages=_STEP_PAGES, progress=progress)
                copy.execute("PRAGMA journal_mode = DELETE")
                check = copy.execute("PRAGMA quick_check").fetchone()[0]
            finally:
                copy.close()
        finally:
            source.close()
        if check != "ok":
            msg = f"the snapshot of {database.name} fails quick_check: {check}"
            raise SnapshotError(msg)
        # A snapshot can become the database file of a restore: it is
        # private to the app user, as each file of the app (review-36 M2).
        temp.chmod(0o600)
        _fsync(temp)
        temp.replace(target)
        _fsync(target.parent)
    except sqlite3.Error as err:
        msg = f"the snapshot of {database.name} failed: {err}"
        raise SnapshotError(msg) from err
    finally:
        temp.unlink(missing_ok=True)


def remove_snapshots(databases: list[Path]) -> int:
    """Remove the snapshot of each database. Return the count."""
    removed = 0
    for database in databases:
        target = snapshot_path(database)
        # A copy that a timeout ended can leave its temporary file.
        target.with_name(target.name + ".tmp").unlink(missing_ok=True)
        if target.exists():
            target.unlink()
            removed += 1
    return removed


def refresh_snapshots(
    data_dir: Path, databases: list[Path], deadline: float | None = None
) -> int:
    """Make each snapshot again from the closed database (an app stop).

    Only when the marker exists: a backup ran or runs. The new snapshots
    hold each write up to the stop, so a later backup of the stopped app
    does not bring back an older state. A failure keeps the old snapshot
    and logs it. ``deadline`` is a ``time.monotonic`` value. Return the
    count of new snapshots.
    """
    if read_marker(data_dir) is None:
        return 0
    made = 0
    for database in databases:
        try:
            if make_snapshot(database, deadline) is not None:
                made += 1
        except (SnapshotError, OSError) as err:
            _LOG.warning(
                "cannot renew the backup snapshot of %s; the old one stays: %s",
                database.name,
                err,
            )
    return made


def prepare_start(
    data_dir: Path, databases: list[Path], now: float | None = None
) -> Start:
    """Prepare the database files at app start, before the first open.

    See the module documentation. Return what the start found.
    """
    for database in databases:
        # A copy that a timeout ended can leave its temporary file.
        temp = snapshot_path(database)
        temp.with_name(temp.name + ".tmp").unlink(missing_ok=True)
    snapshots = [d for d in databases if snapshot_path(d).exists()]
    marker = read_marker(data_dir)
    if not snapshots:
        if marker is not None:
            marker_path(data_dir).unlink(missing_ok=True)
        ensure_token(data_dir)
        return Start.NONE
    if marker is None:
        # Not a backup of this version: a snapshot without its marker. Use
        # it only where no database file exists.
        restored = False
        for database in snapshots:
            if database.exists():
                _LOG.warning(
                    "%s has a backup snapshot without a marker; the app keeps "
                    "the live file and removes the snapshot",
                    database.name,
                )
                snapshot_path(database).unlink()
            else:
                _restore_one(database)
                restored = True
        ensure_token(data_dir)
        return Start.RESTORED if restored else Start.NONE
    if _is_restore(data_dir, marker, databases):
        for database in snapshots:
            _restore_one(database)
        marker_path(data_dir).unlink(missing_ok=True)
        _new_token(data_dir)
        return Start.RESTORED
    if marker.age(now) >= SNAPSHOT_KEEP_SECONDS:
        end_backup(data_dir, databases)
        _LOG.info("removed the snapshots of an old backup")
        return Start.NONE
    _LOG.warning(
        "a backup started %.0f s ago and did not end before the app stopped; "
        "the app keeps its live database and the snapshots",
        marker.age(now),
    )
    return Start.BACKUP


def _is_restore(data_dir: Path, marker: Marker, databases: list[Path]) -> bool:
    if _read_token(data_dir) != marker.token:
        return True
    for database in databases:
        ids = marker.files.get(database.name)
        if ids is None:
            continue
        try:
            stat = database.stat()
        except FileNotFoundError:
            return True
        # Only the inode: the device number of the data disk can change at a
        # reboot (probe order, NVMe minor numbers), which is no restore. The
        # token covers a restore to another file system.
        if stat.st_ino != ids[1]:
            return True
    return False


def _restore_one(database: Path) -> None:
    for suffix in SIDE_SUFFIXES:
        Path(f"{database}{suffix}").unlink(missing_ok=True)
    snapshot_path(database).replace(database)
    _LOG.warning("restored %s from its backup snapshot", database.name)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(text)
        temp.chmod(0o600)
        _fsync(temp)
        temp.replace(path)
        _fsync(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
