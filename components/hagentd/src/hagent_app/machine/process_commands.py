"""Fixed programs that run inside the machine's PID namespace."""

from __future__ import annotations

import re
from collections.abc import Sequence

_PYTHON = ("/usr/bin/python3", "-I", "-S", "-c")
_COMMON = r"""
import os, signal, sys, time


def read(path, limit):
    with open(path, "rb") as f:
        return f.read(limit)


def unit_of(pid):
    path = read(f"/proc/{pid}/cgroup", 1024).decode("utf8", "replace").strip()
    return next(
        (part for part in reversed(path.split("/")) if part.endswith(".service")),
        "",
    )


def stat(pid):
    raw = read(f"/proc/{pid}/stat", 1024)
    head, _, rest = raw.rpartition(b")")
    fields = rest.split()
    if fields[0] in (b"Z", b"X"):
        raise ProcessLookupError
    return (
        int(fields[19]),
        int(fields[1]),
        int(fields[11]) + int(fields[12]),
        int(fields[21]),
        head.partition(b"(")[2].decode("utf8", "replace"),
    )
"""

# Only the root identity crosses the API. Pin the root before walking the
# current descendants. Keep descriptors across reparenting after TERM.
STOP = (
    *_PYTHON,
    _COMMON
    + r"""
unit = sys.argv[1]
root, start, parent = map(int, sys.argv[2].split(":"))
if root <= 1 or parent <= 1:
    sys.exit(2)


def pin(pid, identity):
    fd = os.pidfd_open(pid)
    try:
        if stat(pid)[:2] != identity or unit_of(pid) != unit:
            raise ProcessLookupError
    except OSError:
        os.close(fd)
        raise
    return fd


try:
    targets = {root: pin(root, (start, parent))}
except (ProcessLookupError, FileNotFoundError):
    sys.exit(2)


def collect():
    children = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            pid = int(name)
            try:
                born, owner = stat(pid)[:2]
            except OSError:
                continue
            children.setdefault(owner, []).append((pid, born))
    queue = list(targets)
    for owner in queue:
        try:
            signal.pidfd_send_signal(targets[owner], 0)
        except (ProcessLookupError, FileNotFoundError):
            continue
        for pid, born in children.get(owner, ()):
            if pid in targets:
                continue
            try:
                targets[pid] = pin(pid, (born, owner))
                queue.append(pid)
            except (ProcessLookupError, FileNotFoundError):
                pass


for sig in (signal.SIGTERM, signal.SIGKILL):
    if sig == signal.SIGKILL:
        time.sleep(1)
    collect()
    for pid, fd in reversed(targets.items()):
        try:
            if unit_of(pid) == unit:
                signal.pidfd_send_signal(fd, sig)
        except (ProcessLookupError, FileNotFoundError):
            pass
""",
)


def is_stop(command: Sequence[str]) -> bool:
    return (
        len(command) == len(STOP) + 2
        and tuple(command[:-2]) == STOP
        and bool(re.fullmatch(r"[A-Za-z0-9_.@-]{1,247}\.service", command[-2]))
        and bool(
            re.fullmatch(r"[1-9][0-9]{0,6}:[0-9]{1,16}:[1-9][0-9]{0,6}", command[-1])
        )
    )


# The read has no arguments from the caller. The short form for Stop skips
# every optional lookup. A slow unit file must not cost the process list.
_SCAN = (
    _COMMON
    + r"""
import json

# lxcfs can give /proc/uptime relative to the container. CLOCK_BOOTTIME
# uses the same origin as field 22 of stat.
import heapq

heap = []
own = os.getpid()
for entry in os.scandir("/proc"):
    if not entry.name.isdigit() or int(entry.name) == own:
        continue
    pid = int(entry.name)
    try:
        started, parent, ticks, pages, name = stat(pid)
        unit = unit_of(pid)
        cmd = read(entry.path + "/cmdline", 1200).decode("utf8", "replace")
        if stat(pid)[0] == started:
            row = dict(
                pid=pid,
                started=started,
                parent=parent,
                ticks=ticks,
                pages=pages,
                name=name,
                unit=unit,
                cmd=cmd,
            )
            rank = (bool(unit), parent == 1, started, pid)
            heapq.heappush(heap, (rank, row))
            if len(heap) > 5001:
                heapq.heappop(heap)
    except OSError:
        pass
more = len(heap) > 5000
if more:
    heapq.heappop(heap)
rows = sorted((item[1] for item in heap), key=lambda row: row["pid"])
data = dict(
    rows=rows, more=more, uptime=int(time.clock_gettime(time.CLOCK_BOOTTIME) * 100)
)
"""
)
SCAN = (*_PYTHON, _SCAN + "print(json.dumps(data,ensure_ascii=False))")
SNAPSHOT = (
    *_PYTHON,
    _SCAN
    + r"""
def timeout(*args):
    raise TimeoutError


def details():
    sockets = {}
    for table in ("tcp", "tcp6"):
        try:
            lines = read("/proc/1/net/" + table, 65536).splitlines()[1:]
        except OSError:
            if table == "tcp":
                return
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 10 or fields[3] != b"0A":
                continue
            address, _, port = fields[1].partition(b":")
            if address in (
                b"00000000",
                b"0100007F",
                b"0" * 32,
                b"0000000000000000FFFF00000100007F",
            ):
                sockets["socket:[" + fields[9].decode() + "]"] = int(port, 16)
    data["listening"] = sorted(set(sockets.values()))
    if sockets:
        for row in rows:
            if not row["unit"]:
                continue
            try:
                ports = set()
                with os.scandir("/proc/%d/fd" % row["pid"]) as files:
                    for file in files:
                        try:
                            port = sockets.get(os.readlink(file.path))
                        except FileNotFoundError:
                            continue
                        if port:
                            ports.add(port)
                if ports and stat(row["pid"])[0] == row["started"]:
                    row["ports"] = sorted(ports)
            except TimeoutError:
                raise
            except OSError:
                pass
    descriptions = data["descriptions"] = {}
    for unit in {row["unit"] for row in rows if row["unit"]}:
        template = unit.partition("@")[0] + "@.service"
        for name in (unit, template) if "@" in unit else (unit,):
            for base in ("/etc", "/run", "/usr/lib"):
                try:
                    raw = read(base + "/systemd/system/" + name, 8192)
                except TimeoutError:
                    raise
                except OSError:
                    continue
                section = False
                for line in raw.splitlines():
                    line = line.strip()
                    if line.startswith(b"["):
                        section = line == b"[Unit]"
                    key, eq, value = line.partition(b"=")
                    if section and eq and key.strip() == b"Description":
                        descriptions[unit] = value.strip().decode(
                            "utf8", "replace"
                        )[:101]
                        break
                break
            else:
                continue
            break


signal.signal(signal.SIGALRM, timeout)
signal.setitimer(signal.ITIMER_REAL, 0.5)
try:
    details()
except (OSError, ValueError):
    pass
finally:
    signal.setitimer(signal.ITIMER_REAL, 0)
print(json.dumps(data, ensure_ascii=False))
""",
)
