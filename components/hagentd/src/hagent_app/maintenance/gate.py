"""The one gate that says if an agent can run (design-machine section 22.3).

Terms:

- **Closed**: no machine starts, and no model call goes to a provider.
- **Sealed**: closed, and the channel refuses each call too. The channel stays
  open while the machines stop, so that each one can end in a clean way.
- **Admission**: one start, model call or channel call that is inside the gate. The
  gate counts them. A check at the start of a call is not sufficient: the call can
  wait before its effect, and the gate can close in this time.

``Maintenance`` moves the gate, and the state in the database is its source. The
machines (``Machines.start``), the meter (``Meter.call``) and the channel
(``ChannelServer`` and each command of the HA WebSocket) enter it. The app is in the
maintenance mode only when nobody is inside (``drain``). This module imports nothing
of the app, so each part can import it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

CODE = "maintenance"
TEXT = "hagent is in the maintenance mode: no agent runs until the operator ends it"
# The time that a cancelled call gets to end, for example to record its cost.
CANCEL_SECONDS = 5.0

# ``start``: a machine start. ``model``: a model call. ``channel``: a call of an
# agent on its channel.
type Kind = Literal["start", "model", "channel"]


class MaintenanceError(RuntimeError):
    """The maintenance mode refuses a start or a model call."""

    code = CODE

    def __init__(self, message: str = TEXT) -> None:
        super().__init__(message)


@dataclass(eq=False, slots=True)
class _Admission:
    kind: Kind
    task: asyncio.Task[object] | None


class RunGate:
    """Open, closed or sealed. A new gate is open."""

    def __init__(self) -> None:
        self._closed = False
        self._sealed = False
        self._inside: set[_Admission] = set()
        # Wakes ``drain``: an admission ended, or the gate opened.
        self._moved = asyncio.Event()
        # The number of the machine starts until now. ``Maintenance`` compares it
        # around a look at the machines.
        self.starts = 0

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def sealed(self) -> bool:
        return self._sealed

    def check(self) -> None:
        """Raise ``MaintenanceError`` when the gate is closed."""
        if self._closed:
            raise MaintenanceError

    @contextlib.contextmanager
    def enter(self, kind: Kind) -> Iterator[None]:
        """Be inside for the time of the block. Raise ``MaintenanceError`` when the
        gate does not let this kind in."""
        if self._sealed if kind == "channel" else self._closed:
            raise MaintenanceError
        self.starts += kind == "start"
        admission = _Admission(kind, _task())
        self._inside.add(admission)
        try:
            yield
        finally:
            self._inside.discard(admission)
            self._moved.set()

    def inside(self, kind: Kind | None = None) -> int:
        """The number of the admissions, of one kind or of all."""
        return sum(kind in {None, a.kind} for a in self._inside)

    async def drain(self, seconds: float) -> int:
        """Wait until nobody is inside. After ``seconds``, cancel each task that is
        inside. Return the number that is left. An opened gate ends the wait."""
        if await self._empty(seconds):
            return 0
        if self._sealed:
            me = _task()
            for task in {a.task for a in self._inside} - {None, me}:
                if task is not None:
                    task.cancel()
            await self._empty(CANCEL_SECONDS)
        return len(self._inside)

    async def _empty(self, seconds: float) -> bool:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while self._inside and self._sealed:
                    self._moved.clear()
                    await self._moved.wait()
        return not self._inside

    def open(self) -> None:
        self._closed = self._sealed = False
        self._moved.set()

    def close(self) -> None:
        self._closed = True

    def seal(self) -> None:
        self._closed = self._sealed = True


def _task() -> asyncio.Task[object] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # no event loop
        return None
