"""The numbers that an agent remembers: the inbox items and the messages of a room.

A machine keeps its files when the database goes back to an older copy: a way back to
an older app, or a restored backup. A plain counter then gives the same numbers again.
The agent has them as finished or as read, so it would never read the new items.

So a new number is never below the start of this run of the app, in Unix milliseconds.
A run gives fewer than 1000 numbers in a second. All its numbers then stay below the
present time, and the next run starts above them. This needs no state outside the
database, and it holds on another computer. The numbers of one run have no gap.

Limits: a clock that was ahead gave numbers that a restored older copy can give again
until the clock passes them. A clock that is behind at a start protects nothing until
its repair. In both cases the numbers of one database still only grow.
"""

from __future__ import annotations

import time
from collections.abc import Callable

# The year 2100, in seconds. A later time is a wrong clock.
LATEST = 4_102_444_800
# A smaller correction of the clock does not move the start: it would make gaps.
CLOCK_STEP = 60.0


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
        self._start = clock()

    def next(self, last: int) -> int:
        """The number after ``last``."""
        # The start by the present clock: a repair of the clock also repairs it.
        start = self._clock() - (self._up() - self._began)
        if abs(start - self._start) > CLOCK_STEP:
            self._start = start
        floor = int(self._start * 1000) if self._start < LATEST else 0
        return max(last + 1, floor)


RUN = Run()
