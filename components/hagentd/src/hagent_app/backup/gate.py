"""The write gate of the agent repositories (TASK-135).

The export copies the files of ``/data`` while the app runs. A git
repository that changes during the copy can be inconsistent in the export:
for example a ref that names an object that the copy does not hold. The
export therefore pauses each git command that can write. Terms:

- **Write command**: a git command that can change the git directory or
  the index, for example ``commit`` or ``update-ref``. ``Git`` runs each
  write command inside ``WriteGate.write``.
- **Pause**: while the gate is paused, a new write command waits. A write
  command that runs at the start of the pause ends first: ``pause`` returns
  only when no write command runs.

The gate uses no asyncio primitive that binds to one event loop, so one
module-level gate serves each loop (the app has one; the tests have many).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

# What a step that changes a ref runs in: ``WriteGate.write``, or more than this.
type Guard = Callable[[], AbstractAsyncContextManager[None]]


class PauseTimeoutError(Exception):
    """The write commands that run did not end in time."""


class WriteGate:
    """Pause and resume the write commands of the agent repositories."""

    def __init__(self) -> None:
        self.paused_at: float | None = None
        # It moves with each start and each end of a pause. A caller that checked
        # something before a wait compares it after the wait.
        self.generation = 0
        self._active = 0
        self._open: list[asyncio.Future[None]] = []
        self._idle: list[asyncio.Future[None]] = []

    @property
    def paused(self) -> bool:
        return self.paused_at is not None

    @property
    def active(self) -> int:
        """The number of write commands that run now."""
        return self._active

    @asynccontextmanager
    async def write(self) -> AsyncIterator[None]:
        """Run one write command. Wait while the gate is paused."""
        while self.paused:
            waiter = asyncio.get_running_loop().create_future()
            self._open.append(waiter)
            try:
                await waiter
            finally:
                if waiter in self._open:
                    self._open.remove(waiter)
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1
            if self._active == 0:
                _wake(self._idle)

    async def pause(self, seconds: float) -> None:
        """Pause the gate and wait until no write command runs.

        Raise ``PauseTimeoutError`` if the write commands that run do not
        end in ``seconds``. The gate is then open again.
        """
        self.paused_at = time.monotonic()
        self.generation += 1
        deadline = time.monotonic() + seconds
        try:
            while self._active > 0:
                waiter = asyncio.get_running_loop().create_future()
                self._idle.append(waiter)
                try:
                    async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                        await waiter
                finally:
                    if waiter in self._idle:
                        self._idle.remove(waiter)
        except TimeoutError as err:
            self.resume()
            msg = f"{self._active} git write commands did not end in {seconds:g} s"
            raise PauseTimeoutError(msg) from err

    def resume(self) -> None:
        """Open the gate. The waiting write commands run."""
        self.paused_at = None
        self.generation += 1
        _wake(self._open)


def _wake(waiters: list[asyncio.Future[None]]) -> None:
    for waiter in list(waiters):
        if not waiter.done():
            waiter.set_result(None)
    waiters.clear()


# The gate of every git command of the app (``hagent_app.repos.git.Git``).
GIT_WRITES = WriteGate()
