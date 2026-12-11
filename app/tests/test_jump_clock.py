"""Tests of the jump clock of the test suite (``helpers/jump_clock.py``)."""

from __future__ import annotations

import asyncio
import time

import pytest
from helpers.jump_clock import jump_clock

_REAL = time.monotonic


async def test_a_wait_takes_no_real_time(monkeypatch: pytest.MonkeyPatch) -> None:
    real = _REAL()
    with jump_clock(monkeypatch):
        start = asyncio.get_running_loop().time()
        await asyncio.sleep(600)
        assert asyncio.get_running_loop().time() - start >= 600
    assert _REAL() - real < 60
    assert time.monotonic is _REAL


async def test_timers_keep_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[int] = []

    async def wait(seconds: int) -> None:
        await asyncio.sleep(seconds)
        order.append(seconds)

    with jump_clock(monkeypatch):
        await asyncio.gather(wait(30), wait(10), wait(20))
    assert order == [10, 20, 30]


async def test_a_thread_at_work_stops_the_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The limit is 1 s and the thread needs 0.1 s: the limit does not end
    before the thread, as a jump would do."""
    with jump_clock(monkeypatch):
        async with asyncio.timeout(1):
            await asyncio.to_thread(time.sleep, 0.1)
