"""Thread CPU time between event loop turns and inside SQLite jobs.

This excludes waits, including time blocked on another thread's GIL.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from hagent_app.storage.database import Database


@dataclass
class Cpu:
    loop: float = 0
    database: float = 0
    total_db: float = 0


@contextmanager
def measure() -> Iterator[Cpu]:
    """Sample once a millisecond. Include the first and last partial intervals."""
    loop = asyncio.get_running_loop()
    cpu = Cpu()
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
