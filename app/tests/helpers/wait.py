"""Wait helpers for async tests."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator

from hagent_app import json_schema

# The limit of a check that takes less than 1 s, and minutes or hours when the
# app is broken. It is far from both: a loaded host took more than 5 s.
HANG_SECONDS = 60

# The limit of a wait for an event that comes at once, and never when the app
# is broken. It is below 30 s: the periodic checks of the app (for example the
# tick of the waker) run each 30 s or less often. They could do the work that
# a broken event did not do, and a longer wait would hide the fault.
WAIT_SECONDS = 25


async def wait_until(check: Callable[[], bool], limit: float = WAIT_SECONDS) -> None:
    """Poll ``check`` until it is true. Fail after ``limit`` seconds.

    The limit only stops a test that hangs. It is long, because parallel
    test runs share the CPU: a passing check returns at once.
    """
    async with asyncio.timeout(limit):
        while not check():  # noqa: ASYNC110 - polls test state, not one event
            await asyncio.sleep(0.005)


def polls(limit: float = WAIT_SECONDS) -> Iterator[None]:
    """The tries of a poll loop: ``for _ in polls():``. The loop checks, leaves
    when the state is there, and else sleeps.

    The tries end after ``limit`` seconds. A count of tries would be a short
    time limit: 100 tries with a sleep of 10 ms can end after 1 s.
    """
    end = time.monotonic() + limit
    while time.monotonic() < end:
        yield


def check_step_budget() -> None:
    """The step budget of a schema check is at most 200,000 steps, which is
    less than 1 s of work. This replaces a short time limit, which a loaded
    host breaks. Call it before a check that needs the budget: with a much
    larger budget, the check takes hours and gigabytes of memory."""
    assert json_schema.MAX_CHECK_STEPS <= 200_000
