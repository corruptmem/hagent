"""The numbers that an agent remembers: the inbox items and the messages of a room.

A machine keeps its files when the database goes back to an older copy: a way back to
an older app, or a restored backup. A plain counter then gives the same numbers again.
The agent has them as finished or as read, so it would never read the new items.

So a new number is never below the start of this run of the app, in Unix milliseconds.
A run gives fewer than 1000 numbers in a second. All its numbers then stay below the
present time, and the next run starts above them. This needs no state outside the
database, and it holds on another computer. The numbers can have gaps.

An item of an earlier run can also be one that the agent finished after the copy. So
new work never goes into it under its old number (``Run.gave``).

Limits: a clock that was ahead gave numbers that a restored older copy can give again
until the clock passes them. A clock that is behind at a start protects nothing until
its repair. In both cases the numbers of one database still only grow.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

type Kind = Literal["inbox", "room"]

# The year 2100, in seconds. A later time is a wrong clock.
LATEST = 4_102_444_800
# A repair of the clock moves the start. A smaller step is noise.
CLOCK_STEP = 1.0


class Run:
    """One run of the app. Only the database thread asks for a number."""

    def __init__(
        self,
        clock: Callable[[], float] = time.time,
        up: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._up = up
        self._began = up()
        self._start = 0.0
        self._first: dict[Kind, int] = {}
        self._look()

    def _look(self) -> None:
        """Follow the clock forward, never back: an earlier run can have used the time
        after a lower start."""
        start = self._clock() - (self._up() - self._began)
        if start < LATEST and start > self._start + CLOCK_STEP:
            self._start = start

    def next(self, kind: Kind, last: int) -> int:
        """The number after ``last``, the highest one of the database."""
        self._look()
        number = max(last + 1, int(self._start * 1000))
        self._first[kind] = min(number, self._first.get(kind, number))
        return number

    def gave(self, kind: Kind, number: int) -> bool:
        """This run gave the number, and not an earlier one."""
        first = self._first.get(kind)
        return first is not None and number >= first


RUN = Run()
