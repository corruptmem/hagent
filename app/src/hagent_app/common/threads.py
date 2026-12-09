"""A worker thread call that a cancel cannot abandon (TASK-220).

``asyncio.to_thread`` abandons its thread on a cancel: the caller gets
``CancelledError`` at once, and the thread goes on. ``anyio.to_thread``
waits for the thread only for a cancel of an ``anyio`` cancel scope, not
for ``Task.cancel()``. A write must end before its caller sees the cancel:
the caller can hold a lock around it, or can write again after the cancel.
``run_to_end`` waits for the thread in each case.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable


async def run_to_end[**P, T](
    func: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run ``func`` in a worker thread. On a cancel, wait until the thread
    ends, then raise the ``CancelledError``. A second cancel during the wait
    does not stop the wait."""
    future = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not future.cancelled():
            future.exception()  # retrieved, so asyncio logs no "never retrieved"
        raise
