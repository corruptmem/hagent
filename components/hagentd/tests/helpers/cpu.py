"""Thread CPU time between event loop turns and inside SQLite jobs.

This excludes waits, including time blocked on another thread's GIL.

The same work takes more CPU time on a busy machine, because other programs use
the caches and the second half of each core. So ``measure`` also takes the time
of a fixed work before and after the block. ``Cpu.scale`` tells how much slower
the machine was. Take some samples, and compare ``cpu.loop / cpu.scale`` of the
``best`` with a limit.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from hagent_app.storage.database import Database

# The time of ``_reference`` on the machine for which the limits are.
REFERENCE_SECONDS = 0.005
# Texts only: many small objects would start the garbage collector, and its time
# depends on the other tests in the process.
_TEXT = json.dumps([f"entity_{n}" for n in range(5000)])


@dataclass
class Cpu:
    loop: float = 0
    database: float = 0
    total_db: float = 0
    reference: float = 0

    @property
    def scale(self) -> float:
        """At least 1, so a fast machine has the same limits."""
        return max(1.0, self.reference / REFERENCE_SECONDS)


def best(samples: Sequence[Cpu]) -> Cpu:
    """The lowest of each value. Also of the reference: one slow reference must not
    raise the limit for the samples."""
    return Cpu(
        loop=min(s.loop for s in samples),
        database=min(s.database for s in samples),
        total_db=min(s.total_db for s in samples),
        reference=min(s.reference for s in samples),
    )


def _reference() -> float:
    """The time of a fixed work of the same kind as a request."""
    start = time.thread_time()
    for _ in range(4):
        names = json.loads(_TEXT)
        json.dumps([n for n in names if not n.endswith("7")])
    return time.thread_time() - start


@contextmanager
def measure() -> Iterator[Cpu]:
    """Sample once a millisecond. Include the first and last partial intervals."""
    loop = asyncio.get_running_loop()
    cpu = Cpu(reference=_reference())
    last = time.thread_time()
    original = Database.run
    timer: asyncio.TimerHandle

    async def run[R](db: Database, fn: Callable[[sqlite3.Connection], R]) -> R:
        def timed(conn: sqlite3.Connection) -> R:
            start = time.thread_time()
            try:
                return fn(conn)
            finally:
                elapsed = time.thread_time() - start
                cpu.database = max(cpu.database, elapsed)
                cpu.total_db += elapsed

        return await original(db, timed)

    def sample() -> None:
        nonlocal last, timer
        now = time.thread_time()
        cpu.loop = max(cpu.loop, now - last)
        last = now
        timer = loop.call_later(0.001, sample)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Database, "run", run)
        timer = loop.call_later(0.001, sample)
        try:
            yield cpu
        finally:
            timer.cancel()
            cpu.loop = max(cpu.loop, time.thread_time() - last)
            cpu.reference = min(cpu.reference, _reference())
