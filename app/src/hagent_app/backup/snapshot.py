"""The database snapshots of a hot backup (TASK-135).

The Supervisor makes a hot backup: it copies ``/data`` while the app runs.
A copy of a SQLite file that changes during the copy can be inconsistent.
So the backup holds no live database file. It holds a **snapshot** of each
database instead. Terms:

- **Database file**: a SQLite file of the app: ``hagent.db`` and the job
  store of the scheduler (``scheduler.sqlite``). ``config.yaml`` excludes
  each database file and its WAL, shared-memory and journal files from the
  backup (``backup_exclude``).
- **Snapshot**: a consistent copy of one database file in
  ``/data/backup``, named ``<file>.snapshot``. The SQLite online backup
  API makes it: the copy reads one consistent state of the database while
  the app goes on to write.

Life of a snapshot:

1. ``backup_pre`` (``python -m hagent_app.backup pre``) makes the
   snapshots. The Supervisor then copies ``/data``.
2. ``backup_post`` removes them.
3. A clean app stop links each closed database file as its snapshot (a hard
   link: no copy). A backup of a stopped app then also holds each database.
4. An app start removes a snapshot that is a link to its database file.
   Each other snapshot comes from a restore of a backup: the start moves it
   into the place of the database file (``restore_or_clear``).
5. If ``backup_post`` does not run, the app removes the snapshots when it
   ends the pause by itself (``hagent_app.backup.control``).
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from pathlib import Path

from hagent_app.config import Config

_LOG = logging.getLogger(__name__)

SNAPSHOT_DIR = "backup"
SNAPSHOT_SUFFIX = ".snapshot"
# The files next to a database file that belong to it: the WAL file, the
# shared memory file (WAL mode) and the rollback journal.
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
# The most milliseconds that a snapshot waits for a lock of the app.
BUSY_TIMEOUT_MS = 10_000


class SnapshotError(Exception):
    """A snapshot is not complete or not consistent."""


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


def make_snapshot(database: Path) -> Path | None:
    """Copy ``database`` to its snapshot with the online backup API.

    The copy holds one consistent state of the database, also while the app
    writes. It goes to a temporary file first, passes ``quick_check`` and
    then replaces the snapshot. Return the snapshot, or ``None`` if the
    database does not exist. Raise ``SnapshotError``.
    """
    if not database.exists():
        return None
    target = snapshot_path(database)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.unlink(missing_ok=True)
    try:
        source = sqlite3.connect(database)
        try:
            source.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            copy = sqlite3.connect(temp)
            try:
                source.backup(copy)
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
    return target


def remove_snapshots(databases: list[Path]) -> int:
    """Remove the snapshot of each database. Return the count."""
    removed = 0
    for database in databases:
        target = snapshot_path(database)
        if target.exists():
            target.unlink()
            removed += 1
    return removed


def link_snapshots(databases: list[Path]) -> int:
    """Link each closed database file as its snapshot (a clean app stop).

    The app calls it after it closed each database. It first removes each
    older snapshot. A database file with a side file that is not empty (a
    WAL or journal that SQLite still needs) gets no link. Return the count
    of links.
    """
    linked = 0
    for database in databases:
        target = snapshot_path(database)
        # An older snapshot (a backup without ``backup_post``) must not stay:
        # the next start would put it in the place of the newer database.
        target.unlink(missing_ok=True)
        if not database.exists() or _has_side_data(database):
            continue
        target.parent.mkdir(mode=0o700, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        try:
            temp.unlink(missing_ok=True)
            os.link(database, temp)
            temp.replace(target)
        except OSError:
            _LOG.warning("cannot link %s for a backup", database.name, exc_info=True)
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)
            continue
        linked += 1
    return linked


def restore_or_clear(databases: list[Path]) -> list[str]:
    """Prepare the database files at app start, before the first open.

    - A snapshot that is a hard link to its database file comes from a
      clean stop: the start removes the link before the app writes.
    - A snapshot without a database file comes from a restore: the start
      moves it into the place of the database file.
    - A snapshot next to a different database file is the consistent copy
      of a backup. It comes from a restore of a backup that holds the live
      file too (the ``backup_exclude`` patterns did not match), or from an
      app crash between ``backup_pre`` and ``backup_post``. The start
      replaces the database file with the snapshot. After a crash, the
      writes of the backup time are lost; the log says so.

    Return the names of the restored database files.
    """
    restored: list[str] = []
    for database in databases:
        target = snapshot_path(database)
        if not target.exists():
            continue
        if database.exists() and database.samefile(target):
            target.unlink()
            continue
        if database.exists():
            _LOG.warning(
                "%s has a backup snapshot: a restore, or an app stop during a "
                "backup. The app uses the snapshot; the writes after it are lost",
                database.name,
            )
        for suffix in SIDE_SUFFIXES:
            Path(f"{database}{suffix}").unlink(missing_ok=True)
        target.replace(database)
        restored.append(database.name)
        _LOG.warning("restored %s from its backup snapshot", database.name)
    return restored


def _has_side_data(database: Path) -> bool:
    for suffix in ("-wal", "-journal"):
        side = Path(f"{database}{suffix}")
        if side.exists() and side.stat().st_size > 0:
            return True
    return False


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
