"""The processes below this one, from ``/proc``."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")


@dataclass(frozen=True, slots=True)
class Process:
    """``name`` is the short name of the kernel. The command line can hold private
    text, so nothing here reads it. ``started`` is in seconds after the boot, ``cpu``
    in seconds, and ``memory`` in bytes."""

    pid: int
    parent: int
    name: str
    state: str
    started: float
    cpu: float
    memory: int

    @property
    def ended(self) -> bool:
        """It waits only for its parent (a zombie)."""
        return self.state in "ZX"


def look(pid: int) -> Process | None:
    """The process ``pid``, or ``None`` when it is not there."""
    try:
        text = Path(f"/proc/{pid}/stat").read_bytes().decode("utf-8", "replace")
    except OSError:
        return None
    # The name can hold each character, also a space, a line end and a ")".
    head, _, tail = text.rpartition(")")
    name = "".join(c if c.isprintable() else "?" for c in head.partition("(")[2])
    fields = tail.split()
    return Process(
        pid,
        parent=int(fields[1]),
        name=name,
        state=fields[0],
        started=int(fields[19]) / TICKS,
        cpu=(int(fields[11]) + int(fields[12])) / TICKS,
        memory=int(fields[21]) * PAGE,
    )


def below(root: int) -> list[Process]:
    """Each process below ``root`` that did not end."""
    children: dict[int, list[Process]] = {}
    for path in Path("/proc").iterdir():
        if path.name.isdigit() and (found := look(int(path.name))) is not None:
            children.setdefault(found.parent, []).append(found)
    result: list[Process] = []
    left = [root]
    while left:
        for child in children.pop(left.pop(), ()):
            left.append(child.pid)
            if not child.ended:
                result.append(child)
    return result
