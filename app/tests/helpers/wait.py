"""Wait helpers for async tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from hagent_app import json_schema


async def wait_until(check: Callable[[], bool], limit: float = 10.0) -> None:
    """Poll ``check`` until it is true. Fail after ``limit`` seconds.

    The limit only stops a test that hangs. It is long, because parallel
    test runs share the CPU: a passing check returns at once.
    """
    async with asyncio.timeout(limit):
        while not check():  # noqa: ASYNC110 - polls test state, not one event
            await asyncio.sleep(0.005)


# The limit of a check that takes less than 1 s, and minutes or hours when the
# app is broken. It is far from both: a loaded host took more than 5 s.
HANG_SECONDS = 60


def check_step_budget() -> None:
    """The step budget of a schema check is at most 200,000 steps, which is
    less than 1 s of work. This replaces a short time limit, which a loaded
    host breaks. Call it before a check that needs the budget: with a much
    larger budget, the check takes hours and gigabytes of memory."""
    assert json_schema.MAX_CHECK_STEPS <= 200_000
