"""The notes that name the limit a sandbox run hit (TASK-187).

A run that hits a limit fails in a way that does not always name the
limit: a fork gets EAGAIN, an allocation gets ENOMEM, a Rust program
panics. So the result of the run gets one short note for the limit. The
note names the limit, the setting and its value, the observed use where the
launcher saw it, and what the code can change.

The wording of each note is constant. Only the numbers change. So the
notes keep the prompt cache of the model stable, and a model can learn
them.

Sources of the limit, most certain first:

- ``limit`` of the run: a kernel signal (SIGXCPU, SIGXFSZ, SIGKILL) or a
  stop of the app (wall time, output, run memory).
- ``limit_hint``: the error text of the run (EAGAIN of a fork,
  ``MemoryError``, ``File too large``). The code can write such text
  itself, and some texts also come from other errors. So the note says
  "from the error text" and "probably".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from hagent_app.sandbox.launcher import BWRAP_PROCESSES, MIB


@dataclass(frozen=True, slots=True)
class NoteValues:
    """The values that the notes name.

    - ``processes``, ``memory_mb``, ``run_memory_mb``, ``cpu_seconds``,
      ``wall_seconds``, ``output_kb``: the effective limits of the run.
    - ``file_bytes``: the file size limit of the run.
    - ``reserved_tasks``: the tasks of the same outer UID that the process
      limit of the run also holds (the live worker of a code agent).
    - ``peak_tasks``, ``peak_rss_bytes``: the peaks that the launcher saw,
      or ``None``. ``peak_tasks`` includes the processes of bwrap.
    - ``memory_setting``, ``processes_setting``: the settings that the
      address space note and the process note name. A one-off worker
      (TASK-190) takes its address space limit from
      ``sandbox.run_memory_mb`` and its thread limit from
      ``worker.processes``.
    """

    processes: int
    memory_mb: int
    run_memory_mb: int
    cpu_seconds: int
    wall_seconds: int
    output_kb: int
    file_bytes: int
    reserved_tasks: int = 0
    peak_tasks: int | None = None
    peak_rss_bytes: int | None = None
    memory_setting: str = "sandbox.memory_mb"
    processes_setting: str = "sandbox.processes"


def _mib(value: int) -> int:
    return (value + MIB - 1) // MIB


def _seen_tasks(values: NoteValues) -> str:
    if values.peak_tasks is None:
        return ""
    return f"; the most tasks seen: {max(values.peak_tasks - BWRAP_PROCESSES, 0)}"


def _seen_memory(values: NoteValues) -> str:
    if values.peak_rss_bytes is None:
        return ""
    return f"; the most private memory seen: {_mib(values.peak_rss_bytes)} MiB"


_HINT = " (from the error text)"


def _reached(source: str) -> str:
    """The verb of a note: a hint is not certain."""
    return "probably reached" if source else "reached"


def _processes(values: NoteValues, source: str) -> str:
    reserved = ""
    if values.reserved_tasks > 0:
        reserved = (
            f", plus room for {values.reserved_tasks} tasks of other "
            "processes of this agent"
        )
    return (
        f"limit processes{source}: the run {_reached(source)} its task limit of "
        f"{values.processes} tasks ({values.processes_setting}; each thread counts as "
        f"a task){reserved}{_seen_tasks(values)}. Run fewer commands or "
        "workers at once, or start fewer threads (for example rg -j 2, "
        "pytest -n 2)."
    )


def _memory(values: NoteValues, source: str) -> str:
    if not source:
        return (
            f"limit memory: the processes of the run used more than "
            f"{values.run_memory_mb} MiB of private memory in RAM and swap "
            f"(sandbox.run_memory_mb), so the run stopped"
            f"{_seen_memory(values)}. Process the data in parts, or run "
            "fewer processes at once."
        )
    return (
        f"limit memory{source}: a process {_reached(source)} its address space "
        "limit of "
        f"{values.memory_mb} MiB ({values.memory_setting}){_seen_memory(values)}. "
        "Process the data in parts, or start fewer threads: each thread "
        "stack uses address space."
    )


def _file_size(values: NoteValues, source: str) -> str:
    return (
        f"limit file_size{source}: a file {_reached(source)} the file size "
        "limit of "
        f"{_mib(values.file_bytes)} MiB (the free quota, at most 64 MiB). "
        "Write smaller files, or remove files first."
    )


def _cpu_time(values: NoteValues, _source: str) -> str:
    return (
        f"limit cpu_time: a process used its CPU time of "
        f"{values.cpu_seconds} s (sandbox.cpu_seconds), so it stopped. Do "
        "less work in one process, or split the work over more commands."
    )


def _wall_time(values: NoteValues, _source: str) -> str:
    return (
        f"limit wall_time: the run passed its wall time of "
        f"{values.wall_seconds} s (sandbox.wall_seconds, or the shorter "
        "timeout of the call), so it stopped. Split long work into shorter "
        "commands."
    )


def _output(values: NoteValues, _source: str) -> str:
    return (
        f"limit output: the output passed {values.output_kb} KiB on one "
        "stream (sandbox.output_kb), so the run stopped. Write large output "
        "to a file and read parts of it."
    )


def _killed(values: NoteValues, _source: str) -> str:
    return (
        "limit killed: the kernel stopped a process with SIGKILL: the CPU "
        f"hard limit ({values.cpu_seconds} s, sandbox.cpu_seconds) or the "
        f"out-of-memory killer{_seen_memory(values)}. Use less memory or "
        "less CPU time in one process."
    )


def _host_memory(values: NoteValues, _source: str) -> str:
    return (
        "limit host_memory: the host was short of memory, so the app stopped "
        "the sandbox run with the most memory: this run"
        f"{_seen_memory(values)}. The cause can be other runs or programs "
        "on the host. Process the data in parts, or try again later."
    )


_NOTES: dict[str, Callable[[NoteValues, str], str]] = {
    "processes": _processes,
    "memory": _memory,
    "file_size": _file_size,
    "cpu_time": _cpu_time,
    "wall_time": _wall_time,
    "output": _output,
    "killed": _killed,
    "host_memory": _host_memory,
}
# The limits that have a note here. The others (quota, entries, disk) have
# their own notes in the service.
NOTED_LIMITS = frozenset(_NOTES)
# The limits that the error text of a run can suggest (``limit_hint``).
_HINTED = frozenset({"processes", "memory", "file_size"})


def limit_note(limit: str | None, hint: str | None, values: NoteValues) -> str | None:
    """The note for the limit that a run hit, or ``None``.

    ``limit`` is the ``limit`` of the run, ``hint`` its ``limit_hint``. The
    quota, entry and disk limits have their own notes in the service, so
    this function gives none for them.
    """
    if limit is None:
        if hint not in _HINTED:
            return None
        return _NOTES[hint](values, _HINT)
    build = _NOTES.get(limit)
    return None if build is None else build(values, "")


# The stop reasons of a worker (``code/worker.py``) and the note of each
# one (TASK-190): the name of the note, and whether the reason is a hint. A
# worker names ``memory_limit``, ``processes`` and ``file_size`` also from
# the error text of a dead worker, so these notes say "probably".
_WORKER_LIMITS: dict[str, tuple[str, str]] = {
    "timeout": ("wall_time", ""),
    "cpu_limit": ("cpu_time", ""),
    "start_cpu": ("cpu_time", ""),
    "memory_limit": ("memory", _HINT),
    "processes": ("processes", _HINT),
    "file_size": ("file_size", _HINT),
    "host_memory": ("host_memory", ""),
}


def worker_limit_note(limit: str | None, values: NoteValues) -> str | None:
    """The note for the stop reason ``limit`` of a worker, or ``None``.

    The wording is the wording of the notes of a sandbox run.
    """
    if limit is None or limit not in _WORKER_LIMITS:
        return None
    name, source = _WORKER_LIMITS[limit]
    return _NOTES[name](values, source)


def wait_note(seconds: float) -> str:
    """The note for a run that waited for another run of the same outer UID."""
    return (
        f"this run waited {round(seconds)} s for another run of this agent. "
        "The runs of one agent take turns, because they share one task limit."
    )
