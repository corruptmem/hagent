"""The work of a database read, as a count.

SQLite runs a statement as a program of small steps. The count of the steps is
the same on each machine and under each load. So a test of the cost of a read
compares this count with a limit, and not a time.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable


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
