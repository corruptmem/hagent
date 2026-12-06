"""The Python allocation sites of the app process (TASK-180).

``tracemalloc`` (standard library) records the source line of each Python
memory allocation. It costs memory and CPU time, so it is off by default.
The operator turns it on through the API. A restart turns it off again.

Each report compares the traced memory with a **baseline**: the size and
the count of each allocation site at the previous report (or at the start
of the trace, before the first report). The report gives two lists:

- ``largest``: the source lines that hold the most traced memory now.
- ``growth``: the source lines whose memory grew most since the previous
  report. A cache that fills once grows in one report only. A leak grows in
  each report. ``since`` gives the time of the baseline.

The baseline keeps only the grouped figures (one entry per site), not the
snapshot. A snapshot holds one entry per live trace, and after some hours
that can be 100 MB or more.

tracemalloc sees only the memory that Python allocates after the start.
It does not see the memory of C libraries that allocate without Python
(for example SQLite caches), or of other processes.

A snapshot holds the GIL while it copies the traces: with many traces it
can take a second or more, and the event loop stalls for that time. The
stall watch then reports it. The snapshot also needs memory for a copy of
the traces while the report runs.

``AllocationTrace`` stops only a trace that it started. When another user
started tracemalloc (for example ``PYTHONTRACEMALLOC``), the trace stays on.
"""

from __future__ import annotations

import threading
import tracemalloc
from datetime import UTC, datetime
from typing import Any

# The grouped figures of one snapshot: (size, count) for each site.
type _Grouped = dict[tracemalloc.Traceback, tuple[int, int]]

MIN_FRAMES = 1
MAX_FRAMES = 25
DEFAULT_FRAMES = 1
MAX_TOP = 50
_SITE_MARKERS = ("/site-packages/", "/src/", "/lib/python")
_FILTERS = (
    tracemalloc.Filter(inclusive=False, filename_pattern=tracemalloc.__file__),
    tracemalloc.Filter(
        inclusive=False, filename_pattern="<frozen importlib._bootstrap>"
    ),
    tracemalloc.Filter(
        inclusive=False, filename_pattern="<frozen importlib._bootstrap_external>"
    ),
    tracemalloc.Filter(inclusive=False, filename_pattern="<unknown>"),
)


def _short(filename: str) -> str:
    """The file name from the package folder on, without the install path."""
    for marker in _SITE_MARKERS:
        _, sep, rest = filename.rpartition(marker)
        if sep:
            return rest
    return filename


def _where(trace: tracemalloc.Traceback) -> str:
    frame = trace[0]
    return f"{_short(frame.filename)}:{frame.lineno}"


def _stack(trace: tracemalloc.Traceback) -> list[str]:
    return [f"{_short(frame.filename)}:{frame.lineno}" for frame in trace]


class AllocationTrace:
    """Start, stop and report tracemalloc. See the module text."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._baseline: _Grouped | None = None
        self._since: datetime | None = None
        self._frames = DEFAULT_FRAMES
        # True when this object started the trace, so that it may stop it.
        self._owned = False

    @property
    def enabled(self) -> bool:
        """True while tracemalloc traces."""
        return tracemalloc.is_tracing()

    @property
    def owned(self) -> bool:
        """True when this object started the running trace."""
        return self._owned and tracemalloc.is_tracing()

    def enable(self, frames: int | None = None) -> None:
        """Start tracing and take the baseline.

        With no ``frames``, a running trace keeps its frame count. A second
        call does nothing, except that a new frame count restarts the trace.
        """
        if frames is not None and not MIN_FRAMES <= frames <= MAX_FRAMES:
            msg = f"frames must be {MIN_FRAMES} to {MAX_FRAMES}"
            raise ValueError(msg)
        with self._lock:
            if tracemalloc.is_tracing():
                current = tracemalloc.get_traceback_limit()
                if frames is None or frames == current:
                    self._frames = current
                    if self._baseline is None:
                        self._baseline = _grouped(self._snapshot())
                        self._since = datetime.now(UTC)
                    return
            frames = DEFAULT_FRAMES if frames is None else frames
            tracemalloc.stop()
            tracemalloc.start(frames)
            self._owned = True
            self._frames = frames
            self._baseline = _grouped(self._snapshot())
            self._since = datetime.now(UTC)

    def disable(self) -> None:
        """Drop the baseline. Stop the trace and drop the traces when this
        object started the trace."""
        with self._lock:
            if self._owned:
                tracemalloc.stop()
                self._owned = False
            self._baseline = None
            self._since = None

    @staticmethod
    def _snapshot() -> tracemalloc.Snapshot:
        return tracemalloc.take_snapshot().filter_traces(_FILTERS)

    def status(self) -> dict[str, Any]:
        """The state of the trace. It takes no snapshot."""
        if not tracemalloc.is_tracing():
            return {
                "enabled": False,
                "frames": None,
                "since": None,
                "traced_bytes": None,
                "traced_peak_bytes": None,
                "overhead_bytes": None,
            }
        current, peak = tracemalloc.get_traced_memory()
        return {
            "enabled": True,
            "frames": tracemalloc.get_traceback_limit(),
            "since": None if self._since is None else self._since.isoformat(),
            "traced_bytes": current,
            "traced_peak_bytes": peak,
            "overhead_bytes": tracemalloc.get_tracemalloc_memory(),
        }

    def report(self, top: int) -> dict[str, Any]:
        """The status, with the largest and the fastest-growing sites.

        The report then keeps the grouped figures as the next baseline. It
        takes a snapshot, so run it in a thread (see the module text).
        """
        top = max(1, min(top, MAX_TOP))
        with self._lock:
            status = self.status()
            if not status["enabled"]:
                return {**status, "largest": [], "growth": []}
            stats = self._snapshot().statistics("traceback")
            baseline = self._baseline or {}
            self._baseline = {s.traceback: (s.size, s.count) for s in stats}
            self._since = datetime.now(UTC)
        stack = self._frames > 1
        largest = [
            {
                "where": _where(stat.traceback),
                "size_bytes": stat.size,
                "count": stat.count,
                "stack": _stack(stat.traceback) if stack else None,
            }
            for stat in stats[:top]
        ]
        diffs = []
        for stat in stats:
            size, count = baseline.get(stat.traceback, (0, 0))
            if stat.size > size:
                diffs.append((stat.size - size, stat.count - count, stat))
        diffs.sort(key=lambda d: d[0], reverse=True)
        growth = [
            {
                "where": _where(stat.traceback),
                "size_bytes": stat.size,
                "size_diff_bytes": size_diff,
                "count_diff": count_diff,
                "stack": _stack(stat.traceback) if stack else None,
            }
            for size_diff, count_diff, stat in diffs[:top]
        ]
        return {**status, "largest": largest, "growth": growth}


def _grouped(snapshot: tracemalloc.Snapshot) -> _Grouped:
    return {s.traceback: (s.size, s.count) for s in snapshot.statistics("traceback")}
