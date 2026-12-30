"""Test of ``end_workers``: a slow host leaves no idle thread behind."""

from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from homeassistant.util.executor import InterruptibleThreadPoolExecutor

from .conftest import end_workers

WORKERS = 8
# HA gives 8 threads 1/8 s each before it interrupts them.
SLOW_SECONDS = 0.5


class SlowQueue(queue.SimpleQueue[Any]):
    """The queue of an executor. The first thread that gets the end mark has
    no CPU for some time, as on a busy host."""

    def __init__(self) -> None:
        self.slow = True

    def get(self, block: bool = True, timeout: float | None = None) -> Any:
        item = super().get(block, timeout)
        if item is None and self.slow:
            self.slow = False
            end = time.monotonic() + SLOW_SECONDS
            while time.monotonic() < end:
                time.sleep(0.01)
        return item


def _idle_workers() -> ThreadPoolExecutor:
    """An executor of HA with threads that have no work."""
    executor = InterruptibleThreadPoolExecutor(WORKERS)
    executor._work_queue = SlowQueue()
    together = threading.Barrier(WORKERS)
    for job in [executor.submit(together.wait) for _ in range(WORKERS)]:
        job.result()
    return executor


def test_a_slow_thread_does_not_leave_the_others_behind() -> None:
    executor = _idle_workers()
    end_workers(executor)
    executor.shutdown()
    assert [t.name for t in executor._threads if t.is_alive()] == []


def test_a_thread_with_work_stays_for_the_check_of_the_framework() -> None:
    executor = InterruptibleThreadPoolExecutor(1)
    release = threading.Event()
    executor.submit(release.wait)
    end_workers(executor, timeout=0.05)
    [thread] = executor._threads
    assert thread.is_alive()
    release.set()
    thread.join(10)
