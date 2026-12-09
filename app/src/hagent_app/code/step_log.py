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
- When the log grows above ``REWRITE_FACTOR`` times the size of the
  history and above ``REWRITE_MIN_BYTES``, the save writes both files
  again with one base (``rewrite``). This bounds a run with many changes
  of older messages (a ``prune_tool_result`` of an old result).

A run with no step log is a run of an older version: the store reads its
``snapshots/`` files, as before. Nothing converts the old runs. The first
save of the next turn writes a base of the whole history, and the prune
removes the old runs in time.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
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

    @property
    def end(self) -> int:
        return self.offset + self.length

    def line(self) -> str:
        return (
            json.dumps(
                {
                    "seq": self.seq,
                    "offset": self.offset,
                    "length": self.length,
                    "keep": self.keep,
                    "count": self.count,
                    "state": self.state,
                    "step_index": self.step_index,
                    "key": self.key,
                }
            )
            + "\n"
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
    if not all(type(v) is int and v >= 0 for v in [*ints, step]):
        msg = "index line has bad numbers"
        raise ValueError(msg)
    if state not in ("complete", "interrupted") or not (
        key is None or isinstance(key, str)
    ):
        msg = "index line has a bad state or key"
        raise ValueError(msg)
    seq, offset, length, keep, count = ints
    return Entry(seq, offset, length, keep, count, state, step, key)  # type: ignore[arg-type]


@dataclass(slots=True)
class Index:
    """The good records of a run, as the index and the log show them."""

    entries: list[Entry] = field(default_factory=list)
    # The bytes of the index up to the end of its last good line.
    index_end: int = 0

    @property
    def log_end(self) -> int:
        return self.entries[-1].end if self.entries else 0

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


def read_index(run_dir: Path) -> Index:
    """The good records of the run folder ``run_dir``. The read stops at the
    first bad or cut line, at a record that does not follow the one before
    it, and at a record that the log does not hold in full."""
    index = Index()
    try:
        data = (run_dir / INDEX_FILE).read_bytes()
        log_size = (run_dir / LOG_FILE).stat().st_size
    except FileNotFoundError:
        return index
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
    position = index.entries.index(target)
    start = position
    while index.entries[start].keep != 0:
        start -= 1
    chain = index.entries[start : position + 1]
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


def rewrite(run_dir: Path, record: bytes, entry: Entry) -> None:
    """Write the log and the index of the run folder ``run_dir`` again,
    with the one base ``record``. Each file goes into place with a rename.
    The index goes last: a reader that sees the old index on the new log
    finds a record that does not match and reads nothing."""
    run_dir.mkdir(parents=True, exist_ok=True)
    for name, data in ((LOG_FILE, record), (INDEX_FILE, entry.line().encode())):
        target = run_dir / name
        temp = run_dir / f"{name}.tmp"
        temp.write_bytes(data)
        temp.replace(target)


__all__ = [
    "INDEX_FILE",
    "LOG_FILE",
    "REWRITE_FACTOR",
    "REWRITE_MIN_BYTES",
    "Entry",
    "Index",
    "LogState",
    "append",
    "common_prefix",
    "has_log",
    "message_hash",
    "read_index",
    "read_record",
    "record_bytes",
    "rewrite",
]
