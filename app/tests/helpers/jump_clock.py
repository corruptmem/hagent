"""A clock that jumps over the waits of the event loop (TASK-236).

Some tests prove a limit in seconds: a read timeout, or a request that is
longer than one. With the real clock, such a test waits for the limit. A
shorter limit saves time, but it then fires too early on a busy host.

``jump_clock`` keeps the limits and skips the waits. When the loop has
nothing to do until its next timer, the clock jumps to that timer. The
clock never jumps while a thread of the app works for the loop, or while a
socket has data.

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
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

# The loop is idle when this time brings no event. A socket on 127.0.0.1 has
# its data at once, so the time is only a margin. A long jump can end a limit
# by itself, so it has a larger margin.
IDLE_SECONDS = 0.002
LONG_JUMP_SECONDS = 1.0
LONG_IDLE_SECONDS = 0.02


@contextmanager
def jump_clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], float]]:
    """Run the block with a clock that jumps. Call it in the event loop.

    The value is a function: the seconds that the clock jumped up to now. This
    is the time that the app waited. The time that it worked is not in it, so
    it does not depend on the speed of the host."""
    loop: Any = asyncio.get_running_loop()
    select = loop._selector.select
    submit = loop.run_in_executor
    jumped = 0.0
    # The time that the loop waited for a thread or a process.
    waited = 0.0
    # The calls in a thread whose result the loop does not have yet.
    working = 0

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
