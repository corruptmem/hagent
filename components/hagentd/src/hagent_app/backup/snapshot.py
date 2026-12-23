"""The consistent copies of the database files (TASK-135).

A copy of a SQLite file that changes during the copy can be inconsistent.
So the export (``hagent_app.backup.export``) copies each **database file**
with the SQLite online backup API: the copy reads one consistent state of
the database while the app goes on to write. The database files are
``hagent.db`` and the job store of the scheduler (``scheduler.sqlite``).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from hagent_app.config import Config

# The files next to a database file that belong to it: the WAL file, the
# shared memory file (WAL mode) and the rollback journal.
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
# The most milliseconds that a snapshot waits for a lock of the app.
BUSY_TIMEOUT_MS = 10_000


class SnapshotError(Exception):
    """A database copy is not complete or not consistent."""


def database_files(config: Config) -> list[Path]:
    """The database files of the app, in the data folder."""
    from hagent_app.scheduler.config import (  # noqa: PLC0415 - import cycle
        SchedulerConfig,
    )

    job_store = config.section("scheduler", SchedulerConfig).job_store
    return [config.database_path, config.data_dir / job_store]


def copy_database(database: Path, target: Path) -> None:
    """Copy ``database`` to ``target`` with the online backup API.

    The copy holds one consistent state of the database, also while the app
    writes. It goes to a temporary file next to ``target`` first, passes
    ``quick_check`` and then replaces ``target`` (mode 0600). The copy is
    one step: a write of the app during a copy in more steps restarts the
    copy. Raise ``SnapshotError``.
    """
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
            msg = f"the copy of {database.name} fails quick_check: {check}"
            raise SnapshotError(msg)
        # The copy becomes the database file of a restore: it is private to
        # the app user, as each file of the app (review-36 M2).
        temp.chmod(0o600)
        _fsync(temp)
        temp.replace(target)
        _fsync(target.parent)
    except sqlite3.Error as err:
        msg = f"the copy of {database.name} failed: {err}"
        raise SnapshotError(msg) from err
    finally:
        temp.unlink(missing_ok=True)


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
