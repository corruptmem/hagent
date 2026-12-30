"""How to wait for work that a cancel must not cut."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import anyio


async def one_cancel[T](work: Awaitable[T], *, pass_on: bool = True) -> T:
    """Wait for ``work``. It gets at most the first cancel, or none without
    ``pass_on``, and then it runs to its end. Raise the cancel after it.

    The stop of the agent can come while a deadline already ends a command. In a
    turn of the chat, such a second cancel goes through a shield of anyio, so
    ``work`` has a task of its own."""
    task = asyncio.ensure_future(work)
    cancel: asyncio.CancelledError | None = None
    while not task.done():
        # Without the shield, a cancelled scope of anyio cancels each wait again.
        with anyio.CancelScope(shield=cancel is not None or not pass_on):
            try:
                await asyncio.wait((task,))
            except asyncio.CancelledError as err:
                if cancel is None and pass_on:
                    task.cancel()
                cancel = err
    if cancel is not None:
        if not task.cancelled():
            task.exception()
        raise cancel
    return task.result()


async def last_write[**P, T](
    write: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run ``write`` in a thread, to its end. A cancel comes after it. With only
    ``asyncio.to_thread``, a cancel can come before a thread takes the work, and then
    the write never happens."""
    return await one_cancel(asyncio.to_thread(write, *args, **kwargs), pass_on=False)
