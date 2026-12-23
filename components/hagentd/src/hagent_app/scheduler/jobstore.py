"""The job store of the scheduler: in memory, with write-behind (TASK-188).

Terms:

- **Job store**: the APScheduler object that keeps the jobs. APScheduler
  calls it synchronously, on the event loop.
- **Write-behind**: the job store changes its jobs in memory at once. One
  writer thread writes each change to the SQLite file later. The event loop
  never waits for a SQLite commit.
- **Dirty map**: the changes that the writer thread did not write yet. It
  holds one entry for each job ID: the last row of the job, or ``None`` for
  a removal. A slow disk thus cannot make it grow without limit.

The file has the table and the row format of the APScheduler
``SQLAlchemyJobStore`` (table ``apscheduler_jobs``: ID, next run time as a
UTC timestamp, pickled job state). An install that used that store keeps
its jobs and their next run times.

A crash loses the changes in the dirty map. The writer thread writes them
some milliseconds after the change, so a crash can repeat at most the last
run of a job at the next start (the missed-run policy then applies to it).
"""

from __future__ import annotations

import contextlib
import logging
import pickle
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apscheduler.job import Job
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.util import datetime_to_utc_timestamp

if TYPE_CHECKING:
    from apscheduler.schedulers.base import BaseScheduler

_LOG = logging.getLogger(__name__)

TABLE = "apscheduler_jobs"
# A write that takes longer than this gets a warning (diagnostics).
SLOW_WRITE_SECONDS = 1.0
# The wait before the writer tries a failed write again. A new change does
# not end the wait, so a permanent failure retries at this rate at most.
RETRY_SECONDS = 1.0
# During a streak of failed writes, the writer logs the traceback of the
# first failure, then one warning at most each period.
FAILURE_LOG_SECONDS = 300.0

# One row: the next run time (a UTC timestamp, or None for a paused job)
# and the pickled job state. None in the dirty map is a removal.
type Row = tuple[float | None, bytes]
type Batch = dict[str, Row | None]

_SCHEMA = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} ("
    "id VARCHAR(191) NOT NULL, next_run_time FLOAT, "
    "job_state BLOB NOT NULL, PRIMARY KEY (id))",
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_next_run_time ON {TABLE} (next_run_time)",
)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    for statement in _SCHEMA:
        conn.execute(statement)
    conn.commit()
    return conn


def load_rows(path: Path) -> list[tuple[str, bytes]]:
    """Read the stored jobs (ID and pickled state) of the file at ``path``.

    It makes the file and the table if they are missing. It does blocking
    I/O: call it in a thread.
    """
    conn = _connect(path)
    try:
        cursor = conn.execute(
            f"SELECT id, job_state FROM {TABLE} ORDER BY next_run_time"  # noqa: S608
        )
        return [(str(row[0]), bytes(row[1])) for row in cursor]
    finally:
        conn.close()


def write_batch(conn: sqlite3.Connection, batch: Batch) -> None:
    """Write one batch of the dirty map in one transaction."""
    with conn:
        for job_id, row in batch.items():
            if row is None:
                conn.execute(f"DELETE FROM {TABLE} WHERE id = ?", (job_id,))  # noqa: S608
            else:
                conn.execute(
                    f"INSERT OR REPLACE INTO {TABLE} "  # noqa: S608
                    "(id, next_run_time, job_state) VALUES (?, ?, ?)",
                    (job_id, row[0], row[1]),
                )


class _Writer:
    """The writer thread and its dirty map."""

    def __init__(
        self,
        path: Path,
        write: Callable[[sqlite3.Connection, Batch], None] | None,
    ) -> None:
        self._path = path
        self._write = write
        self._dirty: Batch = {}
        self._cond = threading.Condition()
        self._busy = False
        self._closed = False
        # The count of failed writes in a row, and the time of the last log
        # of the streak. Only the writer thread uses them.
        self._streak = 0
        self._last_log = 0.0
        self._thread = threading.Thread(
            target=self._run, name="scheduler-job-store", daemon=True
        )
        self._thread.start()

    def put(self, job_id: str, row: Row | None) -> None:
        with self._cond:
            self._dirty[job_id] = row
            self._cond.notify_all()

    def pending(self) -> int:
        with self._cond:
            return len(self._dirty) + (1 if self._busy else 0)

    def flush(self, timeout: float | None = None) -> bool:
        """Wait until the writer wrote all changes. Blocks: call it in a thread."""
        with self._cond:
            return self._cond.wait_for(
                lambda: not self._dirty and not self._busy, timeout
            )

    def close(self, timeout: float | None = None) -> bool:
        """Write the last changes and stop the thread. Blocks: call it in a
        thread. Return False if the thread did not stop in time."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _take(self) -> Batch | None:
        with self._cond:
            self._cond.wait_for(lambda: self._dirty or self._closed)
            if not self._dirty:
                return None
            batch, self._dirty = self._dirty, {}
            self._busy = True
            return batch

    def _done(self, failed: Batch | None) -> None:
        with self._cond:
            if failed:
                # A newer change of the same job replaces the failed one.
                self._dirty = {**failed, **self._dirty}
            self._busy = False
            self._cond.notify_all()

    def _failed(self, batch: Batch, exc: Exception) -> None:
        """Log a failed write: the traceback for the first failure of a
        streak, then one short warning at most each FAILURE_LOG_SECONDS."""
        self._streak += 1
        now = time.monotonic()
        if self._streak == 1:
            self._last_log = now
            _LOG.error(
                "scheduler job store: the write of %d jobs failed",
                len(batch),
                exc_info=exc,
            )
        elif now - self._last_log >= FAILURE_LOG_SECONDS:
            self._last_log = now
            _LOG.warning(
                "scheduler job store: the write still fails (%d failures in a row): %s",
                self._streak,
                exc,
            )

    def _written(self) -> None:
        if self._streak > 1:
            _LOG.info(
                "scheduler job store: the write works again after %d failures",
                self._streak,
            )
        self._streak = 0

    def _retry_wait(self) -> bool:
        """Wait RETRY_SECONDS after a failed write. Only the close ends the
        wait early, not a new change. Return True if the store closed."""
        with self._cond:
            if not self._cond.wait_for(lambda: self._closed, RETRY_SECONDS):
                return False
            _LOG.warning(
                "scheduler job store: closed after a failed write; "
                "%d changes are not written",
                len(self._dirty),
            )
            return True

    def _run(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            while (batch := self._take()) is not None:
                failed: Batch | None = None
                started = time.monotonic()
                try:
                    if conn is None:
                        conn = _connect(self._path)
                    # The module function by default, so that a test can
                    # replace it (a slow commit).
                    (self._write or write_batch)(conn, batch)
                except Exception as exc:
                    failed = batch
                    self._failed(batch, exc)
                    # A new connection at the next try: the failure can come
                    # from a broken connection.
                    if conn is not None:
                        with contextlib.suppress(Exception):
                            conn.close()
                        conn = None
                else:
                    self._written()
                elapsed = time.monotonic() - started
                if elapsed >= SLOW_WRITE_SECONDS:
                    _LOG.warning(
                        "scheduler job store: a SQLite write of %d jobs took "
                        "%.1f s (writer thread, not the event loop)",
                        len(batch),
                        elapsed,
                    )
                self._done(failed)
                if failed and self._retry_wait():
                    return
        finally:
            if conn is not None:
                conn.close()


class WriteBehindJobStore(MemoryJobStore):  # type: ignore[misc]
    """A ``MemoryJobStore`` that writes its changes to SQLite in a thread.

    Make it with the rows of ``load_rows`` (read in a thread). APScheduler
    calls each method on the event loop; no method does file I/O. Call
    ``close`` (in a thread) after the scheduler shuts down.
    """

    def __init__(
        self,
        path: Path,
        rows: list[tuple[str, bytes]],
        *,
        write: Callable[[sqlite3.Connection, Batch], None] | None = None,
    ) -> None:
        super().__init__()
        self._rows = rows
        self._writer = _Writer(path, write)

    # APScheduler interface ---------------------------------------------

    def start(self, scheduler: BaseScheduler, alias: str) -> None:
        super().start(scheduler, alias)
        rows, self._rows = self._rows, []
        for job_id, state in rows:
            try:
                job = self._restore(state)
            except Exception:
                _LOG.exception('scheduler job store: cannot restore job "%s"', job_id)
                self._writer.put(job_id, None)
                continue
            super().add_job(job)

    def add_job(self, job: Job) -> None:
        # The row first: a job that cannot be pickled is refused as a whole
        # (as SQLAlchemyJobStore does), not kept in memory only.
        row = _row(job)
        super().add_job(job)
        self._writer.put(job.id, row)

    def update_job(self, job: Job) -> None:
        row = _row(job)
        super().update_job(job)
        self._writer.put(job.id, row)

    def remove_job(self, job_id: str) -> None:
        super().remove_job(job_id)
        self._writer.put(job_id, None)

    def remove_all_jobs(self) -> None:
        ids = [job.id for job in self.get_all_jobs()]
        super().remove_all_jobs()
        for job_id in ids:
            self._writer.put(job_id, None)

    def shutdown(self) -> None:
        # MemoryJobStore.shutdown removes all jobs. Here that would remove
        # them from the file too, so the shutdown keeps them.
        return

    # Own interface -----------------------------------------------------

    def pending(self) -> int:
        """The count of changes that the writer did not write yet."""
        return self._writer.pending()

    def flush(self, timeout: float | None = None) -> bool:
        """Wait for the writer. Blocks: call it in a thread."""
        return self._writer.flush(timeout)

    def close(self, timeout: float | None = None) -> bool:
        """Write the last changes and stop the writer. Blocks: call it in a
        thread."""
        return self._writer.close(timeout)

    def _restore(self, state: bytes) -> Job:
        # As SQLAlchemyJobStore._reconstitute_job: the job state is a pickle
        # that this app wrote into its own data folder.
        job_state: dict[str, Any] = pickle.loads(state)  # noqa: S301
        job_state["jobstore"] = self
        job = Job.__new__(Job)
        job.__setstate__(job_state)
        job._scheduler = self._scheduler
        job._jobstore_alias = self._alias
        return job


def _row(job: Job) -> Row:
    # Pickle on the event loop: the scheduler changes the Job object after
    # the call, so the writer thread must not read it. The state is small.
    return (
        datetime_to_utc_timestamp(job.next_run_time),
        pickle.dumps(job.__getstate__(), pickle.HIGHEST_PROTOCOL),
    )
