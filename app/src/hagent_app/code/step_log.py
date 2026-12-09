"""The step log of a run: the message history of a code turn as a delta
log (TASK-200).

The harness ``FileStepStore`` writes the whole history at each step of a
turn (``snapshots/<seq>.json``). A long turn on a large history thus wrote
some hundred MB for a history of some MB. The app store
(``LockedFileStepStore``) writes a step log instead. Each save appends one
**record**: the count of messages of the previous record that stay
(``keep``), and the messages after them. A record with ``keep`` 0 is a
**base**: it holds the whole history. The first save of a run writes a
base. A reset or a compaction changes the start of the history, so its
save writes a base too. A step that only adds messages writes only the new
messages.

Files of one run (``.hagent/history/<run>/``):

- ``step-log.jsonl``: the records. A record is one header line and then
  one line for each of its messages. The header holds the fields of the
  snapshot (the step index, the time, the state, the idempotency key) and
  ``seq``, ``keep`` and ``count`` (the count of message lines after it).
  Each message line is the JSON of one message, with each secret value
  replaced (``code/redaction.py``).
- ``step-log-index.jsonl``: one short line for each record: ``seq``,
  ``offset`` and ``length`` (the bytes of the record in the log), ``keep``,
  ``count``, ``state``, ``step_index`` and ``key``. The index is the run
  metadata of the log: a check of the state of a run (the prune, the
  snapshot check of TASK-207) reads only the index, never the messages.

Rules:

- The store appends the record to the log first and then its index line.
  A record counts only when the index has its line and the log holds all
  its bytes. A reader ignores the rest. So a crash during a save loses only
  that save, and the run continues from the record before it. The next
  save cuts both files back to their last good line before it appends.
- The store finds the messages that stay by the hash of the JSON of each
  message (``MessageDump``). It keeps the hashes of the last record in
  memory only. A new store (a restart), or a log that changed on disk,
  has no hashes, and its next save writes a base. The index holds no hash:
  a hash of a message that holds a secret value must not reach git.
- When the secret values change, the next save writes a base: the
  redacted text of an older message can change.
- A reader rebuilds the history of one record from the base before it.
  It reads only the bytes from that base to the record, and parses one
  message at a time (``code/message_pieces.py``).
- A reader that cannot read the newest record (a bad byte, or zeros
  after a power cut) reads the record before it. A bad base makes each
  record after it bad up to the next base, so the reader goes back past
  them. The harness store does the same with its snapshot files.
- When the log grows above ``REWRITE_FACTOR`` times the size of the
  history and above ``REWRITE_MIN_BYTES``, or (for a complete record)
  above ``REWRITE_MAX_BYTES`` with ``REWRITE_MIN_BYTES`` / 2 or more above
  the history, the save writes
  both files again (``write_files``). The new log holds the newest
  complete record (when the new record is not complete) and the new
  record, each one as a base. This bounds a run with many changes of
  older messages (a ``prune_tool_result`` of an old result). The absolute
  bound keeps the log below the file limit of the brain commit
  (``MAX_SNAPSHOT_BYTES``, 64 MiB) for a history up to 40 MiB.
- ``write_files`` writes both new files as temporary files first. Then it
  moves the log into place, and then the index. A crash between the two
  moves leaves the new index as a temporary file and no temporary log.
  ``recover`` finds this state and moves the index into place (roll
  forward) when the index fits the log. Else it deletes the index. A
  crash before the first move leaves both temporary files: the old pair
  is good, so ``recover`` deletes them. Each store call
  calls ``recover`` under the lock of the run before it reads the index.
- The index line of a base that ``write_files`` wrote holds the
  idempotency keys of the records that the new log does not hold
  (``keys``). So a save with an older key still writes nothing.
- When a new secret value is in the older records of the log, the save
  writes all the records again with the value replaced (``relog``). So no
  record of the run keeps the value.

A run with no step log is a run of an older version: the store reads its
``snapshots/`` files, as before. Nothing converts the old runs. The first
save of the next turn writes a base of the whole history, and the prune
removes the old runs in time.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hagent_app.repos.brain import STEP_LOG_FILE

# The file names of the step log of a run.
LOG_FILE = STEP_LOG_FILE
INDEX_FILE = "step-log-index.jsonl"
# A log above this many bytes and above ``REWRITE_FACTOR`` times the size
# of the history is written again with one base.
REWRITE_MIN_BYTES = 16 * 1024 * 1024
REWRITE_FACTOR = 3
# A log above this many bytes and ``REWRITE_MIN_BYTES`` / 2 above the
# history is written again too: below the 64 MiB file limit of the brain
# commit (review N3 of TASK-200).
REWRITE_MAX_BYTES = 48 * 1024 * 1024
# The suffix of the temporary files of ``write_files``.
TEMP_SUFFIX = ".tmp"
# The most bytes of a header line that ``header_ok`` reads.
MAX_HEADER_BYTES = 4 * 1024


@dataclass(frozen=True, slots=True)
class Entry:
    """One index line: one record of the log."""

    seq: int
    offset: int
    length: int
    keep: int
    count: int
    state: str
    step_index: int
    key: str | None
    # The keys of the records that a ``write_files`` dropped (a base only).
    keys: tuple[str, ...] = ()

    @property
    def end(self) -> int:
        return self.offset + self.length

    def line(self) -> str:
        data: dict[str, Any] = {
            "seq": self.seq,
            "offset": self.offset,
            "length": self.length,
            "keep": self.keep,
            "count": self.count,
            "state": self.state,
            "step_index": self.step_index,
            "key": self.key,
        }
        if self.keys:
            data["keys"] = list(self.keys)
        return json.dumps(data) + "\n"


def entry_of(
    header: dict[str, Any], offset: int, length: int, keys: tuple[str, ...] = ()
) -> Entry:
    """The index entry of the record with the header ``header`` at
    ``offset`` in the log, with ``length`` bytes."""
    return Entry(
        seq=header["seq"],
        offset=offset,
        length=length,
        keep=header["keep"],
        count=header["count"],
        state=header["state"],
        step_index=header["step_index"],
        key=header["idempotency_key"],
        keys=keys,
    )


def _entry(data: object) -> Entry:
    """The entry of one parsed index line. A bad line raises ``ValueError``."""
    if not isinstance(data, dict):
        msg = "index line is not an object"
        raise ValueError(msg)  # noqa: TRY004 - a bad line is a value error
    ints = [data.get(n) for n in ("seq", "offset", "length", "keep", "count")]
    step = data.get("step_index")
    state = data.get("state")
    key = data.get("key")
    keys = data.get("keys", [])
    if not (isinstance(keys, list) and all(isinstance(k, str) for k in keys)):
        msg = "index line has bad keys"
        raise ValueError(msg)
    if state not in ("complete", "interrupted") or not (
        key is None or isinstance(key, str)
    ):
        msg = "index line has a bad state or key"
        raise ValueError(msg)
    seq, offset, length, keep, count = (_count(v) for v in ints)
    return Entry(
        seq, offset, length, keep, count, state, _count(step), key, tuple(keys)
    )


def _count(value: object) -> int:
    """``value`` as a count: an int of 0 or more. Else raise ``ValueError``."""
    if type(value) is not int or value < 0:
        msg = "index line has bad numbers"
        raise ValueError(msg)
    return value


@dataclass(slots=True)
class Index:
    """The good records of a run, as the index and the log show them."""

    entries: list[Entry] = field(default_factory=list)
    # The bytes of the index up to the end of its last good line.
    index_end: int = 0

    @property
    def log_end(self) -> int:
        return self.entries[-1].end if self.entries else 0

    def matching(self, *, include_interrupted: bool) -> list[Entry]:
        """The records with a state that the filter takes, in write order."""
        return [e for e in self.entries if include_interrupted or e.state == "complete"]

    def keys(self) -> set[str]:
        """The idempotency keys of the run: of each record, and the keys
        that a ``write_files`` carried."""
        found: set[str] = set()
        for entry in self.entries:
            found.update(entry.keys)
            if entry.key is not None:
                found.add(entry.key)
        return found

    def chain(self, target: Entry) -> list[Entry]:
        """The records from the newest base at or before ``target`` to
        ``target``."""
        position = self.entries.index(target)
        start = position
        while self.entries[start].keep != 0:
            start -= 1
        return self.entries[start : position + 1]

    def newest(self, *, include_interrupted: bool) -> Entry | None:
        for entry in reversed(self.entries):
            if include_interrupted or entry.state == "complete":
                return entry
        return None

    def kept(self) -> list[Entry]:
        """The records that the harness store with one snapshot for each run
        keeps: the newest record and the newest complete one, in write
        order."""
        found = {e.seq: e for e in (self.newest(include_interrupted=True),) if e}
        complete = self.newest(include_interrupted=False)
        if complete is not None:
            found[complete.seq] = complete
        return [found[s] for s in sorted(found)]


def has_log(run_dir: Path) -> bool:
    """True when the run folder ``run_dir`` has a step log index."""
    return (run_dir / INDEX_FILE).is_file()


def _temp(run_dir: Path, name: str) -> Path:
    return run_dir / f"{name}{TEMP_SUFFIX}"


def recover(run_dir: Path) -> None:
    """Finish or undo a ``write_files`` that a crash cut in the run folder
    ``run_dir``. A temporary log means that the old pair is still in
    place: both temporary files go. A temporary index with no temporary
    log goes into place only when it fits the log: its newest record ends
    at the end of the log, and the header of each record of its chain
    matches (``header_ok``). Else it goes. A copy of the files (a brain
    commit that skipped the large temporary log) can hold the old pair
    and only the new temporary index. The caller holds the run lock."""
    log_temp, index_temp = _temp(run_dir, LOG_FILE), _temp(run_dir, INDEX_FILE)
    if log_temp.exists():
        log_temp.unlink(missing_ok=True)
        index_temp.unlink(missing_ok=True)
        return
    try:
        data = index_temp.read_bytes()
        log_size = (run_dir / LOG_FILE).stat().st_size
    except FileNotFoundError:
        return
    index = _parse_index(data, log_size)
    newest = index.entries[-1] if index.entries else None
    if (
        newest is not None
        and index.index_end == len(data)
        and newest.end == log_size
        and header_ok(run_dir, index, newest)
    ):
        index_temp.replace(run_dir / INDEX_FILE)
    else:
        index_temp.unlink(missing_ok=True)


def read_index(run_dir: Path) -> Index:
    """The good records of the run folder ``run_dir``. The read stops at the
    first bad or cut line, at a record that does not follow the one before
    it, and at a record that the log does not hold in full."""
    try:
        data = (run_dir / INDEX_FILE).read_bytes()
        log_size = (run_dir / LOG_FILE).stat().st_size
    except FileNotFoundError:
        return Index()
    return _parse_index(data, log_size)


def _parse_index(data: bytes, log_size: int) -> Index:
    """The good records of the index bytes ``data`` on a log of
    ``log_size`` bytes (``read_index``)."""
    index = Index()
    position = 0
    # The count of messages of the history after the last good record.
    total = 0
    while True:
        cut = data.find(b"\n", position)
        if cut < 0:
            break
        try:
            entry = _entry(json.loads(data[position:cut]))
        except ValueError:
            break
        previous = index.entries[-1] if index.entries else None
        follows = (
            entry.offset == previous.end and entry.seq > previous.seq
            if previous is not None
            else entry.offset == 0 and entry.keep == 0
        )
        if not follows or entry.end > log_size or entry.keep > total:
            break
        total = entry.keep + entry.count
        index.entries.append(entry)
        position = cut + 1
        index.index_end = position
    return index


def read_record(
    run_dir: Path, index: Index, target: Entry
) -> tuple[dict[str, Any], list[str]]:
    """The header of the record ``target`` and the JSON text of each message
    of its history. It reads the log from the newest base at or before
    ``target`` to the end of ``target``."""
    chain = index.chain(target)
    with (run_dir / LOG_FILE).open("rb") as file:
        file.seek(chain[0].offset)
        data = file.read(target.end - chain[0].offset)
    lines: list[str] = []
    header: dict[str, Any] = {}
    for entry in chain:
        base = entry.offset - chain[0].offset
        part = data[base : base + entry.length].decode().split("\n")
        # The record ends with a line break: the last item is empty.
        if len(part) != entry.count + 2 or part[-1]:
            msg = f"step log record {entry.seq} has the wrong line count"
            raise ValueError(msg)
        header = json.loads(part[0])
        if not isinstance(header, dict) or header.get("seq") != entry.seq:
            msg = f"step log record {entry.seq} does not match its index line"
            raise ValueError(msg)
        lines[entry.keep :] = part[1:-1]
    return header, lines


def header_ok(run_dir: Path, index: Index, target: Entry) -> bool:
    """True when each record of the chain of ``target`` starts with its
    header line and ends with a line break. It reads only the header lines
    and the last byte of each record, not the messages: a check of the
    state of a run (TASK-207) must stay cheap. A record with zeros (a power
    cut) or another record at its offset fails."""
    try:
        with (run_dir / LOG_FILE).open("rb") as file:
            for entry in index.chain(target):
                file.seek(entry.offset)
                start = file.read(min(entry.length, MAX_HEADER_BYTES))
                cut = start.find(b"\n")
                if cut < 0:
                    return False
                header = json.loads(start[:cut])
                if not isinstance(header, dict) or header.get("seq") != entry.seq:
                    return False
                file.seek(entry.end - 1)
                if file.read(1) != b"\n":
                    return False
    except OSError, ValueError, UnicodeDecodeError:
        return False
    return True


@dataclass(slots=True)
class LogState:
    """What the writer keeps in memory for one run between two saves."""

    # The hash of the dump of each message of the last record (before the
    # redaction), and the size of its line in the log.
    hashes: list[bytes]
    sizes: list[int]
    # The secret forms of the redaction of the last record.
    forms: tuple[str, ...]
    seq: int
    log_end: int
    index_end: int
    keys: set[str]

    def history_bytes(self) -> int:
        return sum(self.sizes)


def message_hash(dump: bytes) -> bytes:
    """The hash of the JSON dump of one message."""
    return hashlib.blake2b(dump, digest_size=16).digest()


def common_prefix(old: Sequence[bytes], new: Sequence[bytes]) -> int:
    """The count of equal items at the start of ``old`` and ``new``."""
    count = 0
    for a, b in zip(old, new, strict=False):
        if a != b:
            break
        count += 1
    return count


def record_bytes(header: dict[str, Any], lines: Sequence[str]) -> bytes:
    """The bytes of one record: the header line, then the message lines."""
    text = json.dumps(header) + "\n"
    return (text + "".join(line + "\n" for line in lines)).encode()


def _cut(path: Path, size: int) -> None:
    """Cut the file ``path`` back to ``size`` bytes, when it is longer."""
    try:
        if path.stat().st_size > size:
            os.truncate(path, size)
    except FileNotFoundError:
        pass


def append(
    run_dir: Path, state_ends: tuple[int, int], record: bytes, entry: Entry
) -> None:
    """Append ``record`` to the log and ``entry`` to the index of the run
    folder ``run_dir``. ``state_ends`` are the ends of the last good record
    in the log and of the last good line in the index: the bytes after them
    (a cut save) go first."""
    run_dir.mkdir(parents=True, exist_ok=True)
    log, index = run_dir / LOG_FILE, run_dir / INDEX_FILE
    _cut(log, state_ends[0])
    _cut(index, state_ends[1])
    with log.open("ab") as file:
        file.write(record)
    with index.open("ab") as file:
        file.write(entry.line().encode())


def encode(
    records: Sequence[tuple[dict[str, Any], Sequence[str], tuple[str, ...]]],
) -> tuple[bytes, bytes, list[Entry]]:
    """The log bytes, the index bytes and the entries of a new log with
    ``records`` (each one a header, its message lines and the carried
    keys of its index line), in this order."""
    log: list[bytes] = []
    entries: list[Entry] = []
    offset = 0
    for header, lines, keys in records:
        data = record_bytes(header, lines)
        log.append(data)
        entries.append(entry_of(header, offset, len(data), keys))
        offset += len(data)
    index = "".join(e.line() for e in entries).encode()
    return b"".join(log), index, entries


def _write_synced(path: Path, data: bytes) -> None:
    with path.open("wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def write_files(run_dir: Path, log: bytes, index: bytes) -> None:
    """Replace the log and the index of the run folder ``run_dir`` with
    ``log`` and ``index``. Both temporary files go to disk first. Then the
    log goes into place, then the index. ``recover`` finishes or undoes a
    cut call. The caller holds the run lock."""
    run_dir.mkdir(parents=True, exist_ok=True)
    log_temp, index_temp = _temp(run_dir, LOG_FILE), _temp(run_dir, INDEX_FILE)
    _write_synced(log_temp, log)
    _write_synced(index_temp, index)
    log_temp.replace(run_dir / LOG_FILE)
    index_temp.replace(run_dir / INDEX_FILE)


def relog(
    run_dir: Path, index: Index, line: Callable[[str], str]
) -> tuple[bytes, bytes, list[Entry]]:
    """The bytes and the entries of the log of ``run_dir`` with each good
    record of ``index``, and each message line ``text`` as ``line(text)``.
    Each record keeps its header, ``keep`` and ``count``; only the offsets
    change. The bytes after the last good record are not in the result."""
    with (run_dir / LOG_FILE).open("rb") as file:
        data = file.read(index.log_end)
    records: list[tuple[dict[str, Any], Sequence[str], tuple[str, ...]]] = []
    for entry in index.entries:
        part = data[entry.offset : entry.end].decode().split("\n")
        if len(part) != entry.count + 2 or part[-1]:
            msg = f"step log record {entry.seq} has the wrong line count"
            raise ValueError(msg)
        header = json.loads(part[0])
        if not isinstance(header, dict) or header.get("seq") != entry.seq:
            msg = f"step log record {entry.seq} does not match its index line"
            raise ValueError(msg)
        records.append((header, [line(t) for t in part[1:-1]], entry.keys))
    return encode(records)


__all__ = [
    "INDEX_FILE",
    "LOG_FILE",
    "REWRITE_FACTOR",
    "REWRITE_MAX_BYTES",
    "REWRITE_MIN_BYTES",
    "TEMP_SUFFIX",
    "Entry",
    "Index",
    "LogState",
    "append",
    "common_prefix",
    "encode",
    "entry_of",
    "has_log",
    "header_ok",
    "message_hash",
    "read_index",
    "read_record",
    "record_bytes",
    "recover",
    "relog",
    "write_files",
]
