"""The stall watch of the main event loop (TASK-180).

A **stall** is a time in which the event loop runs no callback, because one
callback or one step of a coroutine blocks the loop thread. While the loop
stalls, the app answers no request, and code workers wait for their HA
calls.

How the watch works:

- A **heartbeat** is one ``call_later`` callback on the loop. It runs every
  ``beat_seconds`` (default 0.25 s). It writes the monotonic time of its run
  and its **lag**: how much later than due it ran. One heartbeat costs a few
  microseconds of loop time.
- A daemon thread (the **watch thread**) wakes every ``beat_seconds`` and
  reads the time of the last heartbeat. The next heartbeat is due
  ``beat_seconds`` after it. When the next heartbeat is overdue by more
  than ``stall_seconds`` (the setting ``stall_threshold_ms``, default
  0.5 s), the watch thread logs one WARNING record with the stack of the
  loop thread. When the heartbeat runs again, it logs one WARNING record
  with the length of the stall. The watch measures from the due time, not
  from the last heartbeat: else a pause of ``stall_seconds`` less
  ``beat_seconds`` already counts as a stall.
- The **log limit** (TASK-231.1): the watch writes at most one stall record
  each ``LOG_LIMIT_SECONDS`` (60 s). A stall in that time gets no record:
  not the stack record, not the starved record and not the record of its
  end. When the time is over, the watch writes one summary record with the
  count of these stalls. The API keeps each stall, with or without a
  record. So a start of the app or a busy host cannot fill the log.
- The **pulse** (TASK-231.1) is the largest lag of the heartbeats in one
  second, in milliseconds. ``pulse_ms`` gives the pulse of the beats after
  the last call (at most the last ``PULSE_SPAN_SECONDS``), and
  ``pulse_history`` gives the pulse of each of the last ``PULSE_HISTORY``
  seconds. Both read the kept heartbeats only: they add
  no work to the loop.
- A call in C code that holds the GIL (the global interpreter lock of
  CPython) stops the watch thread too. So does a time in which the kernel
  does not run the process at all: swap-in, the CPU limit of the cgroup, or
  a pause of the container. The watch thread then wakes late. It logs that
  it was **starved**: the stack that it shows then comes from after the
  block, not from the block. The memory report gives the cgroup pressure and
  throttle figures, which tell the two causes apart. For that case, the watch thread
  also arms ``faulthandler.dump_traceback_later`` again on each wake. The
  faulthandler timer runs in C without the GIL. When the watch thread does
  not wake for ``fallback_seconds`` (default 10 s), it writes the stack of
  each thread to stderr. stderr goes to the app log too.

The watch never raises into the loop and never stops the app: each step
catches its errors and logs them. A loop that is blocked for minutes ends the
app in another way: the health command of the image fails (``hagent_app.health``).
"""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import logging
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

_LOG = logging.getLogger(__name__)

# The prefix of each log record of the watch, so that ``grep`` finds them.
LOG_PREFIX = "loop stall"
DEFAULT_STALL_SECONDS = 0.5
MIN_STALL_SECONDS = 0.5
MAX_STALL_SECONDS = 60.0
DEFAULT_BEAT_SECONDS = 0.25
DEFAULT_FALLBACK_SECONDS = 10.0
# The recent lag figures cover this many seconds.
DEFAULT_WINDOW_SECONDS = 300.0
# The seconds of pulse values that ``pulse_history`` gives (the 2 min
# chart of the System health page).
PULSE_HISTORY = 120
# The watch keeps this many stalls for the API.
KEPT_STALLS = 20
# The most frames of a stack in the log and in the API, innermost first.
STACK_FRAMES = 40
# The watch writes at most one stall record in this time (TASK-231.1).
LOG_LIMIT_SECONDS = 60.0
# A pulse covers the beats after the last pulse, but at most this time: the
# first pulse after a long time with no socket shows only the last seconds.
PULSE_SPAN_SECONDS = 2.0
# The watch thread arms the faulthandler timer at most this often.
_REARM_SECONDS = 1.0
# Why the watch thread woke late. The log, the API and the docs use it.
STARVED_CAUSE = "a call held the GIL, or the process did not run (swap, CPU limit)"


@dataclass(slots=True)
class Stall:
    """One stall that the watch saw."""

    started_at: datetime
    # The stack of the loop thread when the watch saw the stall.
    stack: list[str]
    # True when the watch thread woke late: the stack is from after the
    # block.
    starved: bool
    # The length of the stall, when the loop ran again.
    seconds: float | None = None
    # False when the log limit held back the record of the stall.
    logged: bool = True

    def view(self) -> dict[str, Any]:
        """The JSON form for the API."""
        return {
            "started_at": self.started_at.isoformat(),
            "seconds": None if self.seconds is None else round(self.seconds, 3),
            "starved": self.starved,
            "stack": self.stack,
        }


class LoopWatch:
    """The stall watch of one event loop. See the module text."""

    def __init__(
        self,
        *,
        stall_seconds: float = DEFAULT_STALL_SECONDS,
        beat_seconds: float = DEFAULT_BEAT_SECONDS,
        fallback_seconds: float | None = DEFAULT_FALLBACK_SECONDS,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._stall_seconds = stall_seconds
        self._beat = beat_seconds
        self._fallback = fallback_seconds
        self._window = window_seconds
        self._clock = clock
        self._loop: asyncio.AbstractEventLoop | None = None
        self._handle: asyncio.TimerHandle | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._loop_ident: int | None = None
        # Written by the heartbeat (loop thread), read by the watch thread.
        # Each is one reference: a read sees the old or the new value.
        self._last_beat = 0.0
        self._due = 0.0
        self._last_lag = 0.0
        self._max_lag = 0.0
        self._beats: deque[tuple[float, float]] = deque(
            maxlen=max(int(window_seconds / beat_seconds) + 1, 1)
        )
        self._stalls: deque[Stall] = deque(maxlen=KEPT_STALLS)
        self._stall_count = 0
        self._open: Stall | None = None
        self._open_beat = 0.0
        self._started_at: datetime | None = None
        self._armed_at: float | None = None
        # The log limit: the time of the last stall record, and the
        # stalls since then that got no record.
        self._logged_at: float | None = None
        self._held: list[Stall] = []
        # The time of the last pulse.
        self._last_pulse: float | None = None

    # ------------------------------------------------------------ control

    @property
    def stall_seconds(self) -> float:
        """The stall threshold in seconds."""
        return self._stall_seconds

    @stall_seconds.setter
    def stall_seconds(self, value: float) -> None:
        if not MIN_STALL_SECONDS <= value <= MAX_STALL_SECONDS:
            msg = f"stall_seconds must be {MIN_STALL_SECONDS} to {MAX_STALL_SECONDS}"
            raise ValueError(msg)
        self._stall_seconds = value

    @property
    def running(self) -> bool:
        """True while the watch thread runs."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the heartbeat and the watch thread. Call it on the loop."""
        if self._thread is not None:
            return
        # A stall that was open at the last stop never closes now.
        self._open = None
        self._loop = asyncio.get_running_loop()
        self._loop_ident = threading.get_ident()
        now = self._clock()
        self._last_beat = now
        self._due = now + self._beat
        self._started_at = datetime.now(UTC)
        self._handle = self._loop.call_later(self._beat, self._heartbeat)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._watch, name="hagent-loop-watch", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        """Stop the heartbeat and the watch thread."""
        self._stop.set()
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)
        if self._armed_at is not None:
            with contextlib.suppress(Exception):
                faulthandler.cancel_dump_traceback_later()
            self._armed_at = None

    # ------------------------------------------------------------ loop side

    def _heartbeat(self) -> None:
        try:
            now = self._clock()
            lag = max(now - self._due, 0.0)
            self._last_lag = lag
            self._max_lag = max(self._max_lag, lag)
            self._beats.append((now, lag))
            self._last_beat = now
            self._due = now + self._beat
        except Exception:  # pragma: no cover - a heartbeat never stops
            _LOG.exception("%s: heartbeat failed", LOG_PREFIX)
        loop = self._loop
        if self._stop.is_set() or loop is None or loop.is_closed():
            return
        try:
            self._handle = loop.call_later(self._beat, self._heartbeat)
        except RuntimeError:  # pragma: no cover - the loop closes
            self._handle = None

    # ------------------------------------------------------------ thread

    def _watch(self) -> None:
        expected = self._clock() + self._beat
        while not self._stop.wait(self._beat):
            loop = self._loop
            if loop is not None and loop.is_closed():
                # The app ended without stop: no heartbeat comes again.
                self._stop.set()
                break
            woke = self._clock()
            late = woke - expected
            expected = woke + self._beat
            # Two separate steps: a failed check must not stop the re-arm,
            # else the faulthandler timer fires a false dump.
            try:
                self._check(woke, starved=late > self._stall_seconds, late=late)
                self._flush_held(woke)
            except Exception:
                _LOG.exception("%s: watch step failed", LOG_PREFIX)
            self._rearm(woke)

    def _rearm(self, now: float) -> None:
        if self._fallback is None or self._stop.is_set():
            return
        if self._armed_at is not None and now - self._armed_at < _REARM_SECONDS:
            return
        try:
            faulthandler.dump_traceback_later(self._fallback, file=sys.stderr)
        except Exception:
            # For example a stderr with no file descriptor. Log once and go
            # on without the fallback.
            _LOG.exception("%s: faulthandler fallback is off", LOG_PREFIX)
            self._fallback = None
            return
        self._armed_at = now
        if self._stop.is_set():
            # stop ran while this thread armed the timer: cancel it again.
            with contextlib.suppress(Exception):
                faulthandler.cancel_dump_traceback_later()

    def _check(self, now: float, *, starved: bool, late: float) -> None:
        last = self._last_beat
        if self._open is not None:
            if last != self._open_beat:
                self._close(self._open)
            return
        # The time since the next heartbeat was due.
        since = now - last - self._beat
        if since <= self._stall_seconds:
            if starved:
                self._starved_stall(now, late)
            return
        stall = Stall(
            started_at=datetime.now(UTC) - timedelta(seconds=since),
            stack=self._loop_stack(),
            starved=starved,
        )
        self._open = stall
        self._open_beat = last
        self._stall_count += 1
        self._stalls.append(stall)
        if not self._may_log(stall, now):
            return
        note = (
            f"; the watch thread woke {late:.1f} s late, so {STARVED_CAUSE}, "
            "and this stack is from after the block (see the faulthandler "
            "dump on stderr)"
            if starved
            else ""
        )
        _LOG.warning(
            "%s: the event loop ran no callback for %.1f s (threshold %.1f s)%s; "
            "loop thread stack, innermost last:\n%s",
            LOG_PREFIX,
            since,
            self._stall_seconds,
            note,
            "".join(stall.stack).rstrip("\n"),
        )

    def _starved_stall(self, now: float, late: float) -> None:
        """The watch thread woke late, and the loop ran before it: a call
        held the GIL and stopped both. Record the stall, without a stack."""
        seconds = max(late, self._last_lag)
        stall = Stall(
            started_at=datetime.now(UTC) - timedelta(seconds=seconds),
            stack=[f"(no stack: {STARVED_CAUSE})\n"],
            starved=True,
            seconds=seconds,
        )
        self._stall_count += 1
        self._stalls.append(stall)
        if not self._may_log(stall, now):
            return
        _LOG.warning(
            "%s: the watch thread woke %.1f s late, and the loop ran before it: "
            "for about %.1f s, %s (see the faulthandler dump on stderr when it "
            "was 10 s or more, and the cgroup figures of the memory report)",
            LOG_PREFIX,
            late,
            seconds,
            STARVED_CAUSE,
        )

    def _close(self, stall: Stall) -> None:
        # The lag of the first heartbeat after the stall is the time that
        # the loop did not run it. The watch can wake after a later
        # heartbeat, so take the largest lag after the stalled heartbeat.
        opened = self._open_beat
        lag = max(
            (lag for at, lag in list(self._beats) if at > opened),
            default=self._last_lag,
        )
        stall.seconds = max(lag, self._stall_seconds)
        self._open = None
        if not stall.logged:
            return
        _LOG.warning(
            "%s: the event loop runs again after a stall of %.1f s",
            LOG_PREFIX,
            stall.seconds,
        )

    def _may_log(self, stall: Stall, now: float) -> bool:
        """The log limit: true when the stall may get a record. Else hold
        it for the summary record."""
        if self._logged_at is not None and now - self._logged_at < LOG_LIMIT_SECONDS:
            stall.logged = False
            self._held.append(stall)
            return False
        self._flush_held(now)
        self._logged_at = now
        return True

    def _flush_held(self, now: float) -> None:
        """Write the summary record of the held stalls, when the time of
        the log limit is over."""
        if not self._held:
            return
        if self._logged_at is not None and now - self._logged_at < LOG_LIMIT_SECONDS:
            return
        held, self._held = self._held, []
        longest = max((s.seconds or 0.0 for s in held), default=0.0)
        _LOG.warning(
            "%s: %d more stalls in %.0f s had no record (the log limit is one "
            "stall record each %.0f s); the longest was %.1f s; GET "
            "api/diagnostics lists the stalls",
            LOG_PREFIX,
            len(held),
            now - self._logged_at if self._logged_at is not None else 0.0,
            LOG_LIMIT_SECONDS,
            longest,
        )

    def _loop_stack(self) -> list[str]:
        ident = self._loop_ident
        frame = sys._current_frames().get(ident) if ident is not None else None
        if frame is None:
            return ["(no stack: the loop thread is not running)\n"]
        return traceback.format_stack(frame, limit=STACK_FRAMES)

    # ------------------------------------------------------------ pulse

    def pulse_ms(self) -> int:
        """The pulse: the largest lag of the heartbeats after the last
        pulse, or the time that the next heartbeat is overdue, in ms. The
        first pulse takes the last second, and no pulse looks back more than
        ``PULSE_SPAN_SECONDS``. Only the pulse task calls it: each call moves
        the start of the next pulse."""
        now = self._clock()
        last = now - 1.0 if self._last_pulse is None else self._last_pulse
        last = max(last, now - PULSE_SPAN_SECONDS)
        self._last_pulse = now
        lags = [lag for at, lag in list(self._beats) if at > last]
        overdue = now - self._last_beat - self._beat if self.running else 0.0
        return round(max([*lags, overdue, 0.0]) * 1000)

    def pulse_history(self, count: int = PULSE_HISTORY) -> list[int | None]:
        """The pulse of each of the last ``count`` seconds, oldest first.
        ``None``: no heartbeat in that second (the watch did not run, or a
        stall went on; the first heartbeat after a stall has its length)."""
        now = self._clock()
        out: list[float | None] = [None] * count
        for at, lag in list(self._beats):
            age = int(max(now - at, 0.0))
            if age < count:
                index = count - 1 - age
                old = out[index]
                out[index] = lag if old is None else max(old, lag)
        return [None if v is None else round(v * 1000) for v in out]

    # ------------------------------------------------------------ report

    def snapshot(self) -> dict[str, Any]:
        """The lag figures and the kept stalls, for the API."""
        now = self._clock()
        recent = [lag for at, lag in list(self._beats) if now - at <= self._window]
        since = now - self._last_beat if self.running else None
        return {
            "running": self.running,
            "started_at": (
                None if self._started_at is None else self._started_at.isoformat()
            ),
            "stall_seconds": self._stall_seconds,
            "stall_ms": round(self._stall_seconds * 1000),
            "beat_seconds": self._beat,
            "window_seconds": self._window,
            "max_lag_seconds": round(self._max_lag, 4),
            "recent_max_lag_seconds": round(max(recent, default=0.0), 4),
            "recent_mean_lag_seconds": (
                round(sum(recent) / len(recent), 4) if recent else 0.0
            ),
            "last_beat_seconds_ago": None if since is None else round(since, 3),
            "stalled": self._open is not None,
            "stall_count": self._stall_count,
            "stalls": [s.view() for s in reversed(self._stalls)],
        }
