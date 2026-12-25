"""Tests of the jump clock of the test suite (``helpers/jump_clock.py``)."""

from __future__ import annotations

import asyncio
import socket
import threading
import time

import pytest
from helpers import jump_clock as module
from helpers.jump_clock import jump_clock

_REAL = time.monotonic


async def test_a_wait_takes_no_real_time(monkeypatch: pytest.MonkeyPatch) -> None:
    real = _REAL()
    with jump_clock(monkeypatch):
        start = asyncio.get_running_loop().time()
        await asyncio.sleep(600)
        # The difference of two floats can be a little below 600.
        assert asyncio.get_running_loop().time() - start > 599.999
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
    assert jumped() > 599.999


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


async def test_the_clock_waits_for_data_on_its_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kernel brings the data late: a limit does not end before it."""
    ours, theirs = socket.socketpair()
    reader, writer = await asyncio.open_connection(sock=ours)
    late = _REAL() + 0.3
    way = frozenset({("a", "b", "01", "00000005")})
    monkeypatch.setattr(
        module, "_on_the_way", lambda _: way if _REAL() < late else frozenset()
    )
    sender = threading.Timer(0.2, theirs.sendall, [b"hello"])
    with jump_clock(monkeypatch):
        sender.start()
        async with asyncio.timeout(5):
            assert await reader.readexactly(5) == b"hello"
    sender.join()
    writer.close()
    theirs.close()


async def test_data_that_nobody_reads_does_not_stop_the_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other side does not read, so the limit still ends the wait."""
    held: list[asyncio.StreamWriter] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)
        writer.transport.pause_reading()  # type: ignore[attr-defined]

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    _, writer = await asyncio.open_connection("127.0.0.1", port)
    with jump_clock(monkeypatch), pytest.raises(TimeoutError):
        async with asyncio.timeout(600):
            writer.write(bytes(32 * 1024 * 1024))
            await writer.drain()
    loop = asyncio.get_running_loop()
    assert not module._on_the_way(loop._selector)  # type: ignore[attr-defined]
    writer.transport.abort()
    for other in held:
        other.transport.abort()
    server.close()


async def test_data_that_never_arrives_does_not_stop_the_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    way = frozenset({("a", "b", "01", "00000005")})
    monkeypatch.setattr(module, "_on_the_way", lambda _: way)
    monkeypatch.setattr(module, "STUCK_SECONDS", 0.1)
    with jump_clock(monkeypatch), pytest.raises(TimeoutError):
        async with asyncio.timeout(600):
            await asyncio.Event().wait()
