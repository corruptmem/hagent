"""The host memory guard of the sandbox (TASK-189, design section 19.1).

The limits of one run (``sandbox.run_memory_mb``) cannot protect the host
when several runs go at once: each code agent can have a command, a
one-off worker and a workspace run at the same time. The HA host has about
6 GB of RAM and swaps under pressure. So one guard watches the memory of
the whole host and stops the largest guarded run when the host runs short.

Terms:

- **Available memory**: ``MemAvailable`` of ``/proc/meminfo``: the memory
  that the kernel can give without swap.
- **Memory pressure**: the ``full avg10`` value of ``/proc/pressure/memory``
  (PSI, pressure stall information): the percentage of the last 10 s in
  which all tasks that were not idle waited for memory. A kernel without
  PSI has no such file. The guard then uses the available memory only.
- **Guarded run**: a run that the guard can stop. These runs are the
  one-off runs of agents: workspace runs, commands in a working tree and
  one-off workers of ``code.test_invoke``. The guard never stops a live
  worker, a rule run or an environment check: a stop there is the fault of
  the host, not of the agent code, and would count as a failed invocation
  or rule.
- **Short of memory**: the available memory is below ``min_available_mb``,
  or the memory pressure is above ``pressure_percent``. A value of 0 turns
  its check off.

The guard is a thread, not a task of the event loop: when the host swaps,
the loop of the app can stall, but the thread still reads and stops. Each
second it reads the available memory and the pressure (two small reads).
Only when the host is short of memory does it scan ``/proc`` (one scan for
all guarded runs). It then stops the guarded run with the most private
memory (RssAnon plus VmSwap of its process tree) with SIGKILL to its
process group. A run below ``MIN_STOP_MB`` does not stop: a stop would free
too little, and the cause is elsewhere.

After a stop, the guard waits ``COOLDOWN_SECONDS`` before the next stop, so
the kernel can free the memory of the stopped run. The pressure is an
average over 10 s, so it stays high for some seconds after a stop. A
second stop for pressure therefore also needs one reading below the
threshold since the last stop.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from hagent_app.sandbox.launcher import MIB, trees_memory

_LOG = logging.getLogger(__name__)

MEMINFO = Path("/proc/meminfo")
PRESSURE = Path("/proc/pressure/memory")
# The time between two checks.
CHECK_SECONDS = 1.0
# The least time between two stops.
COOLDOWN_SECONDS = 5.0
# The least private memory of a run that the guard stops.
MIN_STOP_MB = 64
_JOIN_SECONDS = 2.0
# A reading older than this is not current (TASK-231.1): ``last`` then gives
# ``None``. Three checks of the guard thread.
LAST_MAX_AGE_SECONDS = 3 * CHECK_SECONDS


@dataclass(frozen=True, slots=True)
class Thresholds:
    """The settings of the guard. 0 turns a check off."""

    min_available_mb: int
    pressure_percent: int


@dataclass(frozen=True, slots=True)
class HostMemory:
    """One reading of the host. ``None``: the value is unknown."""

    available_bytes: int | None
    pressure_percent: float | None


def parse_meminfo(text: str) -> int | None:
    """``MemAvailable`` in bytes, or ``None``."""
    for line in text.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():  # noqa: PLR2004 - name and value
                return int(parts[1]) * 1024
    return None


def parse_pressure(text: str) -> float | None:
    """The ``full avg10`` value of a PSI file, or ``None``."""
    for line in text.splitlines():
        if not line.startswith("full "):
            continue
        for part in line.split()[1:]:
            name, _, value = part.partition("=")
            if name == "avg10":
                try:
                    return float(value)
                except ValueError:
                    return None
    return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None


def read_host_memory() -> HostMemory:
    """Read the available memory and the memory pressure of the host."""
    meminfo = _read(MEMINFO)
    pressure = _read(PRESSURE)
    return HostMemory(
        None if meminfo is None else parse_meminfo(meminfo),
        None if pressure is None else parse_pressure(pressure),
    )


def shortage(memory: HostMemory, thresholds: Thresholds) -> str | None:
    """``available`` or ``pressure`` when the host is short of memory, else
    ``None``. An unknown value never counts as short."""
    floor = thresholds.min_available_mb
    if (
        floor > 0
        and memory.available_bytes is not None
        and memory.available_bytes < floor * MIB
    ):
        return "available"
    return "pressure" if pressure_high(memory, thresholds) else None


def pressure_high(memory: HostMemory, thresholds: Thresholds) -> bool:
    """True when the pressure check is on and the reading passes it."""
    limit = thresholds.pressure_percent
    return (
        limit > 0
        and memory.pressure_percent is not None
        and memory.pressure_percent > limit
    )


def choose_victim(uses: Mapping[int, int]) -> int | None:
    """The key of the run with the most private memory, if it has at least
    ``MIN_STOP_MB``. On a tie the lower key wins, so the choice is stable."""
    best: int | None = None
    for key, used in sorted(uses.items()):
        if used < MIN_STOP_MB * MIB:
            continue
        if best is None or used > uses[best]:
            best = key
    return best


class GuardedRun:
    """One guarded run: the PID of its chain (the leader of its process
    group). ``stopped`` is true after the guard stopped it, and
    ``memory_bytes`` holds its private memory at the stop."""

    def __init__(self, pid: int, alive: Callable[[], bool]) -> None:
        self.pid = pid
        self.alive = alive
        self.stopped = False
        self.memory_bytes: int | None = None


type Reader = Callable[[], HostMemory]
type Usage = Callable[[Iterable[int]], Mapping[int, int]]


class HostMemoryGuard:
    """Watches the host and stops the largest guarded run when the host is
    short of memory.

    ``thresholds`` gives the settings (read each check). ``read`` and
    ``usage`` read the host and the private memory of the runs: tests
    replace them. ``kill`` stops a process group.
    """

    def __init__(
        self,
        thresholds: Callable[[], Thresholds],
        *,
        read: Reader = read_host_memory,
        usage: Usage = trees_memory,
        kill: Callable[[int], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._thresholds = thresholds
        self._read = read
        self._usage = usage
        self._kill = kill or _kill_group
        self._clock = clock
        self._lock = threading.Lock()
        self._runs: dict[int, GuardedRun] = {}
        self._next_key = 0
        self._last_stop: float | None = None
        self._pressure_cleared = True
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self.stops = 0
        # The last reading of the host and its clock time (TASK-231.1: the
        # System health page). One reference: a read on the loop sees the
        # old or the new value.
        self._last: tuple[float, HostMemory] | None = None

    @property
    def last(self) -> HostMemory | None:
        """The last reading of the host, or ``None`` when no current one
        exists: a failed read, a stopped thread, or a reading older than
        ``LAST_MAX_AGE_SECONDS``."""
        last = self._last
        if last is None or self._clock() - last[0] > LAST_MAX_AGE_SECONDS:
            return None
        return last[1]

    def add(self, pid: int, alive: Callable[[], bool]) -> GuardedRun:
        """Guard the run whose chain has the PID ``pid``. ``alive`` is true
        while the chain lives: the guard never kills an ended chain, whose
        PID can belong to another process group later."""
        run = GuardedRun(pid, alive)
        with self._lock:
            self._runs[self._next_key] = run
            self._next_key += 1
        return run

    def remove(self, run: GuardedRun) -> None:
        """Stop to guard ``run``."""
        with self._lock:
            for key, value in list(self._runs.items()):
                if value is run:
                    del self._runs[key]

    def check(self) -> GuardedRun | None:
        """One check: read the host and, when it is short of memory, stop
        the largest guarded run. Return the stopped run, or ``None``."""
        try:
            thresholds = self._thresholds()
        except Exception:
            _LOG.exception("cannot read the settings of the host memory guard")
            return None
        try:
            memory = self._read()
        except Exception:
            self._last = None
            raise
        self._last = (self._clock(), memory)
        cause = shortage(memory, thresholds)
        if not pressure_high(memory, thresholds):
            # Only a pressure reading re-arms the pressure check: a stop for
            # low available memory can come while the pressure is high.
            self._pressure_cleared = True
        now = self._clock()
        if not self._may_stop(cause, now):
            return None
        run = self._stop_largest()
        if run is None:
            return None
        self._last_stop = now
        self._pressure_cleared = False
        self.stops += 1
        _LOG.warning(
            "host memory guard: the host is short of memory (%s: %s MiB "
            "available, pressure %s); stopped the sandbox run %d with %d MiB",
            cause,
            "?" if memory.available_bytes is None else memory.available_bytes // MIB,
            memory.pressure_percent,
            run.pid,
            (run.memory_bytes or 0) // MIB,
        )
        return run

    def _may_stop(self, cause: str | None, now: float) -> bool:
        """True when the host is short of memory and the last stop does
        not hold the next one back (the cool-down, and for the pressure one
        reading below the threshold)."""
        if cause is None:
            return False
        if self._last_stop is not None and now - self._last_stop < COOLDOWN_SECONDS:
            return False
        return cause != "pressure" or self._pressure_cleared

    def _stop_largest(self) -> GuardedRun | None:
        """Stop the guarded run with the most private memory, if one has at
        least ``MIN_STOP_MB``."""
        with self._lock:
            runs = dict(self._runs)
        if not runs:
            return None
        uses = self._usage(r.pid for r in runs.values())
        by_key = {key: uses.get(run.pid, 0) for key, run in runs.items()}
        key = choose_victim(by_key)
        if key is None or not runs[key].alive():
            return None
        run = runs[key]
        run.memory_bytes = by_key[key]
        run.stopped = True
        self._kill(run.pid)
        return run

    def start(self) -> None:
        """Start the thread of the guard."""
        if self._thread is not None:
            return
        self._done.clear()
        self._thread = threading.Thread(
            target=self._loop, name="hagent-memory-guard", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        """Stop the thread and wait for it."""
        self._done.set()
        self._last = None
        if self._thread is not None:
            self._thread.join(_JOIN_SECONDS)
            self._thread = None

    def _loop(self) -> None:
        while not self._done.wait(CHECK_SECONDS):
            try:
                self.check()
            except Exception:
                _LOG.exception("the host memory guard failed one check")


def _kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)
