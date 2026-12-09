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
- The store cuts the content and the arguments of one entry to
  ``MAX_ENTRY_CHARS`` and adds a cut mark (TASK-167 review, S4). ``chars``
  keeps the real length of the content. Git keeps the work log of each
  run, so the cut bounds what one tool call adds to git.
- The store replaces each secret value (``code/redaction.py``) in an
  entry before it cuts and writes it (TASK-176). Git keeps the work log,
  and a tool result can hold a secret, for example in a configuration
  dump. The cut comes after the redaction, so it never keeps the start of
  a secret.
- A read parses each file once for each change of its size or time
  (``_parsed``, bounded by ``CACHE_BYTES``). A read of one entry
  (``read_work_log``) opens only the files whose sequence range holds the
  entry.
"""

from __future__ import annotations

import contextlib
import os
import stat
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

import anyio
import anyio.to_thread
from pydantic import TypeAdapter, ValidationError
from pydantic_ai_harness.work_log import WorkLogEntry

from hagent_app.code.redaction import SecretRedactor

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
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

# The most characters of the content (and of the arguments) of one entry
# that the store writes. A tool result above it is cut with ``CUT_MARK``.
# The model gets at most 8,000 characters of a result in one tool return
# (``capabilities.TOOL_RESULT_CHARS``): a spill preview or a cut text. The
# spill store keeps the full text only until the end of the turn
# (TASK-173), so the cut loses only the part that no model request held
# after the turn.
MAX_ENTRY_CHARS = 256 * 1024
# The mark after a cut content: the real length follows in ``chars``.
CUT_MARK = "\n[cut by hagent: {chars:,} characters in all]"
# The most bytes of work log files that the cache of parsed entries holds.
CACHE_BYTES = 32 * 1024 * 1024

_ENTRY: TypeAdapter[WorkLogEntry] = TypeAdapter(WorkLogEntry)

# The tool call ID and the tool name of an entry.
OriginalKey = tuple[str, str]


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


@dataclass(frozen=True, slots=True)
class _Parsed:
    """The parsed entries of one file, for one size and time of it."""

    mark: tuple[int, int, int]
    entries: list[WorkLogEntry]


_cache: OrderedDict[Path, _Parsed] = OrderedDict()
_cache_lock = threading.Lock()


def _mark(fd: int) -> tuple[int, int, int] | None:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def _cached(path: Path, mark: tuple[int, int, int]) -> list[WorkLogEntry] | None:
    with _cache_lock:
        parsed = _cache.get(path)
        if parsed is None or parsed.mark != mark:
            return None
        _cache.move_to_end(path)
        return parsed.entries


def _keep(path: Path, parsed: _Parsed) -> None:
    with _cache_lock:
        _cache[path] = parsed
        _cache.move_to_end(path)
        total = sum(p.mark[1] for p in _cache.values())
        while total > CACHE_BYTES and len(_cache) > 1:
            _, dropped = _cache.popitem(last=False)
            total -= dropped.mark[1]


def read_entries(path: Path) -> list[WorkLogEntry]:
    """The entries of one work log file, or ``[]`` when it is not a
    regular file. A bad line is skipped. The parsed entries of a file stay
    in a cache until the file changes. Do not change the list."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return []
    with os.fdopen(fd, "rb") as file:
        mark = _mark(file.fileno())
        if mark is None:
            return []
        found = _cached(path, mark)
        if found is not None:
            return found
        data = file.read(mark[1])
    entries = [e for line in _lines(data) if (e := _parse(line)) is not None]
    if mark[1] <= CACHE_BYTES:
        _keep(path, _Parsed(mark, entries))
    return entries


def _first_seq(path: Path) -> int:
    """The sequence number of the first complete entry of one work log
    file, or 0. It reads the file up to the first good line."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return 0
    with os.fdopen(fd, "rb") as file:
        for line in file:
            if not line.endswith(b"\n"):
                return 0
            entry = _parse(line)
            if entry is not None:
                return entry["seq"]
    return 0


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


def original_results(run_dir: Path) -> dict[OriginalKey, str]:
    """The full result of each tool call of one run that returned with
    success, by tool call ID and tool name, from the work log of the run.
    The transcript shows these in place of the result in the snapshot,
    which a compaction can have cleared or cut.

    A key with more than one tool entry is left out: a model can use a
    tool call ID again in a later step, and the entry of the call is then
    not clear. The transcript keeps the snapshot result of such a call."""
    found: dict[OriginalKey, str | None] = {}
    for entry in read_entries(run_dir / WORK_LOG_FILE):
        call, tool = entry["tool_call_id"], entry["tool_name"]
        if entry["kind"] != "tool" or not call or not tool:
            continue
        key = (call, tool)
        if key in found:
            found[key] = None
        else:
            found[key] = entry["content"] if entry["outcome"] == "success" else None
    return {key: text for key, text in found.items() if text is not None}


def _cut(record: WorkLogRecord) -> WorkLogRecord:
    """``record`` with its content and arguments cut to
    ``MAX_ENTRY_CHARS``. ``chars`` stays the real length of the content."""
    content, args = record["content"], record["args"]
    if len(content) <= MAX_ENTRY_CHARS and (
        args is None or len(args) <= MAX_ENTRY_CHARS
    ):
        return record
    out: WorkLogRecord = {**record}
    if len(content) > MAX_ENTRY_CHARS:
        out["content"] = content[:MAX_ENTRY_CHARS] + CUT_MARK.format(chars=len(content))
        out["chars"] = len(content)
    if args is not None and len(args) > MAX_ENTRY_CHARS:
        out["args"] = args[:MAX_ENTRY_CHARS] + CUT_MARK.format(chars=len(args))
    return out


@dataclass
class BrainWorkLogStore:
    """The ``WorkLogStore`` of one turn: ``root`` is the history folder of
    the tree, ``run`` the name of the run folder of the turn."""

    root: Path
    run: str
    # The secret values now (``code/redaction.py``). The store replaces
    # each of them in an entry before it writes it.
    secrets: Callable[[], Iterable[str]] = tuple
    _redactor: SecretRedactor = field(init=False, repr=False)
    _keys: dict[str, int] | None = field(default=None, init=False, repr=False)
    _next: int = field(default=1, init=False, repr=False)
    _lock: anyio.Lock = field(default_factory=anyio.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self._redactor = SecretRedactor(self.secrets)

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
                entry = WorkLogEntry(**_cut(self._redacted(record)), seq=seq)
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
            entries = await anyio.to_thread.run_sync(self._read_range, start, stop)
        return [
            entry
            for entry in entries
            if start <= entry["seq"] and (stop is None or entry["seq"] < stop)
        ]

    def _redacted(self, record: WorkLogRecord) -> WorkLogRecord:
        """``record`` with each secret value replaced, before the cut. The
        key stays: it is the identity of the entry. ``chars`` is the
        length of the redacted content."""
        fields = {k: v for k, v in record.items() if k != "key"}
        clean = self._redactor.value(fields)
        if clean is fields:
            return record
        out = cast("WorkLogRecord", {**clean, "key": record["key"]})
        out["chars"] = len(out["content"])
        return out

    def locate(self, log_id: str) -> str | None:
        """``None``: the model reads the log with the tools of ``WorkLog``.
        The reset notice then names no file. ``log_id`` is not used: each
        agent has one log."""
        del log_id
        return None

    def _read_range(self, start: int, stop: int | None) -> list[WorkLogEntry]:
        """The entries of the files whose sequence range meets
        ``[start, stop)``, in sequence order. A search reads all files; a
        read of one entry reads only the file that holds it."""
        entries: list[WorkLogEntry] = []
        for path in _run_files(self.root):
            if stop is not None and _first_seq(path) >= stop:
                continue
            if start > 1 and _last_seq(path) < start:
                continue
            entries.extend(read_entries(path))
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
    "CACHE_BYTES",
    "CUT_MARK",
    "MAX_ENTRY_CHARS",
    "WORK_LOG_FILE",
    "BrainWorkLogStore",
    "OriginalKey",
    "original_results",
    "read_entries",
]
