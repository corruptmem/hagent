"""Tests of the jump clock of the test suite (``helpers/jump_clock.py``)."""

from __future__ import annotations

import asyncio
import threading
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


async def test_the_clock_stands_still_while_the_host_is_slow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The host gives the process no CPU for longer than the limit: a wait
    inside the limit does not end by it."""
    with jump_clock(monkeypatch):
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(0.1):
            loop.call_soon(time.sleep, 0.3)
            await asyncio.sleep(0.05)
        async with asyncio.timeout(0.1):
            time.sleep(0.3)  # noqa: ASYNC251 - stops the loop, as a slow host does
            await asyncio.sleep(0.05)


async def test_a_limit_still_ends_a_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    with jump_clock(monkeypatch) as jumped, pytest.raises(TimeoutError):
        async with asyncio.timeout(600):
            await asyncio.Event().wait()
    assert jumped() >= 600


async def test_a_limit_ends_a_wait_for_a_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    with jump_clock(monkeypatch):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.1):
                await asyncio.to_thread(release.wait, 60)
        release.set()


async def test_the_clock_goes_on_for_a_thread_that_reads_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def spin() -> None:
        end = time.monotonic() + 0.05
        while time.monotonic() < end:
            time.sleep(0.001)

    with jump_clock(monkeypatch):
        await asyncio.to_thread(spin)
