"""The one fixed command for a stop. Run inside the machine's PID namespace.

Pin each identity before checking it. After TERM a child can lose its parent,
so KILL uses the same open descriptors. Never signal a numeric PID directly.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

STOP = (
    "/usr/bin/python3",
    "-I",
    "-S",
    "-c",
    """
import os, signal, sys, time
from pathlib import Path

group = ("0::/system.slice/" + sys.argv[1] + "\\n").encode()
targets = {}
for arg in sys.argv[2:]:
    pid, start, parent = map(int, arg.split(":"))
    if pid <= 1 or parent <= 1 or (targets and parent not in targets):
        sys.exit(2)
    fd = os.pidfd_open(pid)
    proc = Path("/proc") / str(pid)
    fields = (proc / "stat").read_bytes().rpartition(b")")[2].split()
    if int(fields[19]) != start or int(fields[1]) != parent:
        sys.exit(2)
    if (proc / "cgroup").read_bytes() != group:
        sys.exit(2)
    targets[pid] = fd
for sig in (signal.SIGTERM, signal.SIGKILL):
    if sig == signal.SIGKILL:
        time.sleep(1)
    for pid, fd in reversed(targets.items()):
        try:
            if Path(f"/proc/{pid}/cgroup").read_bytes() == group:
                signal.pidfd_send_signal(fd, sig)
        except (ProcessLookupError, FileNotFoundError):
            pass
""",
)


def is_stop(command: Sequence[str]) -> bool:
    return (
        len(STOP) + 2 <= len(command) <= len(STOP) + 401
        and tuple(command[: len(STOP)]) == STOP
        and bool(re.fullmatch(r"[A-Za-z0-9_.@-]{1,247}\.service", command[len(STOP)]))
        and all(
            re.fullmatch(r"[1-9][0-9]{0,6}:[0-9]{1,16}:[1-9][0-9]{0,6}", arg)
            for arg in command[len(STOP) + 1 :]
        )
    )
