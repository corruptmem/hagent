"""The work log of a code agent in its brain folder (TASK-167).

The harness ``WorkLog`` records each tool call of a turn with its full
result when the tool returns, before ``ToolOutputLimits`` cuts the result
and before a compaction removes it. The model searches and reads the log
with ``search_work_log`` and ``read_work_log`` after ``ResetCompaction``
cleared its history. The chat transcript reads the original tool results
from the same log (``original_results``), so a result that a compaction
cleared still shows in the chat.

``BrainWorkLogStore`` is the store of one turn. It writes the entries of
the turn to ``<run ID>/work-log.jsonl`` in the history folder of the tree,
next to the snapshot of the run. The file goes with its run: the tree
prunes it with the run folder, and git keeps it. A read covers the work
logs of all runs that the tree still holds.

Rules:

- The store has the history folder of one agent, and it never reads or
  writes outside it. It ignores the log ID: each agent has one
  conversation (``history.conversation_id``), so a log ID cannot name the
  log of another agent.
- A sequence number (``seq``) is the position of an entry in the log of
  the agent. A new turn continues from the highest number in the history
  folder. After the tree pruned old runs, the log starts above 1.
- The file is append-only. A line that a crash cut short is skipped on
  read, and the next append starts a new line.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import anyio
import anyio.to_thread
from pydantic import TypeAdapter, ValidationError
from pydantic_ai_harness.work_log import WorkLogEntry

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai_harness.work_log import WorkLogRecord

# The work log file in the folder of a run of the history store.
WORK_LOG_FILE = "work-log.jsonl"
# The mode of the file: the app writes, every user reads (as the brain
# folder and the steps file).
FILE_MODE = 0o644
# The mode of a run folder that the store makes (as the brain folders).
FOLDER_MODE = 0o755
# The bytes at the end of a file that the store reads for the highest
# sequence number of the file. An entry with a longer line is read whole.
_TAIL_BYTES = 64 * 1024

_ENTRY: TypeAdapter[WorkLogEntry] = TypeAdapter(WorkLogEntry)


def _lines(data: bytes) -> list[bytes]:
    """The complete lines of ``data``: a last segment with no newline is a
    write that a crash cut short."""
    *lines, _ = data.split(b"\n")
    return [line for line in lines if line]


def _parse(line: bytes) -> WorkLogEntry | None:
    try:
        return _ENTRY.validate_json(line)
    except ValidationError:
        return None


def read_entries(path: Path) -> list[WorkLogEntry]:
    """The entries of one work log file, or ``[]`` when it is not a
    regular file. A bad line is skipped."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return []
    with os.fdopen(fd, "rb") as file:
        data = file.read()
    return [entry for line in _lines(data) if (entry := _parse(line)) is not None]


def _last_seq(path: Path) -> int:
    """The highest sequence number of one work log file, or 0. It reads
    the end of the file first."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return 0
    with os.fdopen(fd, "rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(max(0, size - _TAIL_BYTES))
        tail = file.read()
        lines = _lines(tail)
        if size > _TAIL_BYTES:
            # The first line of the tail can be a part of a line.
            lines = lines[1:]
        if not lines and size > _TAIL_BYTES:
            file.seek(0)
            lines = _lines(file.read())
    for line in reversed(lines):
        entry = _parse(line)
        if entry is not None:
            return entry["seq"]
    return 0


def _run_files(root: Path) -> list[Path]:
    """The work log files of the run folders of ``root``, in name order. A
    run folder that is a symbolic link is skipped."""
    try:
        folders = sorted(root.iterdir())
    except OSError:
        return []
    found: list[Path] = []
    for folder in folders:
        if folder.is_symlink() or not folder.is_dir():
            continue
        path = folder / WORK_LOG_FILE
        if path.is_file() and not path.is_symlink():
            found.append(path)
    return found


def original_results(run_dir: Path) -> dict[str, str]:
    """The full result of each tool call of one run that returned with
    success, by tool call ID, from the work log of the run. The transcript
    shows these in place of the result in the snapshot, which a
    compaction can have cleared or cut."""
    out: dict[str, str] = {}
    for entry in read_entries(run_dir / WORK_LOG_FILE):
        call = entry["tool_call_id"]
        if entry["kind"] == "tool" and call and entry["outcome"] == "success":
            out[call] = entry["content"]
    return out


@dataclass
class BrainWorkLogStore:
    """The ``WorkLogStore`` of one turn: ``root`` is the history folder of
    the tree, ``run`` the name of the run folder of the turn."""

    root: Path
    run: str
    _keys: dict[str, int] | None = field(default=None, init=False, repr=False)
    _next: int = field(default=1, init=False, repr=False)
    _lock: anyio.Lock = field(default_factory=anyio.Lock, init=False, repr=False)

    @property
    def path(self) -> Path:
        """The work log file of the turn."""
        return self.root / self.run / WORK_LOG_FILE

    def _load(self) -> tuple[dict[str, int], int]:
        """The keys of the entries of the turn, and the next sequence
        number."""
        keys = {entry["key"]: entry["seq"] for entry in read_entries(self.path)}
        top = max((_last_seq(path) for path in _run_files(self.root)), default=0)
        return keys, top + 1

    async def append(self, log_id: str, record: WorkLogRecord) -> int:
        async with self._lock:
            keys = self._keys
            if keys is None:
                loaded = await anyio.to_thread.run_sync(self._load)
                keys, self._next = loaded
                self._keys = keys
            seq = keys.get(record["key"])
            if seq is None:
                seq = self._next
                entry = WorkLogEntry(**record, seq=seq)
                line = _ENTRY.dump_json(entry)
                await anyio.to_thread.run_sync(self._write_line, line)
                keys[record["key"]] = seq
                self._next = seq + 1
            return seq

    async def read(
        self,
        log_id: str,
        start: int = 1,
        stop: int | None = None,
    ) -> list[WorkLogEntry]:
        # Under the append lock: an append writes from a worker thread.
        async with self._lock:
            entries = await anyio.to_thread.run_sync(self._read_all)
        return [
            entry
            for entry in entries
            if start <= entry["seq"] and (stop is None or entry["seq"] < stop)
        ]

    def locate(self, log_id: str) -> str | None:
        """``None``: the model reads the log with the tools of ``WorkLog``.
        The reset notice then names no file. ``log_id`` is not used: each
        agent has one log."""
        del log_id
        return None

    def _read_all(self) -> list[WorkLogEntry]:
        entries = [e for path in _run_files(self.root) for e in read_entries(path)]
        entries.sort(key=lambda entry: entry["seq"])
        return entries

    def _write_line(self, line: bytes) -> None:
        folder = self.root / self.run
        with contextlib.suppress(FileExistsError):
            folder.mkdir(FOLDER_MODE)
        if folder.is_symlink() or not folder.is_dir():
            msg = f"{folder} is not a run folder"
            raise OSError(msg)
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
        fd = os.open(self.path, flags, FILE_MODE)
        with os.fdopen(fd, "a+b") as file:
            size = file.seek(0, os.SEEK_END)
            if size:
                file.seek(size - 1)
                if file.read(1) != b"\n":
                    # A write that a crash cut short: start a new line.
                    file.write(b"\n")
            file.write(line + b"\n")


__all__ = [
    "WORK_LOG_FILE",
    "BrainWorkLogStore",
    "original_results",
    "read_entries",
]
