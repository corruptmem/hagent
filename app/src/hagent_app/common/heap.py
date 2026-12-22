"""The heap figures of the app process (TASK-192).

Terms:

- **glibc**: the C library of the app image (Debian). Its ``malloc``
  serves each allocation of Python and of the C extensions that is larger
  than 512 bytes.
- **Free-held memory**: heap memory that the app freed but that glibc keeps
  in its free lists. The kernel still counts it in the RSS of the process.
  glibc gives memory back by itself only from the top of a heap. One live
  block above a free area keeps the whole area in the RSS.

``heap_report`` gives the figures of ``mallinfo2`` (glibc 2.33 or later)
for the memory report of the diagnostics: the memory in use, the
free-held memory and the large blocks that glibc maps on their own. A
growth of the RSS with ``in_use_bytes`` flat is free-held memory, not a
leak of live objects.
"""

from __future__ import annotations

import ctypes
import ctypes.util
from collections.abc import Callable
from typing import Any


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


_INFO = _load_info()


def heap_report() -> dict[str, Any]:
    """The glibc heap figures of the app process (module docstring). It
    locks each heap for a moment: call it in a thread."""
    if _INFO is None:
        return {"available": False}
    info = _INFO()
    return {
        "available": True,
        "heap_bytes": info.arena,
        "in_use_bytes": info.uordblks,
        "free_bytes": info.fordblks,
        "mapped_bytes": info.hblkhd,
    }
