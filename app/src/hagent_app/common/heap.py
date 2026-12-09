"""The return of free heap memory to the system (TASK-192).

Terms:

- **glibc**: the C library of the app image (Debian). Its ``malloc``
  serves each allocation of Python and of the C extensions that is larger
  than 512 bytes.
- **Free-held memory**: heap memory that the app freed but that glibc keeps
  in its free lists. The kernel still counts it in the RSS of the process.
  glibc gives memory back by itself only from the top of a heap. One live
  block above a free area keeps the whole area in the RSS.
- **Trim**: the glibc call ``malloc_trim(0)``. It gives each free page of
  each heap back to the kernel (``madvise``), also in the middle of a heap.

A code turn parses and writes the whole conversation history (the
snapshot files). The transient peak of a turn grows with the history. After
the turn the memory is free again, but glibc keeps it: the RSS of the app
grows to the peak of the largest turn and stays there. A soak test (three
code agents, 450 turns) showed 241 MB to 469 MB RSS with 65 MB in use, and
281 MB after one trim. So the turn runner trims after each turn.

A trim takes some milliseconds for each 100 MB of free-held memory and
holds the lock of each heap while it runs. ``HeapTrim`` runs it in a
thread, and runs at most one trim at a time. A call during a trim does not
start a second trim. It marks the running trim, and that trim runs once
more when it ends: the turn can free its memory after the start of the
running trim.

With a C library other than glibc (no ``malloc_trim``), a trim does
nothing.

``heap_report`` gives the figures of ``mallinfo2`` (glibc 2.33 or later)
for the memory report of the diagnostics: the memory in use, the
free-held memory and the large blocks that glibc maps on their own. A
growth of the RSS with ``in_use_bytes`` flat is free-held memory, not a
leak of live objects.
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import logging
from collections.abc import Callable
from typing import Any

_LOG = logging.getLogger(__name__)


class _Mallinfo2(ctypes.Structure):
    """``struct mallinfo2`` of glibc: each field is a ``size_t``."""

    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena",
            "ordblks",
            "smblks",
            "hblks",
            "hblkhd",
            "usmblks",
            "fsmblks",
            "uordblks",
            "fordblks",
            "keepcost",
        )
    ]


def _libc() -> ctypes.CDLL | None:
    """The C library. The glibc name comes first: ``find_library`` runs
    ``ldconfig`` and can find nothing in a small image."""
    for name in ("libc.so.6", ctypes.util.find_library("c")):
        if name is None:
            continue
        try:
            # CDLL (not PyDLL) releases the GIL during each call.
            return ctypes.CDLL(name)
        except OSError:
            continue
    return None


_LIBC = _libc()


def _load_info() -> Callable[[], _Mallinfo2] | None:
    """The ``mallinfo2`` function of glibc, or ``None``."""
    info = getattr(_LIBC, "mallinfo2", None)
    if info is None:
        return None
    info.argtypes = []
    info.restype = _Mallinfo2
    return info  # type: ignore[no-any-return]


def _load_trim() -> Callable[[int], int] | None:
    """The ``malloc_trim`` function of glibc, or ``None``."""
    trim = getattr(_LIBC, "malloc_trim", None)
    if trim is None:
        return None
    trim.argtypes = [ctypes.c_size_t]
    trim.restype = ctypes.c_int
    return trim  # type: ignore[no-any-return]


_TRIM = _load_trim()
_INFO = _load_info()


def trim_heap() -> bool:
    """Give the free pages of each heap back to the kernel. Return True
    when glibc released memory. It blocks: call it in a thread."""
    if _TRIM is None:
        return False
    return bool(_TRIM(0))


class HeapTrim:
    """At most one trim at a time, in a thread (module docstring)."""

    def __init__(self, trim: Callable[[], bool] = trim_heap) -> None:
        self._trim = trim
        self._running = False
        # A call came during the running trim: trim once more after it.
        self._again = False
        self.count = 0

    async def __call__(self) -> None:
        """Trim the heap now. While a trim runs, mark it to run once more
        and return."""
        if self._running:
            self._again = True
            return
        self._running = True
        try:
            again = True
            while again:
                self._again = False
                await self._trim_once()
                again = self._again
        finally:
            # A cancel of the caller ends the wait, but not the thread of
            # the trim. A new call can then start a second trim while the
            # first one still runs. glibc locks each heap, so this is safe.
            self._running = False

    async def _trim_once(self) -> None:
        try:
            released = await asyncio.to_thread(self._trim)
            self.count += 1
            _LOG.debug("heap trim: memory released: %s", released)
        except Exception:
            _LOG.exception("the heap trim failed")


# The trim of the app process: one for all turn runners.
HEAP_TRIM = HeapTrim()


def heap_report(trim: HeapTrim = HEAP_TRIM) -> dict[str, Any]:
    """The glibc heap figures of the app process (module docstring). It
    locks each heap for a moment: call it in a thread."""
    if _INFO is None:
        return {"available": False, "trims": trim.count}
    info = _INFO()
    return {
        "available": True,
        "heap_bytes": info.arena,
        "in_use_bytes": info.uordblks,
        "free_bytes": info.fordblks,
        "mapped_bytes": info.hblkhd,
        "trims": trim.count,
    }
