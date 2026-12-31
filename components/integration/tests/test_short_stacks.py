"""``short_stacks``, the plugin of ``mise run test-integration``."""

from __future__ import annotations

import asyncio
import sys

import pytest


async def test_the_debug_mode_stays_on_with_the_short_stacks() -> None:
    loop = asyncio.get_running_loop()
    assert loop.get_debug()
    if "short_stacks" not in sys.modules:
        pytest.skip("pytest runs without -p short_stacks")

    def deep(levels: int) -> asyncio.Future[None]:
        return loop.create_future() if levels == 0 else deep(levels - 1)

    # A private field of a future: the stack that made it.
    stack = deep(10)._source_traceback  # type: ignore[attr-defined]
    assert [frame.name for frame in stack] == ["deep", "create_future"]
