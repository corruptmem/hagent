"""The memory report of the app container (TASK-180).

The report reads ``/proc`` and the cgroup files. It needs no new package.
Each read is a small text file, but ``smaps_rollup`` walks the page tables of
a process, so the caller runs ``memory_report`` in a thread, never on the
event loop.

Terms:

- **RSS** (resident set size): the memory of a process that is in RAM now.
  Pages that two processes share count in both.
- **PSS** (proportional set size): RSS with each shared page divided by the
  number of processes that share it. The PSS of all processes adds up to
  the real use. The kernel shows it only to a reader with ptrace access, so
  PSS is ``null`` for the sandbox processes of other users.
- **Swap**: the memory of a process that the kernel moved to swap.
- **cgroup**: the kernel group of the container. Its ``memory.stat`` splits
  the memory of the whole container into anonymous memory (``anon``: heap
  and stacks) and file cache (``file``: pages of files, which the kernel can
  drop).
- **Pressure** (PSI, cgroup v2 ``memory.pressure``): the share of time in
  which tasks of the group waited for memory, for example for a swap-in.
  ``some`` counts the time in which at least one task waited, ``full`` the
  time in which all tasks waited. ``avg10`` is the share in percent over the
  last 10 s; ``total_usec`` is the sum since the group started.
- **Throttle** (cgroup v2 ``cpu.stat``): ``nr_throttled`` and
  ``throttled_usec`` count the periods and the time in which the CPU limit
  of the group stopped its tasks. When a stall record says "starved", these
  figures and the pressure tell a CPU limit or a swap-in from a call that
  held the GIL.

Roles of a process:

- ``app``: the app process itself.
- ``code_worker``: a process of the process tree of a code worker. The
  report gives the agent ID of the worker.
- ``sandbox``: a process that runs as the sandbox user of an agent (table
  ``sandbox_uids``) outside a code worker tree, for example a
  ``sandbox.run`` call. The report gives the agent ID.
- ``render_worker``: a template worker of the rules
  (``hagent_app.pipeline.rules.render_worker``).
- ``child``: another process below the app.
- ``other``: any other process of the container, for example the s6
  supervisor.

The report gives the process name (``comm``, at most 15 characters), never
the command line: a command line can hold paths and arguments.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

PROC_ROOT = Path("/proc")
CGROUP_ROOT = Path("/sys/fs/cgroup")
_KIB = 1024
_RENDER_MODULE = b"hagent_app.pipeline.rules.render_worker"
# The cgroup v2 files of one number each, by report key.
_V2_FILES = {
    "current_bytes": "memory.current",
    "peak_bytes": "memory.peak",
    "max_bytes": "memory.max",
    "swap_bytes": "memory.swap.current",
    "swap_max_bytes": "memory.swap.max",
}
# The keys of memory.stat (v2) in the summary, by report key.
_V2_SUMMARY = {
    "anon_bytes": "anon",
    "file_bytes": "file",
    "kernel_bytes": "kernel",
    "shmem_bytes": "shmem",
    "slab_bytes": "slab",
    "sock_bytes": "sock",
}
# The keys of memory.stat (v1) in the summary, by report key.
_V1_SUMMARY = {
    "anon_bytes": "total_rss",
    "file_bytes": "total_cache",
    "shmem_bytes": "total_shmem",
    "swap_bytes": "total_swap",
}
_V1_FILES = {
    "current_bytes": "memory.usage_in_bytes",
    "peak_bytes": "memory.max_usage_in_bytes",
    "max_bytes": "memory.limit_in_bytes",
}
# The keys of cpu.stat (v2) in the report.
_CPU_KEYS = ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec")
# cgroup v1 writes a huge number for "no limit".
_V1_NO_LIMIT = 1 << 60


@dataclass(slots=True)
class ProcessMemory:
    """The memory of one process."""

    pid: int
    ppid: int
    name: str
    role: str
    agent_id: str | None
    uid: int | None
    rss_bytes: int
    rss_anon_bytes: int | None
    rss_file_bytes: int | None
    swap_bytes: int | None
    pss_bytes: int | None
    swap_pss_bytes: int | None


@dataclass(frozen=True, slots=True)
class Owners:
    """What the app knows about its processes.

    ``worker_chains`` maps the PID of each code worker chain process (the
    outer bwrap) to the agent ID. ``sandbox_uids`` maps each outer sandbox
    UID to the agent ID.
    """

    app_pid: int
    worker_chains: Mapping[int, str]
    sandbox_uids: Mapping[int, str]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _kib_fields(text: str) -> dict[str, int]:
    """The ``Name: 123 kB`` lines of a ``/proc`` file, in bytes."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        parts = rest.split()
        if sep and len(parts) == 2 and parts[1] == "kB" and parts[0].isdigit():  # noqa: PLR2004
            found[key] = int(parts[0]) * _KIB
    return found


def _status(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if sep:
            found[key] = rest.strip()
    return found


def _int(text: str | None) -> int | None:
    if text is None:
        return None
    with contextlib.suppress(ValueError, IndexError):
        return int(text.split()[0])
    return None


def _process(proc: Path, pid: int) -> tuple[ProcessMemory, bool] | None:
    """One process, and True when it runs the render worker module."""
    base = proc / str(pid)
    status_text = _read(base / "status")
    if status_text is None:
        return None
    status = _status(status_text)
    sizes = _kib_fields(status_text)
    if "VmRSS" not in sizes:
        # A kernel thread or a zombie: no memory of its own.
        return None
    rollup_text = _read(base / "smaps_rollup")
    rollup = _kib_fields(rollup_text) if rollup_text else {}
    cmdline = b""
    with contextlib.suppress(OSError):
        cmdline = (base / "cmdline").read_bytes()
    memory = ProcessMemory(
        pid=pid,
        ppid=_int(status.get("PPid")) or 0,
        name=status.get("Name", "")[:15],
        role="other",
        agent_id=None,
        uid=_int(status.get("Uid")),
        rss_bytes=sizes["VmRSS"],
        rss_anon_bytes=sizes.get("RssAnon"),
        rss_file_bytes=sizes.get("RssFile"),
        swap_bytes=sizes.get("VmSwap"),
        pss_bytes=rollup.get("Pss"),
        swap_pss_bytes=rollup.get("SwapPss"),
    )
    return memory, _RENDER_MODULE in cmdline


def _below(pid: int, parents: Mapping[int, int], tops: Mapping[int, str]) -> str | None:
    """The value of the nearest ancestor of ``pid`` (or ``pid``) in ``tops``."""
    seen: set[int] = set()
    while pid and pid not in seen:
        if pid in tops:
            return tops[pid]
        seen.add(pid)
        pid = parents.get(pid, 0)
    return None


def scan_processes(owners: Owners, proc: Path = PROC_ROOT) -> list[ProcessMemory]:
    """The memory of each process that ``proc`` shows, with its role."""
    try:
        names = os.listdir(proc)  # noqa: PTH208 - names only
    except OSError:
        return []
    found: list[tuple[ProcessMemory, bool]] = []
    for name in names:
        if name.isdigit():
            item = _process(proc, int(name))
            if item is not None:
                found.append(item)
    parents = {p.pid: p.ppid for p, _ in found}
    app_tree = {owners.app_pid: "app"}
    for memory, render in found:
        _classify(memory, render=render, owners=owners, parents=parents, app=app_tree)
    return sorted((m for m, _ in found), key=lambda m: m.rss_bytes, reverse=True)


def _classify(
    memory: ProcessMemory,
    *,
    render: bool,
    owners: Owners,
    parents: Mapping[int, int],
    app: Mapping[int, str],
) -> None:
    if memory.pid == owners.app_pid:
        memory.role = "app"
        return
    agent = _below(memory.pid, parents, owners.worker_chains)
    if agent is not None:
        memory.role, memory.agent_id = "code_worker", agent
        return
    if memory.uid is not None and memory.uid in owners.sandbox_uids:
        memory.role, memory.agent_id = "sandbox", owners.sandbox_uids[memory.uid]
        return
    if render:
        memory.role = "render_worker"
    elif _below(memory.ppid, parents, app) is not None:
        memory.role = "child"


def _add(total: dict[str, Any], memory: ProcessMemory) -> None:
    total["processes"] += 1
    total["rss_bytes"] += memory.rss_bytes
    total["swap_bytes"] += memory.swap_bytes or 0
    if memory.pss_bytes is None:
        total["pss_complete"] = False
    else:
        total["pss_bytes"] += memory.pss_bytes


def _empty() -> dict[str, Any]:
    return {
        "processes": 0,
        "rss_bytes": 0,
        "swap_bytes": 0,
        "pss_bytes": 0,
        "pss_complete": True,
    }


def totals(processes: list[ProcessMemory]) -> dict[str, Any]:
    """The sums of all processes, of each role and of each agent."""
    whole = _empty()
    roles: dict[str, dict[str, Any]] = {}
    agents: dict[str, dict[str, Any]] = {}
    for memory in processes:
        _add(whole, memory)
        _add(roles.setdefault(memory.role, _empty()), memory)
        if memory.agent_id is not None:
            _add(agents.setdefault(memory.agent_id, _empty()), memory)
    return {
        "all": whole,
        "roles": dict(sorted(roles.items())),
        "agents": [
            {"agent_id": agent_id, **values}
            for agent_id, values in sorted(
                agents.items(), key=lambda kv: kv[1]["rss_bytes"], reverse=True
            )
        ],
    }


# ------------------------------------------------------------ cgroup


def _stat_numbers(text: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():  # noqa: PLR2004 - key value
            found[parts[0]] = int(parts[1])
    return found


def _number(text: str | None) -> int | None:
    if text is None:
        return None
    value = text.strip()
    return int(value) if value.isdigit() else None


def _own_paths(proc: Path) -> tuple[str | None, str | None]:
    """The cgroup v2 path and the cgroup v1 memory path of this process."""
    text = _read(proc / "self" / "cgroup") or ""
    v2 = v1 = None
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:  # noqa: PLR2004 - id, controllers, path
            continue
        if parts[0] == "0" and parts[1] == "":
            v2 = parts[2]
        elif "memory" in parts[1].split(","):
            v1 = parts[2]
    return v2, v1


def _candidates(root: Path, path: str | None) -> list[Path]:
    # In a cgroup namespace, the own path is "/" and the root is the group
    # of the container. Without one, the path names the group below root.
    found = []
    if path and path != "/":
        found.append(root / path.lstrip("/"))
    found.append(root)
    return found


def _pressure(text: str | None) -> dict[str, dict[str, float]] | None:
    """The ``some`` and ``full`` lines of a PSI file, or None."""
    if text is None:
        return None
    found: dict[str, dict[str, float]] = {}
    for line in text.splitlines():
        kind, *fields = line.split()
        values: dict[str, float] = {}
        for field in fields:
            key, sep, value = field.partition("=")
            if not sep:
                continue
            with contextlib.suppress(ValueError):
                values["total_usec" if key == "total" else key] = float(value)
        if kind in {"some", "full"} and values:
            found[kind] = values
    return found or None


def _cpu(text: str | None) -> dict[str, int | None] | None:
    if text is None:
        return None
    stat = _stat_numbers(text)
    return {key: stat.get(key) for key in _CPU_KEYS}


def _v2(folder: Path, stat: dict[str, int]) -> dict[str, Any]:
    report: dict[str, Any] = {"available": True, "version": 2}
    for key, name in _V2_FILES.items():
        report[key] = _number(_read(folder / name))
    for key, name in _V2_SUMMARY.items():
        report[key] = stat.get(name)
    report["memory_pressure"] = _pressure(_read(folder / "memory.pressure"))
    report["cpu"] = _cpu(_read(folder / "cpu.stat"))
    report["stat"] = stat
    return report


def _v1(folder: Path, stat: dict[str, int]) -> dict[str, Any]:
    report: dict[str, Any] = {"available": True, "version": 1}
    for key, name in _V1_FILES.items():
        report[key] = _number(_read(folder / name))
    if (report["max_bytes"] or 0) >= _V1_NO_LIMIT:
        report["max_bytes"] = None
    for key, name in _V1_SUMMARY.items():
        report[key] = stat.get(name)
    # cgroup v1 has no pressure file, and cpu.stat is in another controller.
    report["memory_pressure"] = None
    report["cpu"] = None
    report["stat"] = stat
    return report


def cgroup_report(proc: Path = PROC_ROOT, cgroup: Path = CGROUP_ROOT) -> dict[str, Any]:
    """The memory figures of the container cgroup.

    It tries cgroup v2 first, then the v1 memory controller. When it finds
    neither, the report is ``{"available": false, "reason": ...}``.
    """
    v2_path, v1_path = _own_paths(proc)
    for folder in _candidates(cgroup, v2_path):
        text = _read(folder / "memory.stat")
        if text is not None and (folder / "memory.current").exists():
            return _v2(folder, _stat_numbers(text))
    for folder in _candidates(cgroup / "memory", v1_path):
        text = _read(folder / "memory.stat")
        if text is not None:
            return _v1(folder, _stat_numbers(text))
    return {
        "available": False,
        "reason": "no memory.stat of the container cgroup is readable",
    }


def memory_report(
    owners: Owners, proc: Path = PROC_ROOT, cgroup: Path = CGROUP_ROOT
) -> dict[str, Any]:
    """The full report: each process, the sums and the cgroup figures."""
    processes = scan_processes(owners, proc)
    return {
        "processes": [asdict(p) for p in processes],
        "totals": totals(processes),
        "cgroup": cgroup_report(proc, cgroup),
    }
