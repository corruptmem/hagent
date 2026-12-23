"""A clock that jumps over the waits of the event loop (TASK-236).

Some tests prove a limit in seconds: a read timeout, or a request that is
longer than one. With the real clock, such a test waits for the limit. A
shorter limit saves time, but it then fires too early on a busy host.

``jump_clock`` keeps the limits and skips the waits. When the loop has
nothing to do until its next timer, the clock jumps to that timer. The
clock never jumps while a thread of the app works for the loop, while a
socket has data, or while data is on its way between two sockets. On a busy
host, the kernel can need more than 20 ms to bring data to a socket on
127.0.0.1.

The clock stands still while the loop works, and while the host gives the
process no CPU. So the work of the test takes no time on this clock: only a
wait ends a limit. While the loop waits for a thread, the clock goes on, at
most as fast as the real one.

Use it only when each party of the test runs in the event loop or in a
thread that the loop waits for. The clock knows nothing about another
process.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

# The loop is idle when this time brings no event. A long jump can end a limit
# by itself, so it has a larger margin.
IDLE_SECONDS = 0.002
LONG_JUMP_SECONDS = 1.0
LONG_IDLE_SECONDS = 0.02
# Data that is on its way for this long does not arrive: the other side does
# not read.
STUCK_SECONDS = 2.0

# The table of the IPv4 sockets of the kernel, and the states in which a
# connection opens or closes: SYN_SENT, SYN_RECV, FIN_WAIT1, CLOSING, LAST_ACK.
_TCP_TABLE = Path("/proc/net/tcp")
_MOVING_STATES = frozenset({"02", "03", "04", "0B", "09"})


def _address(name: tuple[str, int]) -> str:
    """The address as the table of the kernel writes it."""
    host = int.from_bytes(socket.inet_aton(name[0]), sys.byteorder)
    return f"{host:08X}:{name[1]:04X}"


def _on_the_way(selector: Any) -> frozenset[tuple[str, ...]]:
    """The connections of the loop with data that the other side does not
    have yet. The table also has a socket that the process closed after its
    last write. It is empty on a host without this table."""
    ours = set()
    for key in list(selector.get_map().values()):
        try:
            with socket.socket(fileno=socket.dup(key.fd)) as sock:
                if sock.family == socket.AF_INET and sock.type == socket.SOCK_STREAM:
                    ours.add(_address(sock.getsockname()))
        except OSError:
            continue  # not a socket
    if not ours or not _TCP_TABLE.exists():
        return frozenset()
    rows = [line.split()[1:5] for line in _TCP_TABLE.read_text().splitlines()[1:]]
    # A side with unread data does not read: the loop would have an event.
    full = {(local, remote) for local, remote, _, q in rows if int(q[9:], 16)}
    moving = set()
    for local, remote, state, queues in rows:
        if local not in ours and remote not in ours:
            continue
        if (remote, local) in full:
            continue
        unsent = queues[:8]
        if state in _MOVING_STATES or (state != "0A" and int(unsent, 16)):
            moving.add((local, remote, state, unsent))
    return frozenset(moving)


@contextmanager
def jump_clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], float]]:
    """Run the block with a clock that jumps. Call it in the event loop.

    The value is a function: the seconds that the clock jumped up to now. This
    is the time that the app waited. The time that it worked is not in it, so
    it does not depend on the speed of the host. The wait for a thread is not in
    it either, but a limit counts it. So compare a limit with the difference of
    two values of ``time.monotonic()`` in the block."""
    loop: Any = asyncio.get_running_loop()
    select = loop._selector.select
    submit = loop.run_in_executor
    jumped = 0.0
    # The time that the loop waited for a thread or a process.
    waited = 0.0
    # The calls in a thread whose result the loop does not have yet.
    working = 0
    # The data that does not arrive, and the real time of its first sight.
    moving: frozenset[tuple[str, ...]] = frozenset()
    since = 0.0
    real_time = time.monotonic

    def arriving() -> bool:
        """Data is on its way, and it can still arrive."""
        nonlocal moving, since
        found = _on_the_way(loop._selector)
        if found != moving:
            moving, since = found, real_time()
        return bool(found) and real_time() - since < STUCK_SECONDS

    def standing(real: Callable[[], float]) -> Callable[[], float]:
        start = real()
        return lambda: start + jumped + waited

    def done(_future: object) -> None:
        nonlocal working
        working -= 1

    def counted(*args: Any) -> Any:
        nonlocal working
        future = submit(*args)
        working += 1
        future.add_done_callback(done)
        return future

    def jump(timeout: float | None = None) -> Any:
        nonlocal jumped, waited
        if timeout is not None and timeout <= 0:
            return select(timeout)
        idle = IDLE_SECONDS
        if timeout is not None:
            if timeout >= LONG_JUMP_SECONDS and not working:
                idle = LONG_IDLE_SECONDS
            idle = min(idle, timeout)
        events = select(idle)
        if events:
            return events
        if timeout is None or working:
            waited += idle
        elif arriving():
            # The clock stands, and the loop asks again.
            pass
        elif events := select(0):
            # The data came after the wait and before the look at the table.
            pass
        else:
            jumped += timeout
        return events

    with monkeypatch.context() as patch:
        # ``loop.time`` reads ``time.monotonic``.
        patch.setattr(time, "monotonic", standing(time.monotonic))
        patch.setattr(time, "perf_counter", standing(time.perf_counter))
        patch.setattr(loop, "run_in_executor", counted)
        patch.setattr(loop._selector, "select", jump)
        yield lambda: jumped
