"""What a machine uses, and its real limits, for the stand-in for Incus.

The kernel counts for the **cgroup** of the container: the group of all its processes.
The container sees its own group in ``/sys/fs/cgroup``, read-only. This needs version 2
of the cgroups.

The files of a machine are in memory (compose.yaml, ``tmpfs``). So one limit holds for
its files and its programs together, and it is the limit of the disk too.

A value that the kernel does not give is ``None``. Nothing here is a guess.

Only the standard library: it runs with the Python of the machine.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

CGROUP = Path("/sys/fs/cgroup")
# The folders that an agent can write to: ``tmpfs`` in compose.yaml.
FOLDERS = ("/srv", "/root", "/home", "/opt", "/var", "/run", "/tmp")  # noqa: S108

type Json = dict[str, Any]


class Use:
    """The numbers of this machine."""

    def __init__(
        self, cgroup: Path = CGROUP, folders: Sequence[str | Path] = FOLDERS
    ) -> None:
        self._cgroup = cgroup
        self._folders = folders
        self._kills_before = 0

    def begin(self) -> None:
        """The machine starts. The container runs on after a stop, and Incus counts
        the killed processes from the start of the machine."""
        self._kills_before = self._kills() or 0

    def limits(self) -> Json:
        """The limits of the kernel. ``memory`` and ``disk`` are in bytes, ``cpu`` is
        the time and the period in microseconds."""
        memory = _number(self._read("memory.max"))
        time, _, period = self._read("cpu.max").partition(" ")
        cpu = [_number(time), _number(period)]
        # With swap, the files can take more than the limit of the memory.
        swap = _number(self._read("memory.swap.max"))
        return {
            "memory": memory,
            "cpu": None if None in cpu else cpu,
            "disk": memory if swap == 0 else None,
        }

    def now(self) -> Json:
        """The use now. ``cpu`` is the time of all processes in nanoseconds."""
        micro = self._field("cpu.stat", "usage_usec")
        kills = self._kills()
        return {
            "cpu": None if micro is None else micro * 1000,
            "memory": _number(self._read("memory.current")),
            "disk": self._disk(),
            "oom_kills": None if kills is None else max(kills - self._kills_before, 0),
        }

    def _disk(self) -> int | None:
        try:
            facts = [os.statvfs(folder) for folder in self._folders]
        except OSError:
            return None
        return sum((f.f_blocks - f.f_bfree) * f.f_frsize for f in facts)

    def _kills(self) -> int | None:
        return self._field("memory.events", "oom_kill")

    def _read(self, name: str) -> str:
        try:
            return (self._cgroup / name).read_text().strip()
        except OSError:
            return ""

    def _field(self, name: str, key: str) -> int | None:
        """The value of a line ``<key> <value>``."""
        for line in self._read(name).splitlines():
            found, _, value = line.partition(" ")
            if found == key:
                return _number(value)
        return None


def _number(text: str) -> int | None:
    """The number, or ``None`` for ``max`` (no limit) and for no text."""
    return int(text) if text.isascii() and text.isdigit() else None
