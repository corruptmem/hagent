"""The work of a database read, as a count.

SQLite runs a statement as a program of small steps. The count of the steps is
the same on each machine and under each load. So a test of the cost of a read
compares this count with a limit, and not a time.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from hagent_app.storage.database import Database


def count_steps[T](conn: sqlite3.Connection, read: Callable[[], T]) -> tuple[T, int]:
    """The result of ``read``, and the count of the SQLite steps of all its
    statements on ``conn``."""
    steps = 0

    def step() -> int:
        nonlocal steps
        steps += 1
        return 0

    conn.set_progress_handler(step, 1)
    try:
        found = read()
    finally:
        conn.set_progress_handler(None, 1)
    return found, steps


@contextmanager
def count_jobs() -> Iterator[list[int]]:
    """The count of the SQLite steps of each job on the thread of a database.
    One job holds the database for all agents."""
    jobs: list[int] = []
    original = Database.run

    async def run[R](db: Database, fn: Callable[[sqlite3.Connection], R]) -> R:
        def counted(conn: sqlite3.Connection) -> R:
            found, steps = count_steps(conn, lambda: fn(conn))
            jobs.append(steps)
            return found

        return await original(db, counted)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Database, "run", run)
        yield jobs
