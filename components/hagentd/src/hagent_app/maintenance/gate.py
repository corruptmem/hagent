"""The one gate that says if an agent can run (design-machine section 22.3).

Terms:

- **Closed**: no machine starts, and no model call goes to a provider.
- **Sealed**: closed, and the channel refuses each call too. The channel stays
  open while the machines stop, so that each one can end in a clean way.

``Maintenance`` moves the gate, and the state in the database is its source. The
machines (``Machines.start``), the meter (``Meter.call``) and the channel
(``ChannelServer``) ask it. This module imports nothing of the app, so each part
can import it.
"""

from __future__ import annotations

CODE = "maintenance"
TEXT = "hagent is in the maintenance mode: no agent runs until the operator ends it"


class MaintenanceError(RuntimeError):
    """The maintenance mode refuses a start or a model call."""

    code = CODE

    def __init__(self, message: str = TEXT) -> None:
        super().__init__(message)


class RunGate:
    """Open, closed or sealed. A new gate is open."""

    def __init__(self) -> None:
        self._closed = False
        self._sealed = False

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

    def open(self) -> None:
        self._closed = self._sealed = False

    def close(self) -> None:
        self._closed = True

    def seal(self) -> None:
        self._closed = self._sealed = True
