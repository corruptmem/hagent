"""The Python allocation sites of the app process (TASK-180).

``tracemalloc`` (standard library) records the source line of each Python
memory allocation. It costs memory and CPU time, so it is off by default.
The operator turns it on through the API. A restart turns it off again.

When tracing starts, ``AllocationTrace`` takes a **baseline**: a snapshot of
the traced memory at that time. The report then gives two lists:

- ``largest``: the source lines that hold the most traced memory now.
- ``growth``: the source lines whose memory grew most since the baseline.
  This list locates a leak.

tracemalloc sees only the memory that Python allocates after the start.
It does not see the memory of C libraries that allocate without Python
(for example SQLite caches), or of other processes.

A snapshot holds the GIL while it copies the traces: with many traces it
can take a second or more, and the event loop stalls for that time. The
stall watch then reports it.
"""

from __future__ import annotations

import threading
import tracemalloc
from datetime import UTC, datetime
from typing import Any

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
        self._baseline: tracemalloc.Snapshot | None = None
        self._since: datetime | None = None
        self._frames = DEFAULT_FRAMES

    @property
    def enabled(self) -> bool:
        """True while tracemalloc traces."""
        return tracemalloc.is_tracing()

    def enable(self, frames: int = DEFAULT_FRAMES) -> None:
        """Start tracing and take the baseline. A second call does nothing,
        except that a new frame count restarts the trace."""
        if not MIN_FRAMES <= frames <= MAX_FRAMES:
            msg = f"frames must be {MIN_FRAMES} to {MAX_FRAMES}"
            raise ValueError(msg)
        with self._lock:
            if tracemalloc.is_tracing() and frames == self._frames:
                if self._baseline is None:
                    self._baseline = self._snapshot()
                    self._since = datetime.now(UTC)
                return
            tracemalloc.stop()
            tracemalloc.start(frames)
            self._frames = frames
            self._baseline = self._snapshot()
            self._since = datetime.now(UTC)

    def disable(self) -> None:
        """Stop tracing and drop the traces."""
        with self._lock:
            tracemalloc.stop()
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

        It takes a snapshot, so run it in a thread (see the module text).
        """
        top = max(1, min(top, MAX_TOP))
        with self._lock:
            status = self.status()
            if not status["enabled"]:
                return {**status, "largest": [], "growth": []}
            snapshot = self._snapshot()
            baseline = self._baseline
        largest = [
            {
                "where": _where(stat.traceback),
                "size_bytes": stat.size,
                "count": stat.count,
                "stack": _stack(stat.traceback) if self._frames > 1 else None,
            }
            for stat in snapshot.statistics("traceback")[:top]
        ]
        growth: list[dict[str, Any]] = []
        if baseline is not None:
            diffs = [
                d for d in snapshot.compare_to(baseline, "traceback") if d.size_diff > 0
            ]
            growth = [
                {
                    "where": _where(diff.traceback),
                    "size_bytes": diff.size,
                    "size_diff_bytes": diff.size_diff,
                    "count_diff": diff.count_diff,
                    "stack": _stack(diff.traceback) if self._frames > 1 else None,
                }
                for diff in diffs[:top]
            ]
        return {**status, "largest": largest, "growth": growth}
