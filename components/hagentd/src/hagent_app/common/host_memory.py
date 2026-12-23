"""The memory that this process can use at most."""

from __future__ import annotations

import contextlib
from pathlib import Path, PurePosixPath

PROC_ROOT = Path("/proc")
CGROUP_ROOT = Path("/sys/fs/cgroup")


def _number(path: Path, field: int = 0) -> int | None:
    """One number of the first line of ``path``. The text ``max`` (cgroup v2:
    no limit) and a missing file give ``None``."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        return int(path.read_text(encoding="ascii").split()[field])
    return None


def _groups(proc: Path) -> list[PurePosixPath]:
    """The cgroup of this process and each group above it. In a container with
    its own cgroup namespace, this is only the root."""
    found = {PurePosixPath()}
    with contextlib.suppress(OSError):
        for line in (proc / "self/cgroup").read_text(encoding="utf-8").splitlines():
            ident, controllers, path = line.split(":", 2)
            if ident == "0" or "memory" in controllers.split(","):
                own = PurePosixPath(path.lstrip("/"))
                found |= {own, *own.parents}
    return sorted(found)


def memory_limit(proc: Path = PROC_ROOT, cgroup: Path = CGROUP_ROOT) -> int | None:
    """The bytes of memory of the host, or the limit of a cgroup of this
    process when that is lower. ``None`` when nothing is readable."""
    # The first line of meminfo is ``MemTotal: <number> kB``.
    total = _number(proc / "meminfo", 1)
    limits = [None if total is None else total * 1024]
    for group in _groups(proc):
        limits.append(_number(cgroup / group / "memory.max"))
        # cgroup v1 writes a huge number for "no limit".
        limits.append(_number(cgroup / "memory" / group / "memory.limit_in_bytes"))
    return min((n for n in limits if n), default=None)
