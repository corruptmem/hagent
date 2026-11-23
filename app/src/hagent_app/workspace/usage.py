"""Last use, pins and least-recently-used eviction of a workspace (task-50).

Terms:

- **Last use**: the latest time that something read or wrote a file. The
  app sees its own reads and writes (``workspace.read``, previews,
  downloads, copies, writes) and keeps their time in the use index. The
  app cannot see a read by sandbox code. For that, the last use also takes
  the modification time (mtime) and the access time (atime) of the file.
  The last use is the largest of the three times. A time in the future
  counts as now, so sandbox code cannot set a file to "never evict".
- **Relatime**: the default mount option of Linux. With it, the kernel
  updates the atime of a read only if the old atime is older than the mtime
  or older than 24 hours. So a sandbox read that repeats within a day does
  not move the atime, and the last use of such a file can be up to 24 hours
  too old. A file system mounted with ``noatime`` gives no read times.
- **Use index**: a small JSON file for each agent outside the workspace
  folder (``<data folder>/workspace-index/<agent ID>.json``). Sandbox code
  cannot reach it. It holds the last app use of each path and the pin list.
  It keeps at most one record for each entry that the workspace can hold.
  A delete, a clear and an eviction remove the records of the files that
  go; a complete eviction walk also drops records and pins of paths that
  no longer exist. Reads and writes save it at most every
  ``SAVE_SECONDS``, so a crash can lose a few use times. A pin change, a
  delete and a clear save it at once and sync it to disk.
- **Pinned**: a path that eviction never removes. The folder ``keep/`` at
  the top of the workspace is always pinned. The agent and a person can
  pin other files and folders (the pin list). A pinned folder pins its
  content.
- **Eviction**: before an app write that would pass the quota or the entry
  limit, the app removes the least recently used files until the write
  fits. It runs under the per-workspace lock, so no sandbox run and no
  other write runs at the same time. It never removes the file of the
  write, the source of a copy, a pinned path or anything under
  ``keep/``. If the files that it may remove are not enough, it removes
  nothing and the write fails. After a sandbox run, the run's new and
  changed files count as used now; after a run that the quota watch
  stopped, they go first (``Guard.late_first``).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import secrets
import stat
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

KEEP_DIR = "keep"
EVICTION_MODES = ("lru", "off")
# The most paths in the pin list of one workspace.
MAX_PINS = 100
# The most evicted paths that one result lists by name.
MAX_REPORTED = 50
# The most characters of one evicted path in a result or a message.
MAX_NAME_CHARS = 200
# Reads and writes save the use index at most this often.
SAVE_SECONDS = 30.0
INDEX_DIR = "workspace-index"
_INDEX_VERSION = 1
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def is_under(path: str, folder: str) -> bool:
    """True if ``path`` is ``folder`` or inside it."""
    return path == folder or path.startswith(folder + "/")


def ancestors(path: str) -> set[str]:
    """The folders that hold ``path``: ``a`` and ``a/b`` for ``a/b/c``."""
    parts = path.split("/")
    return {"/".join(parts[:index]) for index in range(1, len(parts))}


class UseIndex:
    """The last app use of each path and the pin list of one workspace.

    Only the event loop changes it, so it needs no thread lock. A worker
    thread gets a copy (``snapshot``). Keys are workspace paths that passed
    ``check_path``, so they are always valid UTF-8 text.

    The file loads in a worker thread on the first ``load``. A file that
    does not parse moves aside to ``<name>.corrupt-<time>`` with a warning,
    so its pins stay on disk for a person to restore. A file that cannot be
    read (other than missing) makes the index read-only for this run of
    the app: it never overwrites that file.
    """

    def __init__(self, file: Path | None = None, max_records: int = 10_000) -> None:
        self.file = file
        self.max_records = max(1, max_records)
        self._used: dict[str, float] = {}
        self._pins: list[str] = []
        self._dirty = False
        self._durable = False
        self._saved_at = 0.0
        self._loaded = file is None
        self._read_only = False
        # One save at a time, so an older copy never replaces a newer one.
        self.save_lock = asyncio.Lock()
        self._load_lock = asyncio.Lock()

    # ------------------------------------------------------------ storage

    async def load(self) -> None:
        """Read the file once, in a worker thread."""
        if self._loaded:
            return
        async with self._load_lock:
            if not self._loaded:
                await asyncio.to_thread(self.load_sync)

    def load_sync(self) -> None:
        """Read the file once (``load`` runs it in a worker thread)."""
        if self._loaded or self.file is None:
            self._loaded = True
            return
        self._loaded = True
        raw = self._read(self.file)
        if raw is None:
            return
        now = time.time()
        used = raw.get("used")
        if isinstance(used, dict):
            for key, value in used.items():
                if isinstance(key, str) and isinstance(value, (int, float)):
                    self._used[key] = min(float(value), now)
        pins = raw.get("pins")
        if isinstance(pins, list):
            kept = [p for p in pins if isinstance(p, str)]
            if len(kept) != len(pins) or len(kept) > MAX_PINS:
                _LOG.warning(
                    "the workspace use index %s has %d pins that are not valid "
                    "or above the limit; the app keeps %d",
                    self.file,
                    len(pins) - min(len(kept), MAX_PINS),
                    min(len(kept), MAX_PINS),
                )
            self._pins = kept[:MAX_PINS]
        self._trim()

    def _read(self, file: Path) -> dict[str, Any] | None:
        try:
            text = file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as err:
            self._read_only = True
            _LOG.warning(
                "cannot read the workspace use index %s (%s); the app does not "
                "change it until the next start",
                file,
                err,
            )
            return None
        try:
            raw = json.loads(text)
        except ValueError:
            raw = None
        if isinstance(raw, dict) and raw.get("version") == _INDEX_VERSION:
            return raw
        aside = file.with_name(f"{file.name}.corrupt-{int(time.time())}")
        try:
            file.replace(aside)
        except OSError as err:
            self._read_only = True
            _LOG.warning("cannot move the broken use index %s: %s", file, err)
        else:
            _LOG.warning(
                "the workspace use index %s is not valid; it moved to %s and the "
                "app starts a new one (pins may need to be set again)",
                file,
                aside.name,
            )
        return None

    def data(self) -> dict[str, Any]:
        """The JSON form of the index."""
        return {
            "version": _INDEX_VERSION,
            "used": dict(self._used),
            "pins": list(self._pins),
        }

    def save_sync(self, data: dict[str, Any], *, durable: bool = False) -> None:
        """Write ``data`` to the file: a new file, then an atomic replace.

        With ``durable``, the file and its folder are synced to disk, so a
        pin change survives a power loss.
        """
        if self.file is None or self._read_only:
            return
        self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = self.file.with_name(f".{self.file.name}.{secrets.token_hex(4)}")
        try:
            fd = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(data, out, separators=(",", ":"))
                if durable:
                    out.flush()
                    os.fsync(out.fileno())
            temp.replace(self.file)
        except BaseException:
            with contextlib.suppress(OSError):
                temp.unlink()
            raise
        if durable:
            dir_fd = os.open(self.file.parent, _DIR_FLAGS)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)

    def take_save(self, *, force: bool) -> tuple[dict[str, Any], bool] | None:
        """The data to save now and whether to sync it, or ``None``.

        A pin change, a delete and a clear ask for a synced save at once.
        Other changes save at most every ``SAVE_SECONDS``, unless ``force``.
        """
        if not self._dirty or self.file is None or self._read_only:
            return None
        now = time.monotonic()
        durable = self._durable
        if not force and not durable and now - self._saved_at < SAVE_SECONDS:
            return None
        self._dirty = False
        self._durable = False
        self._saved_at = now
        return self.data(), durable

    @staticmethod
    def remove_file_sync(file: Path) -> None:
        """Delete the file of a deleted agent without reading it."""
        with contextlib.suppress(FileNotFoundError):
            file.unlink()

    # ------------------------------------------------------------ records

    def _trim(self) -> None:
        """Keep at most ``max_records`` records: drop the oldest."""
        if len(self._used) <= self.max_records:
            return
        keep = sorted(self._used.items(), key=lambda i: i[1])[-self.max_records :]
        self._used = dict(keep)

    def touch(self, path: str, at: float | None = None) -> None:
        """Record an app read or write of ``path``."""
        self._used.pop(path, None)
        self._used[path] = time.time() if at is None else at
        self._dirty = True
        # Ten per cent of slack: the sort runs once for many touches.
        if len(self._used) > self.max_records + self.max_records // 10:
            self._trim()

    def last_use(self, path: str) -> float | None:
        """The last app use of ``path``, or ``None``."""
        return self._used.get(path)

    def forget(self, paths: Iterable[str], *, folder: bool = False) -> None:
        """Remove the records and pins of deleted paths.

        Files go by exact match. With ``folder``, the content of each path
        goes too (a prefix match over the records).
        """
        gone = set(paths)
        if not gone:
            return
        for path in gone:
            self._used.pop(path, None)
        if folder:
            prefixes = tuple(p + "/" for p in gone)
            for key in [k for k in self._used if k.startswith(prefixes)]:
                del self._used[key]
            self._pins = [
                p for p in self._pins if not (p in gone or p.startswith(prefixes))
            ]
        else:
            self._pins = [p for p in self._pins if p not in gone]
        self._dirty = True

    def clear(self) -> None:
        """Remove every record and pin (the workspace was cleared)."""
        self._used.clear()
        self._pins.clear()
        self._dirty = True
        self._durable = True

    def keep_only(self, present: set[str]) -> None:
        """Drop the records and pins of paths that a complete walk did not
        find (sandbox code renamed or deleted them)."""
        stale = [k for k in self._used if k not in present]
        for key in stale:
            del self._used[key]
        pins = [p for p in self._pins if p in present]
        if len(pins) != len(self._pins):
            _LOG.info(
                "dropped %d workspace pins of paths that no longer exist",
                len(self._pins) - len(pins),
            )
            self._pins = pins
            self._durable = True
        if stale or self._durable:
            self._dirty = True

    def mark_durable(self) -> None:
        """Ask the next save to run at once and sync to disk."""
        self._durable = True

    def snapshot(self) -> dict[str, float]:
        """A copy of the records for a worker thread."""
        return dict(self._used)

    # --------------------------------------------------------------- pins

    @property
    def pins(self) -> list[str]:
        """The pin list, sorted."""
        return sorted(self._pins)

    def pin(self, path: str) -> bool:
        """Add a path to the pin list. Return False if it was there."""
        if path in self._pins:
            return False
        if len(self._pins) >= MAX_PINS:
            msg = f"a workspace has at most {MAX_PINS} pins; unpin a path first"
            raise ValueError(msg)
        self._pins.append(path)
        self._dirty = True
        self._durable = True
        return True

    def unpin(self, path: str) -> bool:
        """Remove a path from the pin list. Return False if it was not there."""
        if path not in self._pins:
            return False
        self._pins.remove(path)
        self._dirty = True
        self._durable = True
        return True

    def pinned_by(self, path: str) -> str | None:
        """The pin that protects ``path`` (``keep`` for the keep folder)."""
        if is_under(path, KEEP_DIR):
            return KEEP_DIR
        for pin in self._pins:
            if is_under(path, pin):
                return pin
        return None


# ---------------------------------------------------------------- eviction


@dataclass(frozen=True, slots=True)
class Candidate:
    """A file that eviction may remove.

    ``path`` is the raw path (sandbox names can hold bytes that are not
    UTF-8). ``text`` is its safe form. ``late`` marks a file that the last
    sandbox run made or changed: eviction takes it only after every other
    candidate.
    """

    path: str
    text: str
    size: int
    last_use: float
    inode: int
    late: bool = False


@dataclass(slots=True)
class Survey:
    """One walk of the workspace for eviction.

    ``used`` and ``entries`` count every entry, like the quota check.
    ``complete`` is False when the walk stopped at its limit.
    """

    used: int
    entries: int
    candidates: list[Candidate]
    present: set[str]
    complete: bool


@dataclass(frozen=True, slots=True)
class Guard:
    """What one eviction must not remove.

    ``paths`` are files (the file of the write, the source of a copy).
    ``prefixes`` are folders whose content stays (the result folder of the
    current turn). ``pins`` is a copy of the pin list. ``records`` is a
    copy of the use index. ``late`` holds the files of the last sandbox
    run, as safe text.
    """

    paths: frozenset[str] = frozenset()
    prefixes: tuple[str, ...] = ()
    pins: tuple[str, ...] = ()
    records: dict[str, float] | None = None
    late: frozenset[str] = frozenset()
    # True after a run that the quota watch stopped: the run's files go
    # first, so one runaway run cannot empty the workspace.
    late_first: bool = False

    def protects(self, text: str) -> bool:
        """True if eviction must not remove the file ``text``."""
        if text in self.paths or is_under(text, KEEP_DIR):
            return True
        return any(is_under(text, p) for p in self.prefixes + self.pins)

    def keeps_folder(self, folder: str) -> bool:
        """True if eviction must not remove the empty folder ``folder``."""
        if self.protects(folder):
            return True
        return any(folder in ancestors(p) for p in self.paths | set(self.prefixes))

    def record(self, text: str) -> float | None:
        """The last app use of ``text`` from the copy of the index."""
        return None if self.records is None else self.records.get(text)


def last_use(info: os.stat_result, record: float | None, now: float) -> float:
    """The last use of a file: the largest of the record, mtime and atime.

    A time in the future counts as ``now``. For an entry that is not a
    regular file (a symlink, a FIFO), only the mtime counts: each walk that
    resolves a symlink moves its atime.
    """
    times = [info.st_mtime]
    if stat.S_ISREG(info.st_mode):
        times.append(info.st_atime)
    if record is not None:
        times.append(record)
    return min(max(times), now)


def plan(  # noqa: PLR0913 - keyword-only options
    survey: Survey,
    *,
    need_bytes: int,
    need_entries: int,
    quota: int,
    max_entries: int,
    late_first: bool = False,
) -> list[Candidate] | None:
    """The files to remove so that the change fits, oldest use first.

    ``need_bytes`` and ``need_entries`` are what the change adds. Files of
    the last run come last, or first with ``late_first``. Return ``[]`` if
    it fits already, and ``None`` if the candidates are not enough.
    """
    used = survey.used + need_bytes
    entries = survey.entries + need_entries
    chosen: list[Candidate] = []
    order = sorted(
        survey.candidates,
        key=lambda c: (c.late != late_first, c.last_use, c.text),
    )
    for candidate in order:
        if used <= quota and entries <= max_entries:
            break
        chosen.append(candidate)
        used -= candidate.size
        entries -= 1
    if used > quota or entries > max_entries:
        return None
    return chosen


def remove(
    root_fd: int,
    root_dev: int,
    candidate: Candidate,
    keep_folders: Callable[[str], bool],
) -> bool:
    """Remove one candidate, then the folders that it leaves empty.

    Each folder opens with ``O_NOFOLLOW`` and ``O_DIRECTORY`` from the
    workspace folder, so a symlink that sandbox code put on the path fails
    the call. The file must still be the same inode on the same device.
    ``keep_folders`` names folders that must stay (pinned folders and the
    folders of the write). Return False if the file was not removed.
    """
    *folders, name = candidate.path.split("/")
    fds = [root_fd]
    try:
        for folder in folders:
            try:
                fd = os.open(folder, _DIR_FLAGS, dir_fd=fds[-1])
            except OSError:
                return False
            fds.append(fd)
            if os.fstat(fd).st_dev != root_dev:
                return False
        try:
            info = os.stat(name, dir_fd=fds[-1], follow_symlinks=False)
        except OSError:
            return False
        if (
            stat.S_ISDIR(info.st_mode)
            or info.st_ino != candidate.inode
            or info.st_dev != root_dev
        ):
            return False
        try:
            os.unlink(name, dir_fd=fds[-1])
        except OSError:
            return False
        for depth in range(len(folders), 0, -1):
            folder_path = "/".join(folders[:depth])
            if keep_folders(folder_path):
                break
            try:
                os.rmdir(folders[depth - 1], dir_fd=fds[depth - 1])
            except OSError as err:
                if err.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
                    _LOG.debug("cannot remove the empty folder: %s", err)
                break
        return True
    finally:
        for fd in fds[1:]:
            os.close(fd)


def short(name: str) -> str:
    """A path for a result or a message: at most ``MAX_NAME_CHARS``."""
    if len(name) <= MAX_NAME_CHARS:
        return name
    return name[: MAX_NAME_CHARS - 3] + "..."


def report(evicted: list[str]) -> dict[str, Any]:
    """The eviction part of a result: the paths, at most ``MAX_REPORTED``."""
    return {
        "evicted": [short(p) for p in evicted[:MAX_REPORTED]],
        "evicted_count": len(evicted),
    }
