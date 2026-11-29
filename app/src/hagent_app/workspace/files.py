"""The analysis workspace of one agent (design section 13.5).

Terms:

- **Workspace**: a private folder of one agent under the app data folder,
  ``<data folder>/workspaces/<agent ID>``. Tools write data files into it.
  The sandbox (task-36) runs code on these files.
- **Workspace path**: a relative POSIX path inside the workspace, for
  example ``history/kitchen.csv``.
- **Quota**: the maximum total size in bytes of the regular files in the
  workspace.

The path rules are the security boundary. ``pydantic_ai.workspaces`` does
not confine paths, and a later sandbox can put symlinks, FIFOs or devices
into the folder. So this module treats the content of the folder as
hostile:

1. ``check_path`` refuses an absolute path, an empty part, ``.``, ``..``
   and characters outside a small set. Tools run it in ``authorize``.
2. Each file operation opens the folders one by one from the workspace
   folder, with ``O_NOFOLLOW`` and ``O_DIRECTORY``. A symlink anywhere on
   the path fails the call. No path text is ever given to the kernel as a
   whole.
3. A read opens the file with ``O_NOFOLLOW`` and refuses a file that is
   not a regular file, a file with more than one hard link, and a file on
   another file system than the workspace folder (a bind mount). A hard
   link to a file outside the workspace passes ``O_NOFOLLOW``, so the link
   count is the only sign of it.
4. A write goes to a new temporary file in the target folder, then
   ``os.replace`` moves it into place. The replace never follows a symlink.
   A temporary file that a killed write left behind does not count towards
   the quota. The next write removes it under the lock, and the app removes
   all of them at start.
5. The workspace holds at most ``max_entries`` entries (files, folders and
   other entries). This bounds the walk that each write makes. A write
   makes its folders only after the quota and entry checks pass.
6. After the agent is deleted, no call creates the folder again.
7. With eviction on (task-50, ``usage.py``), a write that would pass the
   quota or the entry limit first removes the least recently used files.
   The eviction walk and each removal use the same descriptor chain and
   follow no symlink. A removal checks the inode again, so it never
   removes an entry that it did not plan to remove.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import errno
import logging
import mimetypes
import os
import re
import secrets
import shutil
import stat
import time
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from pydantic_ai.workspaces import LocalWorkspaceBackend, Workspace

from hagent_app.tools.stores import StoreError
from hagent_app.workspace.usage import (
    INDEX_DIR,
    KEEP_DIR,
    Candidate,
    Guard,
    Survey,
    UseIndex,
    is_under,
    last_use,
    plan,
    remove,
    report,
    short,
)

_LOG = logging.getLogger(__name__)

WORKSPACES_DIR = "workspaces"
MAX_PATH_CHARS = 255
MAX_DEPTH = 8
MAX_READ_BYTES = 100_000
DEFAULT_READ_BYTES = 20_000
MAX_LIST_ENTRIES = 5000
MIB = 1024 * 1024
# The highest quota of a definition or the settings (100 000 MiB).
MAX_QUOTA_BYTES = 100_000 * MIB
# The default of the ``workspace_max_entries`` setting.
DEFAULT_MAX_ENTRIES = 10_000
# A copy moves the data in parts of this size, never as a whole.
COPY_CHUNK_BYTES = MIB
# The folder listing of the management API (task-45).
DEFAULT_FOLDER_PAGE = 200
MAX_FOLDER_PAGE = 1000
FOLDER_SORTS = ("name", "size", "modified", "last_used")
# The file preview of the management API (task-45).
DEFAULT_PREVIEW_BYTES = 65_536
MAX_PREVIEW_BYTES = 262_144
MIN_PREVIEW_BYTES = 4
DOWNLOAD_CHUNK_BYTES = MIB
_AGENT_ID = re.compile(r"[a-f0-9]{32}")
_PATH_CHARS = re.compile(r"[A-Za-z0-9_\-./ ]{1,255}")
_TEMP_PREFIX = ".hagent-tmp-"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def disk_size(info: os.stat_result) -> int:
    """The quota size of an entry: the apparent size or the disk blocks,
    whichever is larger.

    ``fallocate`` with ``FALLOC_FL_KEEP_SIZE`` takes blocks and leaves the
    size at 0, so the size alone is not enough (review-36 H1). Every entry
    kind counts: a folder keeps its blocks after its entries are deleted,
    and a symlink or an extended attribute can take blocks too (review-36b
    H1-a). The quota therefore counts the workspace folder itself too.
    """
    return max(info.st_size, info.st_blocks * 512)


def safe_text(path: str) -> str:
    """A path as valid UTF-8 text.

    Sandbox code can make names that are not UTF-8. Python keeps their
    bytes as surrogate escapes, which JSON and SQLite refuse. Such bytes
    show as ``\\xNN`` escapes.
    """
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return os.fsencode(path).decode("utf-8", errors="backslashreplace")
    return path


class WorkspaceError(StoreError):
    """A workspace call failed. The executor returns the code to the model.

    Codes: ``workspace_path`` (the path is not permitted or leaves the
    workspace, or the file has other hard links or is on another file
    system), ``workspace_quota`` (the write would pass the quota),
    ``workspace_entries`` (the write would pass the entry limit),
    ``not_found`` (also after the agent was deleted), ``not_a_file`` and
    ``exists``.

    ``evicted`` holds the paths that an eviction removed before the call
    failed (task-50). The message names them too.
    """

    evicted: tuple[str, ...] = ()


def check_path(value: str) -> str:
    """Check a workspace path as text. Return it, or raise ``ValueError``.

    The check refuses an absolute path, ``.`` and ``..`` parts, empty
    parts, more than ``MAX_DEPTH`` parts and other characters than letters,
    digits, ``_``, ``-``, ``.``, space and ``/``. No part can start with
    the prefix of the temporary files.
    """
    if value.startswith("/"):
        msg = "a workspace path must be relative, not absolute"
        raise ValueError(msg)
    if not _PATH_CHARS.fullmatch(value):
        msg = "a workspace path uses letters, digits, '_', '-', '.', ' ' and '/' only"
        raise ValueError(msg)
    parts = value.split("/")
    if any(part.strip() in {"", ".", ".."} for part in parts):
        msg = "a workspace path must not have empty, '.' or '..' parts"
        raise ValueError(msg)
    if len(parts) > MAX_DEPTH:
        msg = f"a workspace path has at most {MAX_DEPTH} parts"
        raise ValueError(msg)
    if any(part.startswith(_TEMP_PREFIX) for part in parts):
        msg = "the name is reserved for temporary files"
        raise ValueError(msg)
    return value


def _parts(path: str) -> list[str]:
    try:
        return check_path(path).split("/")
    except ValueError as err:
        raise WorkspaceError("workspace_path", str(err)) from err


def _addressable(path: str) -> bool:
    """True if the routes can name ``path``: it passes ``check_path``."""
    try:
        check_path(path)
    except ValueError:
        return False
    return True


def _is_temp(name: str, mode: int) -> bool:
    """True for a temporary file of a write. A folder or a FIFO with the
    prefix is not one, so it still counts."""
    return name.startswith(_TEMP_PREFIX) and stat.S_ISREG(mode)


def _write_all(fd: int, data: bytes) -> int:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
    return len(data)


def _copy_range(source: int, target: int, size: int) -> int:
    """Copy at most ``size`` bytes in parts. Return the count copied.

    The limit is the size that the quota check saw, so a source that grows
    during the copy cannot pass the quota.
    """
    done = 0
    while done < size:
        chunk = os.pread(source, min(COPY_CHUNK_BYTES, size - done), done)
        if not chunk:
            break
        done += _write_all(target, chunk)
    return done


def _path_error(path: str, err: OSError) -> WorkspaceError:
    if err.errno in {errno.ELOOP, errno.ENOTDIR}:
        return WorkspaceError(
            "workspace_path",
            f"{path!r} passes through a symlink or a file; the workspace refuses it",
        )
    if err.errno == errno.ENOENT:
        return WorkspaceError("not_found", f"{path!r} does not exist in the workspace")
    if err.errno == errno.EISDIR:
        return WorkspaceError("not_a_file", f"{path!r} is a folder")
    return WorkspaceError("workspace_error", f"{path!r}: {err.strerror}")


def _after_eviction(code: str, message: str, evicted: list[str]) -> WorkspaceError:
    """The error of a call that failed after an eviction removed files."""
    names = ", ".join(repr(short(p)) for p in evicted[:20])
    more = f" and {len(evicted) - 20} more" if len(evicted) > 20 else ""  # noqa: PLR2004
    error = WorkspaceError(
        code,
        f"{message} Before the failure, eviction removed {len(evicted)} least "
        f"recently used files: {names}{more}.",
    )
    error.evicted = tuple(evicted)
    return error


@dataclass(frozen=True, slots=True)
class FileInfo:
    """One entry of a workspace listing.

    ``kind`` is ``file``, ``dir``, ``symlink`` or ``other`` (a FIFO, a
    socket or a device). Only regular files count towards the quota.
    """

    path: str
    kind: str
    size: int
    modified: str

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "path": self.path,
            "kind": self.kind,
            "size": self.size,
            "modified": self.modified,
        }


def _kind(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()


class ListingCache:
    """The folder data and the usage of one workspace for the folder route.

    Each workspace change (``AgentWorkspace.changed``) makes a new
    generation, and a result also expires after ``ttl`` seconds, for
    changes that the app does not see (sandbox code during a run). The
    lock lets one folder request of a workspace run at a time, so that
    repeated requests read the cache and do not fill the worker threads.
    """

    MAX_FOLDERS = 16

    def __init__(self, ttl: float = 5.0) -> None:
        self.ttl = ttl
        self.generation = 0
        self.lock = asyncio.Lock()
        self._folders: dict[str, tuple[int, float, dict[str, Any]]] = {}
        self._usage: tuple[int, float, tuple[int, int, bool]] | None = None

    def bump(self) -> None:
        """Forget every result: the workspace changed."""
        self.generation += 1
        self._folders.clear()
        self._usage = None

    def _fresh(self, generation: int, at: float) -> bool:
        return generation == self.generation and time.monotonic() - at < self.ttl

    def folder(self, path: str) -> dict[str, Any] | None:
        """The cached data of a folder, or ``None``."""
        item = self._folders.get(path)
        return item[2] if item and self._fresh(item[0], item[1]) else None

    def put_folder(self, path: str, generation: int, data: dict[str, Any]) -> None:
        """Keep the data of a folder that a walk of ``generation`` found."""
        if generation != self.generation:
            return
        self._folders.pop(path, None)
        while len(self._folders) >= self.MAX_FOLDERS:
            self._folders.pop(next(iter(self._folders)))
        self._folders[path] = (generation, time.monotonic(), data)

    def usage(self) -> tuple[int, int, bool] | None:
        """The cached usage, or ``None``."""
        item = self._usage
        return item[2] if item and self._fresh(item[0], item[1]) else None

    def put_usage(self, generation: int, value: tuple[int, int, bool]) -> None:
        """Keep the usage that a walk of ``generation`` found."""
        if generation == self.generation:
            self._usage = (generation, time.monotonic(), value)


class AgentWorkspace:
    """The workspace of one agent: safe file operations with a quota.

    ``workspace`` gives the same folder as a ``pydantic_ai`` ``Workspace``
    for the sandbox (task-36) and for spilled tool results (task-37). That
    object does not confine paths. Model tools must use the methods of
    this class, through the tool executor.

    Only a write creates the folder. A read of a missing folder finds no
    file. ``is_removed`` tells if the agent was deleted: then every call
    fails with ``not_found`` and nothing creates the folder again.
    """

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        agent_id: str,
        root: Path,
        quota_bytes: int,
        lock: asyncio.Lock,
        on_change: Callable[[str], None] | None = None,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        is_removed: Callable[[], bool] | None = None,
        cache: ListingCache | None = None,
        eviction: str = "lru",
        index: UseIndex | None = None,
    ) -> None:
        if not _AGENT_ID.fullmatch(agent_id):
            msg = f"not an agent ID: {agent_id!r}"
            raise ValueError(msg)
        self.agent_id = agent_id
        self.root = root
        self.quota_bytes = quota_bytes
        self.max_entries = max_entries
        self._lock = lock
        self._on_change = on_change
        self._is_removed = is_removed
        self._cache = cache if cache is not None else ListingCache()
        self.eviction = eviction
        self.index = index if index is not None else UseIndex(None, max_entries)

    # ------------------------------------------------------------ helpers

    def _refuse_removed(self) -> None:
        if self._is_removed is not None and self._is_removed():
            raise WorkspaceError(
                "not_found", "the agent was deleted, so its workspace is gone"
            )

    def _check_root(self) -> None:
        info = os.lstat(self.root)
        if not stat.S_ISDIR(info.st_mode):
            raise WorkspaceError(
                "workspace_path", "the workspace folder is not a folder"
            )

    def _ensure_root(self) -> None:
        """Create the folder for a write. Refuse after the agent was deleted."""
        self._refuse_removed()
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            self.root.mkdir(mode=0o700)
        self._check_root()

    def _open_root(self, *, create: bool = False) -> int:
        """Open the workspace folder. Without ``create``, a missing folder
        raises ``FileNotFoundError``."""
        if create:
            self._ensure_root()
        else:
            self._refuse_removed()
            self._check_root()
        return os.open(self.root, _DIR_FLAGS)

    def _open_parent(self, path: str) -> tuple[int, str, int]:
        """Open the existing folder that holds ``path``.

        Return its descriptor, the name, and the device of the workspace
        folder. Each folder opens with ``O_NOFOLLOW``, so a symlink fails
        the call.
        """
        *folders, name = _parts(path)
        try:
            fd = self._open_root()
        except FileNotFoundError as err:
            raise _path_error(path, err) from err
        try:
            root_dev = os.fstat(fd).st_dev
            for folder in folders:
                next_fd = os.open(folder, _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = next_fd
        except OSError as err:
            os.close(fd)
            raise _path_error(path, err) from err
        return fd, name, root_dev

    def _open_existing(self, path: str) -> tuple[int, str, list[str]]:
        """For a write: open the deepest existing folder of ``path``.

        Return its descriptor, the name, and the folders that do not exist
        yet. The write creates them only after its checks pass.
        """
        *folders, name = _parts(path)
        fd = self._open_root(create=True)
        try:
            for index, folder in enumerate(folders):
                try:
                    next_fd = os.open(folder, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    return fd, name, folders[index:]
                os.close(fd)
                fd = next_fd
        except OSError as err:
            os.close(fd)
            raise _path_error(path, err) from err
        return fd, name, []

    def _foreign_device(self, info: os.stat_result, root_dev: int) -> bool:
        """True if the file is on another file system than the workspace."""
        return info.st_dev != root_dev

    def _check_file(self, path: str, info: os.stat_result, root_dev: int) -> None:
        """Refuse a file that a read must not open (design section 13.5)."""
        if not stat.S_ISREG(info.st_mode):
            raise WorkspaceError("not_a_file", f"{path!r} is not a regular file")
        if info.st_nlink != 1:
            raise WorkspaceError(
                "workspace_path",
                f"{path!r} has other hard links; the workspace refuses it",
            )
        if self._foreign_device(info, root_dev):
            raise WorkspaceError(
                "workspace_path",
                f"{path!r} is on another file system; the workspace refuses it",
            )

    def _open_file(self, path: str) -> tuple[int, os.stat_result]:
        """Open a file for a read, after every check. Return the descriptor.

        ``O_NONBLOCK`` stops a FIFO from blocking the open.
        """
        dir_fd, name, root_dev = self._open_parent(path)
        try:
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=dir_fd,
                )
            except OSError as err:
                raise _path_error(path, err) from err
        finally:
            os.close(dir_fd)
        try:
            info = os.fstat(fd)
            self._check_file(path, info, root_dev)
        except BaseException:
            os.close(fd)
            raise
        return fd, info

    def _check_sync(
        self, path: str, *, must_exist: bool, readable: bool = False
    ) -> None:
        """Check each existing part of ``path``. Create and change nothing.

        With ``readable``, the last part must also pass the read checks of
        ``_check_file`` (a regular file, one hard link, the same device).
        """
        parts = _parts(path)
        try:
            fd = self._open_root()
        except FileNotFoundError:
            if must_exist:
                raise WorkspaceError(
                    "not_found", f"{path!r} does not exist in the workspace"
                ) from None
            return
        try:
            root_dev = os.fstat(fd).st_dev
            for index, part in enumerate(parts):
                try:
                    info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    if must_exist:
                        raise WorkspaceError(
                            "not_found", f"{path!r} does not exist in the workspace"
                        ) from None
                    return
                if stat.S_ISLNK(info.st_mode):
                    raise WorkspaceError(
                        "workspace_path",
                        f"{path!r} passes through a symlink; the workspace refuses it",
                    )
                if index == len(parts) - 1:
                    if readable:
                        self._check_file(path, info, root_dev)
                    return
                if not stat.S_ISDIR(info.st_mode):
                    raise WorkspaceError(
                        "workspace_path", f"{path!r} passes through a file"
                    )
                try:
                    next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
                except OSError as err:
                    raise _path_error(path, err) from err
                os.close(fd)
                fd = next_fd
        finally:
            os.close(fd)

    def _walk(
        self, *, clean: bool = False, removed: list[str] | None = None
    ) -> Generator[tuple[str, os.stat_result]]:
        """Each entry below the root with its ``lstat`` data.

        It follows no symlink and leaves out the temporary files. With
        ``clean``, it also removes them: only under the lock, where no
        write of the app runs, so each one is left over from a killed
        write. ``removed`` receives the path of each removed file. A
        missing folder has no entries.
        """
        try:
            root_fd = self._open_root()
        except FileNotFoundError:
            return
        try:
            for folder, dirs, files, dir_fd in os.fwalk(
                ".", dir_fd=root_fd, follow_symlinks=False
            ):
                prefix = "" if folder == "." else folder.removeprefix("./") + "/"
                for name in sorted(dirs) + sorted(files):
                    try:
                        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if _is_temp(name, info.st_mode):
                        if clean:
                            try:
                                os.unlink(name, dir_fd=dir_fd)
                            except OSError:
                                continue
                            if removed is not None:
                                removed.append(prefix + name)
                        continue
                    yield prefix + name, info
        finally:
            os.close(root_fd)

    def _scan(
        self, *, clean: bool = False, stop_after: int | None = None
    ) -> tuple[int, int]:
        """The bytes of the regular files and the count of entries.

        The walk stops when the count passes ``stop_after``, so that its
        cost has a limit.
        """
        used = self._root_size()
        entries = 0
        walk = self._walk(clean=clean)
        try:
            for _, info in walk:
                entries += 1
                used += disk_size(info)
                if stop_after is not None and entries > stop_after:
                    break
        finally:
            walk.close()
        return used, entries

    def _usage(self) -> int:
        return self._scan()[0]

    def _root_size(self) -> int:
        """The quota size of the workspace folder itself, or 0 if missing."""
        try:
            return disk_size(os.lstat(self.root))
        except FileNotFoundError:
            return 0

    def _existing_size(self, dir_fd: int, name: str) -> int | None:
        """The size of the entry that a write replaces, or ``None`` if none."""
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if stat.S_ISDIR(info.st_mode):
            raise WorkspaceError("not_a_file", f"{name!r} is a folder")
        return disk_size(info) if stat.S_ISREG(info.st_mode) else 0

    def _changed(self) -> None:
        self._cache.bump()
        if self._on_change is not None:
            self._on_change(self.agent_id)

    # ---------------------------------------------------------- sync core

    def _survey_sync(self, guard: Guard, limit: int) -> Survey:
        """Walk the workspace for eviction: totals and candidates.

        The totals count every entry, like ``_scan``. A candidate is an
        entry that is not a folder, is on the device of the workspace
        folder, and that ``guard`` does not protect. The walk follows no
        symlink and stops after ``limit`` entries. A folder that it cannot
        read makes the survey incomplete.
        """
        survey = Survey(self._root_size(), 0, [], set(), complete=True)
        try:
            root_fd = self._open_root()
        except FileNotFoundError:
            return survey
        now = time.time()

        def failed(_err: OSError) -> None:
            # A folder that the walk cannot read: the counts are too low.
            survey.complete = False

        try:
            root_dev = os.fstat(root_fd).st_dev
            walk = cast(
                "Generator[tuple[str, list[str], list[str], int]]",
                os.fwalk(".", dir_fd=root_fd, follow_symlinks=False, onerror=failed),
            )
            try:
                for folder, dirs, files, dir_fd in walk:
                    prefix = "" if folder == "." else folder.removeprefix("./") + "/"
                    for name in dirs + files:
                        try:
                            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if _is_temp(name, info.st_mode):
                            continue
                        survey.entries += 1
                        survey.used += disk_size(info)
                        if survey.entries > limit:
                            survey.complete = False
                            return survey
                        text = safe_text(prefix + name)
                        survey.present.add(text)
                        if (
                            stat.S_ISDIR(info.st_mode)
                            or info.st_dev != root_dev
                            or guard.protects(text)
                        ):
                            continue
                        survey.candidates.append(
                            Candidate(
                                prefix + name,
                                text,
                                disk_size(info),
                                last_use(info, guard.record(text), now),
                                info.st_ino,
                                late=text in guard.late,
                            )
                        )
            finally:
                walk.close()
        finally:
            os.close(root_fd)
        return survey

    def _evict_sync(
        self,
        guard: Guard,
        *,
        need_bytes: int,
        need_entries: int,
        evicted: list[str] | None = None,
    ) -> tuple[list[str], set[str]] | None:
        """Remove the least recently used files until a change fits.

        Run it only under the lock. Return the removed paths (safe text)
        and the paths that the complete walk found, or ``None`` if the
        walk did not finish or the change cannot fit: then nothing is
        removed. ``evicted`` receives each removed path at once, so that a
        caller still knows them if a later step fails.
        """
        survey = self._survey_sync(guard, 2 * self.max_entries + 1)
        if not survey.complete:
            return None
        chosen = plan(
            survey,
            need_bytes=need_bytes,
            need_entries=need_entries,
            quota=self.quota_bytes,
            max_entries=self.max_entries,
            late_first=guard.late_first,
        )
        if chosen is None:
            return None
        removed = evicted if evicted is not None else []
        start = len(removed)
        if chosen:
            root_fd = self._open_root()
            try:
                root_dev = os.fstat(root_fd).st_dev
                for candidate in chosen:
                    if remove(root_fd, root_dev, candidate, guard.keeps_folder):
                        removed.append(candidate.text)
            finally:
                os.close(root_fd)
        mine = removed[start:]
        return mine, survey.present - set(mine)

    def _fit_error(self, code: str, size: int, used: int) -> WorkspaceError:
        hint = (
            "Eviction could not free enough space: the rest is pinned, under "
            "keep/, or part of this write. "
            if self.eviction == "lru"
            else ""
        )
        if code == "workspace_entries":
            return WorkspaceError(
                "workspace_entries",
                f"the workspace holds at most {self.max_entries} files and "
                f"folders. {hint}Delete files with workspace.delete, or ask a "
                "person to raise the limit. Nothing was written.",
            )
        return WorkspaceError(
            "workspace_quota",
            f"the write needs {size} bytes; the workspace uses "
            f"{used} of {self.quota_bytes} bytes. {hint}Delete files with "
            "workspace.delete, or ask a person to raise the quota. "
            "Nothing was written.",
        )

    def _fit_sync(
        self, guard: Guard, size: int, old: int, new_entries: int, evicted: list[str]
    ) -> tuple[int, set[str] | None]:
        """Check that a write fits. Evict files first if it does not.

        ``old`` is the size of the file that the write replaces. Return the
        used bytes after the write and the paths that the eviction walk
        found. ``evicted`` receives the evicted paths. Raise if the write
        does not fit.
        """
        present: set[str] | None = None
        used, entries = self._scan(clean=True, stop_after=self.max_entries)
        fits_entries = entries + new_entries <= self.max_entries
        after = used - old + size
        if (not fits_entries or after > self.quota_bytes) and self.eviction == "lru":
            outcome = self._evict_sync(
                guard,
                need_bytes=size - old,
                need_entries=new_entries,
                evicted=evicted,
            )
            if outcome is not None:
                present = outcome[1]
                used, entries = self._scan(stop_after=self.max_entries)
                fits_entries = entries + new_entries <= self.max_entries
                after = used - old + size
        if not fits_entries:
            raise self._fit_error("workspace_entries", size, used)
        if after > self.quota_bytes:
            raise self._fit_error("workspace_quota", size, used)
        return after, present

    def _store_sync(
        self,
        path: str,
        size: int,
        fill: Callable[[int], int],
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Write ``size`` bytes to ``path``. ``fill`` writes them to a descriptor.

        The order: open the existing folders, walk the workspace (and remove
        left-over temporary files), check the entry limit and the quota,
        evict the least recently used files if the write does not fit and
        eviction is on, then create the missing folders and write. A refused
        write changes nothing, unless eviction already removed files: then
        the error lists them (``WorkspaceError.evicted``).
        """
        evicted: list[str] = []
        try:
            return self._store_steps(path, size, fill, guard, evicted)
        except WorkspaceError as err:
            if not evicted:
                raise
            raise _after_eviction(err.code, err.message, evicted) from err
        except OSError as err:
            if not evicted:
                raise
            message = f"{path!r}: {err.strerror}"
            raise _after_eviction("workspace_error", message, evicted) from err

    def _store_steps(
        self,
        path: str,
        size: int,
        fill: Callable[[int], int],
        guard: Guard | None,
        evicted: list[str],
    ) -> dict[str, Any]:
        """The steps of ``_store_sync``."""
        guard = guard if guard is not None else Guard(paths=frozenset({path}))
        dir_fd, name, missing = self._open_existing(path)
        try:
            old = None if missing else self._existing_size(dir_fd, name)
            new_entries = len(missing) + (1 if old is None else 0)
            after, present = self._fit_sync(guard, size, old or 0, new_entries, evicted)
            for folder in missing:
                try:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(folder, 0o700, dir_fd=dir_fd)
                    next_fd = os.open(folder, _DIR_FLAGS, dir_fd=dir_fd)
                except OSError as err:
                    raise _path_error(path, err) from err
                os.close(dir_fd)
                dir_fd = next_fd
            temp = _TEMP_PREFIX + secrets.token_hex(8)
            fd = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            try:
                try:
                    written = fill(fd)
                finally:
                    os.close(fd)
                os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temp, dir_fd=dir_fd)
                raise
        finally:
            os.close(dir_fd)
        result: dict[str, Any] = {
            "path": path,
            "bytes": written,
            "used_bytes": after - size + written,
        }
        if evicted:
            result.update(report(evicted))
            result["_evicted_all"] = list(evicted)
        if present is not None:
            result["_present"] = present
        return result

    def _write_sync(
        self, path: str, data: bytes, guard: Guard | None = None
    ) -> dict[str, Any]:
        return self._store_sync(path, len(data), lambda fd: _write_all(fd, data), guard)

    def _copy_sync(
        self, source: str, destination: str, guard: Guard | None = None
    ) -> dict[str, Any]:
        src_fd, info = self._open_file(source)
        try:
            size = info.st_size
            return self._store_sync(
                destination, size, lambda fd: _copy_range(src_fd, fd, size), guard
            )
        finally:
            os.close(src_fd)

    def _read_sync(self, path: str, offset: int, limit: int) -> tuple[bytes, int]:
        fd, info = self._open_file(path)
        try:
            return os.pread(fd, limit, offset), info.st_size
        finally:
            os.close(fd)

    def _delete_sync(self, path: str) -> str:
        dir_fd, name, _ = self._open_parent(path)
        try:
            try:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError as err:
                raise _path_error(path, err) from err
            if stat.S_ISDIR(info.st_mode):
                # rmtree with dir_fd works on descriptors and follows no symlink.
                shutil.rmtree(name, dir_fd=dir_fd)
            else:
                os.unlink(name, dir_fd=dir_fd)
            return _kind(info.st_mode)
        finally:
            os.close(dir_fd)

    def _clear_sync(self) -> int:
        count = 0
        try:
            root_fd = self._open_root()
        except FileNotFoundError:
            return 0
        try:
            # A descriptor, not a path: Path.iterdir cannot list it.
            for name in os.listdir(root_fd):  # noqa: PTH208
                info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(name, dir_fd=root_fd)
                else:
                    os.unlink(name, dir_fd=root_fd)
                count += 1
        finally:
            os.close(root_fd)
        return count

    def _use_facts(self, text: str, info: os.stat_result, now: float) -> dict[str, Any]:
        """The last use and the pinned state of one entry for a listing."""
        facts: dict[str, Any] = {"pinned": self.index.pinned_by(text) is not None}
        facts["last_used"] = (
            _iso(last_use(info, self.index.last_use(text), now))
            if stat.S_ISREG(info.st_mode)
            else None
        )
        return facts

    def _list_sync(self) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        used = self._root_size()
        total = 0
        now = time.time()
        for path, info in self._walk():
            used += disk_size(info)
            total += 1
            if len(entries) < MAX_LIST_ENTRIES:
                kind = _kind(info.st_mode)
                size = info.st_size if kind == "file" else 0
                text = safe_text(path)
                entries.append(
                    FileInfo(text, kind, size, _iso(info.st_mtime)).to_data()
                    | self._use_facts(text, info, now)
                )
        entries.sort(key=lambda e: e["path"])
        return {
            "files": entries,
            "count": total,
            "truncated": total > len(entries),
            "used_bytes": used,
            "quota_bytes": self.quota_bytes,
            "max_entries": self.max_entries,
            "eviction": self.eviction,
            "pins": self.index.pins,
        }

    def _open_folder(self, path: str) -> int | None:
        """Open a folder of the workspace. ``""`` is the workspace folder.

        Each folder opens with ``O_NOFOLLOW``, so a symlink fails the call.
        Return ``None`` when the workspace folder does not exist yet.
        """
        try:
            fd = self._open_root()
        except FileNotFoundError:
            if path:
                raise WorkspaceError(
                    "not_found", f"{path!r} does not exist in the workspace"
                ) from None
            return None
        if not path:
            return fd
        try:
            for folder in _parts(path):
                next_fd = os.open(folder, _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = next_fd
        except BaseException as err:
            os.close(fd)
            if isinstance(err, OSError):
                raise _path_error(path, err) from err
            raise
        return fd

    def _folder_entries(
        self, fd: int, prefix: str
    ) -> tuple[list[dict[str, Any]], bool]:
        """The entries of one open folder: at most ``max_entries`` of them.

        Return the entries and ``True`` when the folder has more. Sandbox
        code can make a folder with very many entries, so the work has a
        limit.
        """
        entries: list[dict[str, Any]] = []
        truncated = False
        now = time.time()
        with os.scandir(fd) as scan:
            for item in scan:
                try:
                    info = item.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if _is_temp(item.name, info.st_mode):
                    continue
                if len(entries) >= self.max_entries:
                    truncated = True
                    break
                kind = _kind(info.st_mode)
                text = safe_text(item.name)
                entry: dict[str, Any] = {
                    "name": text,
                    "path": prefix + text,
                    "kind": kind,
                    "size": info.st_size if kind == "file" else 0,
                    "modified": _iso(info.st_mtime),
                    "addressable": text == item.name and _addressable(prefix + text),
                    "_raw": item.name,
                    "_mtime": info.st_mtime,
                    **self._use_facts(prefix + text, info, now),
                }
                if kind == "dir":
                    entry["entries"] = 0
                    entry["total_bytes"] = 0
                entries.append(entry)
        return entries, truncated

    def _folder_totals(self, fd: int, entries: list[dict[str, Any]]) -> bool:
        """Add ``entries`` and ``total_bytes`` to each sub-folder entry.

        One walk of the folder counts at most ``max_entries`` entries. It
        follows no symlink. Return ``True`` when the walk stopped early, so
        that the totals are lower bounds.
        """
        owners = {e["_raw"]: e for e in entries if e["kind"] == "dir"}
        budget = self.max_entries
        # A generator: close() releases its folder descriptors at once.
        walk = cast(
            "Generator[tuple[str, list[str], list[str], int]]",
            os.fwalk(".", dir_fd=fd, follow_symlinks=False),
        )
        try:
            for folder, dirs, files, dir_fd in walk:
                if folder == ".":
                    # Walk only into the listed sub-folders.
                    dirs[:] = [d for d in dirs if d in owners]
                    continue
                owner = owners[folder.removeprefix("./").split("/", 1)[0]]
                for name in dirs + files:
                    try:
                        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if _is_temp(name, info.st_mode):
                        continue
                    budget -= 1
                    if budget < 0:
                        return True
                    owner["entries"] += 1
                    if stat.S_ISREG(info.st_mode):
                        owner["total_bytes"] += info.st_size
        finally:
            walk.close()
        return False

    def _folder_data(self, path: str) -> dict[str, Any]:
        """The entries of a folder with totals, from the cache if fresh."""
        cached = self._cache.folder(path)
        if cached is not None:
            return cached
        generation = self._cache.generation
        fd = self._open_folder(path)
        data: dict[str, Any] = {
            "entries": [],
            "listing_truncated": False,
            "totals_truncated": False,
        }
        if fd is not None:
            try:
                prefix = f"{path}/" if path else ""
                entries, truncated = self._folder_entries(fd, prefix)
                data["entries"] = entries
                data["listing_truncated"] = truncated
                data["totals_truncated"] = self._folder_totals(fd, entries)
            finally:
                os.close(fd)
        for entry in data["entries"]:
            del entry["_raw"]
        self._cache.put_folder(path, generation, data)
        return data

    def _usage_data(self) -> tuple[int, int, bool]:
        """The used bytes, the entry count, and ``True`` if the walk stopped."""
        cached = self._cache.usage()
        if cached is not None:
            return cached
        generation = self._cache.generation
        used, entries = self._scan(stop_after=self.max_entries)
        result = (used, min(entries, self.max_entries), entries > self.max_entries)
        self._cache.put_usage(generation, result)
        return result

    def _folder_sync(
        self, path: str, *, sort: str, order: str, offset: int, limit: int
    ) -> dict[str, Any]:
        data = self._folder_data(path)
        entries: list[dict[str, Any]] = list(data["entries"])

        def key(entry: dict[str, Any]) -> tuple[Any, ...]:
            if sort == "size":
                value: Any = entry.get("total_bytes", entry["size"])
            elif sort == "modified":
                value = entry["_mtime"]
            elif sort == "last_used":
                value = entry["last_used"] or ""
            else:
                value = entry["name"].casefold()
            return (value, entry["name"])

        entries.sort(key=key, reverse=order == "desc")
        # Folders come first in each order.
        entries.sort(key=lambda e: e["kind"] != "dir")
        page = [
            {k: v for k, v in e.items() if k != "_mtime"}
            for e in entries[offset : offset + limit]
        ]
        end = offset + len(page)
        used, total, partial = self._usage_data()
        return {
            "path": path,
            "entries": page,
            "count": len(entries),
            "offset": offset,
            "limit": limit,
            "sort": sort,
            "order": order,
            "truncated": end < len(entries),
            "next_offset": end if end < len(entries) else None,
            "listing_truncated": data["listing_truncated"],
            "totals_truncated": data["totals_truncated"],
            "used_bytes": used,
            "used_partial": partial,
            "workspace_entries": total,
            "quota_bytes": self.quota_bytes,
            "max_entries": self.max_entries,
            "eviction": self.eviction,
            "pins": self.index.pins,
        }

    def _sweep_sync(self) -> int:
        """Remove every left-over temporary file. Return the count removed."""
        removed: list[str] = []
        for _ in self._walk(clean=True, removed=removed):
            pass
        return len(removed)

    # ------------------------------------------------------------ public

    @property
    def lock(self) -> asyncio.Lock:
        """The per-agent lock of the quota check and the writes.

        The sandbox (task-36) holds it for a whole run, so that a tool
        write and sandbox code never change the folder at the same time.
        """
        return self._lock

    def changed(self) -> None:
        """Tell the listeners that the folder changed (after a sandbox run)."""
        self._changed()

    @property
    def workspace(self) -> Workspace:
        """The folder as a ``pydantic_ai`` workspace (task-36, task-37).

        It creates the folder. It does not confine paths: give it to a
        sandbox, never to the model as a tool.
        """
        self._ensure_root()
        return Workspace(LocalWorkspaceBackend(self.root))

    async def check(
        self, path: str, *, must_exist: bool = False, readable: bool = False
    ) -> None:
        """Check a path before a call: no symlink and no file on the way.

        The tools run it in ``authorize``. It changes nothing. Each file
        operation checks the path again, because the folder can change.
        ``readable`` also applies the read checks to the file (one hard
        link, the same file system).
        """
        await asyncio.to_thread(
            self._check_sync, path, must_exist=must_exist, readable=readable
        )

    def _guard(
        self,
        paths: Iterable[str],
        prefixes: Iterable[str] = (),
        late: Iterable[str] = (),
        *,
        late_first: bool = False,
    ) -> Guard:
        """What an eviction must not remove. Build it under the lock."""
        return Guard(
            frozenset(paths),
            tuple(prefixes),
            tuple(self.index.pins),
            self.index.snapshot() if self.eviction == "lru" else None,
            frozenset(late),
            late_first,
        )

    async def _ready(self) -> None:
        """Load the use index (once, in a worker thread)."""
        await self.index.load()

    def _settle(self, evicted: Iterable[str], present: set[str] | None) -> None:
        """Update the use index after an eviction.

        ``present`` comes only from a complete walk. Then the records and
        pins of paths that the walk did not find go too.
        """
        self.index.forget(evicted)
        if present is not None:
            self.index.keep_only(present)

    async def _store(
        self,
        call: Callable[[Guard], dict[str, Any]],
        used: Iterable[str],
        protect: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Run a write under the lock and update the use index.

        The guard protects ``used`` and the folders in ``protect``; it is
        built under the lock, so it sees every pin. If the write fails after
        an eviction removed files, the index forgets them and the listeners
        hear of the change before the error goes on.
        """
        used = list(used)
        await self._ready()
        try:
            async with self._lock:
                guard = self._guard(used, protect)
                try:
                    result = await asyncio.to_thread(call, guard)
                except WorkspaceError as err:
                    self._settle(err.evicted, None)
                    raise
                result = self._stored(result, used)
        except WorkspaceError as err:
            if err.evicted:
                await self._save(force=False)
                self._changed()
            raise
        await self._save(force=False)
        self._changed()
        return result

    def _stored(self, result: dict[str, Any], used: Iterable[str]) -> dict[str, Any]:
        """Update the use index after a write. Return the public result."""
        evicted: list[str] = result.pop("_evicted_all", [])
        self._settle(evicted, result.pop("_present", None))
        for path in used:
            self.index.touch(path)
        return result

    async def _save(self, *, force: bool) -> None:
        """Save the use index: at once with ``force``, else at most every
        ``SAVE_SECONDS``. A failed save only logs a warning."""
        if self._is_removed is not None and self._is_removed():
            return
        async with self.index.save_lock:
            taken = self.index.take_save(force=force)
            if taken is None:
                return
            data, durable = taken
            try:
                await asyncio.to_thread(self.index.save_sync, data, durable=durable)
            except OSError as err:
                _LOG.warning(
                    "cannot save the use index of agent %s: %s", self.agent_id, err
                )

    async def _used(self, path: str) -> None:
        """Record an app read of ``path``."""
        await self._ready()
        self.index.touch(path)
        await self._save(force=False)

    async def note_use(self, path: str) -> None:
        """Record an app read that did not go through this class (a download)."""
        await self._used(path)

    async def write_bytes(
        self, path: str, data: bytes, *, protect: Iterable[str] = ()
    ) -> dict[str, Any]:
        """Write a file. Fail with ``workspace_quota`` or ``workspace_entries``
        and write nothing if the write would pass a limit.

        With eviction on, the write first removes the least recently used
        files until it fits. ``protect`` names folders whose content stays.
        The result then lists the removed paths (``evicted``).
        """
        return await self._store(
            lambda guard: self._write_sync(path, data, guard), [path], protect
        )

    async def read(
        self, path: str, offset: int = 0, limit: int = DEFAULT_READ_BYTES
    ) -> dict[str, Any]:
        """Read at most ``limit`` bytes of a file from ``offset``.

        A clipped read ends at the last line break in the part, if it has
        one, so that ``next_offset`` starts a new line.
        """
        limit = max(1, min(limit, MAX_READ_BYTES))
        offset = max(0, min(offset, MAX_QUOTA_BYTES))
        chunk, size = await asyncio.to_thread(self._read_sync, path, offset, limit)
        await self._used(path)
        end = offset + len(chunk)
        if end < size:
            cut = chunk.rfind(b"\n")
            if cut > 0:
                chunk = chunk[: cut + 1]
                end = offset + len(chunk)
        return {
            "path": path,
            "size": size,
            "offset": offset,
            "content": chunk.decode("utf-8", errors="replace"),
            "truncated": end < size,
            "next_offset": end if end < size else None,
        }

    async def read_all(self, path: str, max_bytes: int) -> bytes:
        """Read a whole file. Fail if it is larger than ``max_bytes``."""
        data, size = await asyncio.to_thread(self._read_sync, path, 0, max_bytes + 1)
        await self._used(path)
        if size > max_bytes or len(data) > max_bytes:
            raise WorkspaceError(
                "too_large", f"{path!r} has {size} bytes; the limit is {max_bytes}"
            )
        return data

    async def copy(self, source: str, destination: str) -> dict[str, Any]:
        """Copy a file inside the workspace, in parts. The quota applies."""
        return await self._store(
            lambda guard: self._copy_sync(source, destination, guard),
            [source, destination],
        )

    async def delete(self, path: str) -> dict[str, Any]:
        """Delete a file, a symlink or a folder with its content."""
        await self._ready()
        async with self._lock:
            kind = await asyncio.to_thread(self._delete_sync, path)
            self.index.forget([path], folder=kind == "dir")
            self.index.mark_durable()
        await self._save(force=True)
        self._changed()
        return {"deleted": path, "kind": kind}

    async def clear(self) -> int:
        """Delete every entry of the workspace. Return the count of top entries."""
        await self._ready()
        async with self._lock:
            count = await asyncio.to_thread(self._clear_sync)
            self.index.clear()
        await self._save(force=True)
        self._changed()
        return count

    async def listing(self) -> dict[str, Any]:
        """The entries, the used bytes, the quota and the entry limit."""
        await self._ready()
        return await asyncio.to_thread(self._list_sync)

    async def folder(
        self,
        path: str = "",
        *,
        sort: str = "name",
        order: str = "asc",
        offset: int = 0,
        limit: int = DEFAULT_FOLDER_PAGE,
    ) -> dict[str, Any]:
        """One page of the entries of one folder, not recursive.

        ``path`` ``""`` is the workspace folder. Folders come first. Each
        folder entry has ``entries`` and ``total_bytes`` of its content.
        """
        if sort not in FOLDER_SORTS or order not in {"asc", "desc"}:
            msg = f"sort is one of {FOLDER_SORTS} and order is asc or desc"
            raise ValueError(msg)
        limit = max(1, min(limit, MAX_FOLDER_PAGE))
        offset = max(0, offset)
        await self._ready()
        async with self._cache.lock:
            return await asyncio.to_thread(
                self._folder_sync,
                path,
                sort=sort,
                order=order,
                offset=offset,
                limit=limit,
            )

    async def preview(
        self, path: str, offset: int = 0, length: int = DEFAULT_PREVIEW_BYTES
    ) -> dict[str, Any]:
        """A part of a file for the file preview of the management API.

        A text part never ends inside a UTF-8 sequence. A part with a NUL
        byte or with bytes that are not UTF-8 is binary: it has no
        ``content``. ``offset`` should be 0 or a ``next_offset``.
        """
        # A UTF-8 character has at most 4 bytes, so a part of 4 bytes or more
        # always moves on.
        length = max(MIN_PREVIEW_BYTES, min(length, MAX_PREVIEW_BYTES))
        offset = max(0, min(offset, MAX_QUOTA_BYTES))
        data, size = await asyncio.to_thread(self._read_sync, path, offset, length)
        await self._used(path)
        end = offset + len(data)
        content: str | None = None
        if b"\0" not in data:
            decoder = codecs.getincrementaldecoder("utf-8")("strict")
            try:
                content = decoder.decode(data, final=end >= size)
            except UnicodeDecodeError:
                content = None
            else:
                end -= len(decoder.getstate()[0])
        binary = content is None
        guessed = mimetypes.guess_type(path.rsplit("/", 1)[-1], strict=False)[0]
        content_type = guessed or (
            "application/octet-stream" if binary else "text/plain"
        )
        return {
            "path": path,
            "size": size,
            "offset": offset,
            "length": end - offset,
            "content": content,
            "binary": binary,
            "content_type": content_type,
            "truncated": end < size,
            "next_offset": end if end < size else None,
        }

    def open_for_download(self, path: str) -> tuple[int, int]:
        """Open a file after every read check. Return the descriptor and size.

        The caller closes the descriptor. Run it in a worker thread.
        """
        fd, info = self._open_file(path)
        return fd, info.st_size

    async def pin(self, path: str) -> dict[str, Any]:
        """Pin a file or a folder: eviction never removes it.

        The path must exist. A path under ``keep/`` is pinned already.
        """
        _parts(path)
        await self._ready()
        if is_under(path, KEEP_DIR):
            return {
                "pinned": path,
                "changed": False,
                "by": KEEP_DIR,
                "pins": self.index.pins,
            }
        async with self._lock:
            await asyncio.to_thread(self._check_sync, path, must_exist=True)
            try:
                changed = self.index.pin(path)
            except ValueError as err:
                raise WorkspaceError("too_many_pins", str(err)) from err
        await self._save(force=True)
        self._changed()
        return {
            "pinned": path,
            "changed": changed,
            "by": "pin",
            "pins": self.index.pins,
        }

    async def unpin(self, path: str) -> dict[str, Any]:
        """Remove a path from the pin list. ``keep/`` stays pinned."""
        _parts(path)
        if is_under(path, KEEP_DIR):
            raise WorkspaceError(
                "workspace_path",
                "files under keep/ are always pinned; move the file out of keep/",
            )
        await self._ready()
        async with self._lock:
            changed = self.index.unpin(path)
        await self._save(force=True)
        self._changed()
        return {"unpinned": path, "changed": changed, "pins": self.index.pins}

    async def note_run_files(self, paths: Iterable[str]) -> None:
        """Record the new and changed files of a sandbox run as used now.

        Sandbox code can set old times on fresh files (``tar -x``,
        ``cp -p``, ``touch -d``), so the file times alone would make them
        look old. Only paths that the routes can name get a record.
        """
        await self._ready()
        now = time.time()
        for path in paths:
            if _addressable(path):
                self.index.touch(path, now)

    async def evict_after_run(
        self,
        late: Iterable[str],
        *,
        runaway: bool = False,
        need_bytes: int = 0,
    ) -> list[str]:
        """Bring the workspace back under its limits around a sandbox run.

        The caller holds the lock (the sandbox holds it for the whole run).
        The files in ``late`` (the run's new and changed files, safe text)
        go only after every other candidate. With ``runaway`` (the quota
        watch stopped the run), they go first instead, so that one runaway
        run cannot empty the workspace. ``need_bytes`` asks for free room
        (a run needs at least one free byte to start). Return the removed
        paths. With eviction off, or if the candidates are not enough, it
        removes nothing.
        """
        if self.eviction != "lru":
            return []
        if not self._lock.locked():
            msg = "evict_after_run needs the workspace lock"
            raise RuntimeError(msg)
        await self._ready()
        guard = self._guard((), late=late, late_first=runaway)
        outcome = await asyncio.to_thread(
            self._evict_sync, guard, need_bytes=need_bytes, need_entries=0
        )
        if outcome is None:
            return []
        evicted, present = outcome
        self._settle(evicted, present)
        await self._save(force=False)
        return evicted

    async def usage(self) -> int:
        """The total size of the regular files in bytes."""
        return await asyncio.to_thread(self._usage)

    async def sweep(self) -> int:
        """Remove left-over temporary files under the lock. Return the count."""
        async with self._lock:
            return await asyncio.to_thread(self._sweep_sync)


class Workspaces:
    """The workspaces of every agent, under ``<data folder>/workspaces``.

    ``default_quota_mb`` gives the quota of an agent whose definition sets
    none (the ``workspace_quota_mb`` setting). ``max_entries`` gives the
    entry limit (the ``workspace_max_entries`` setting). ``on_change``
    receives the agent ID after each change of a workspace.

    After ``remove``, ``get`` refuses the agent ID with ``not_found``, and
    a workspace object that a running turn still holds can no longer create
    the folder.

    The use index of each agent (``usage.py``) is a file in ``index_dir``,
    by default ``<data folder>/workspace-index``: outside every workspace,
    so sandbox code cannot change it.
    """

    def __init__(
        self,
        base: Path,
        default_quota_mb: Callable[[], int],
        on_change: Callable[[str], None] | None = None,
        *,
        max_entries: Callable[[], int] | None = None,
        index_dir: Path | None = None,
    ) -> None:
        self.base = base
        self.index_dir = index_dir if index_dir is not None else base.parent / INDEX_DIR
        self._default_quota_mb = default_quota_mb
        self._max_entries = max_entries
        self._on_change = on_change
        self._locks: dict[str, asyncio.Lock] = {}
        self._caches: dict[str, ListingCache] = {}
        self._indexes: dict[str, UseIndex] = {}
        self._removed: set[str] = set()

    def quota_mb(self, quota_mb: int | None) -> int:
        """The effective quota in MiB for a definition value."""
        return quota_mb if quota_mb is not None else self._default_quota_mb()

    def max_entries(self) -> int:
        """The effective entry limit."""
        return self._max_entries() if self._max_entries else DEFAULT_MAX_ENTRIES

    def index(self, agent_id: str) -> UseIndex:
        """The use index of one agent. The first call reads its file."""
        index = self._indexes.get(agent_id)
        if index is None:
            index = UseIndex(self.index_dir / f"{agent_id}.json", self.max_entries())
            self._indexes[agent_id] = index
        return index

    def get(
        self, agent_id: str, quota_mb: int | None = None, eviction: str = "lru"
    ) -> AgentWorkspace:
        """The workspace of one agent.

        ``quota_mb`` and ``eviction`` are the definition values.
        """
        if not _AGENT_ID.fullmatch(agent_id):
            msg = f"not an agent ID: {agent_id!r}"
            raise ValueError(msg)
        if agent_id in self._removed:
            raise WorkspaceError(
                "not_found", "the agent was deleted, so its workspace is gone"
            )
        lock = self._locks.setdefault(agent_id, asyncio.Lock())
        return AgentWorkspace(
            agent_id,
            self.base / agent_id,
            self.quota_mb(quota_mb) * MIB,
            lock,
            self._on_change,
            max_entries=self.max_entries(),
            is_removed=lambda: agent_id in self._removed,
            cache=self._caches.setdefault(agent_id, ListingCache()),
            eviction=eviction,
            index=self.index(agent_id),
        )

    def for_agent(self, agent: Any) -> AgentWorkspace:
        """The workspace of an agent snapshot, with its definition values."""
        config = agent.definition.workspace
        return self.get(agent.id, config.quota_mb, config.eviction)

    def _remove_sync(self, agent_id: str) -> bool:
        path = self.base / agent_id
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(path)
        else:
            path.unlink()
        return True

    async def remove(self, agent_id: str) -> bool:
        """Remove the folder of a deleted agent. Return True if it existed.

        The agent is marked as removed under its lock, so a write that
        waits for the lock finds the mark and creates nothing.
        """
        return await self._drop(agent_id, mark=True)

    async def remove_folder(self, agent_id: str) -> bool:
        """Remove the folder of a live agent. Return True if it existed.

        For a code agent (design-code-first 18): it has no analysis
        workspace, so its old folder can go. The agent is not marked as
        removed, so a read then finds an empty workspace, not ``not_found``.
        """
        return await self._drop(agent_id, mark=False)

    async def _drop(self, agent_id: str, *, mark: bool) -> bool:
        if not _AGENT_ID.fullmatch(agent_id):
            return False
        lock = self._locks.setdefault(agent_id, asyncio.Lock())
        async with lock:
            if mark:
                self._removed.add(agent_id)
            removed = await asyncio.to_thread(self._remove_sync, agent_id)
            self._indexes.pop(agent_id, None)
            self._caches.pop(agent_id, None)
            # The file goes without a read: it may be large or broken.
            await asyncio.to_thread(
                UseIndex.remove_file_sync, self.index_dir / f"{agent_id}.json"
            )
        self._locks.pop(agent_id, None)
        if removed and self._on_change is not None:
            self._on_change(agent_id)
        return removed

    async def _names(self) -> list[str]:
        def names() -> list[str]:
            try:
                return sorted(p.name for p in self.base.iterdir())
            except FileNotFoundError:
                return []

        return [n for n in await asyncio.to_thread(names) if _AGENT_ID.fullmatch(n)]

    async def remove_orphans(self, live_ids: set[str]) -> list[str]:
        """Remove the folders of agents that no longer exist."""
        removed = []
        for name in await self._names():
            if name not in live_ids:
                await self.remove(name)
                removed.append(name)

        def stale_indexes() -> list[Path]:
            try:
                files = list(self.index_dir.iterdir())
            except FileNotFoundError:
                return []
            return [
                f
                for f in files
                if _AGENT_ID.fullmatch(f.stem) and f.stem not in live_ids
            ]

        for file in await asyncio.to_thread(stale_indexes):
            await asyncio.to_thread(file.unlink, missing_ok=True)
        return removed

    def _sweep_index_sync(self) -> int:
        """Remove ``.<agent ID>.json.<hex>`` files: saves that a crash cut."""
        count = 0
        try:
            files = list(self.index_dir.iterdir())
        except FileNotFoundError:
            return 0
        for file in files:
            name = file.name
            stem = name[1:].split(".json.", 1)[0]
            if name.startswith(".") and ".json." in name and _AGENT_ID.fullmatch(stem):
                with contextlib.suppress(FileNotFoundError):
                    file.unlink()
                    count += 1
        return count

    async def flush(self) -> None:
        """Save every use index that has unsaved changes (at stop)."""
        for agent_id, index in list(self._indexes.items()):
            async with index.save_lock:
                taken = index.take_save(force=True)
                if taken is None:
                    continue
                try:
                    await asyncio.to_thread(index.save_sync, taken[0], durable=True)
                except OSError as err:
                    _LOG.warning(
                        "cannot save the use index of agent %s: %s", agent_id, err
                    )

    async def sweep(self) -> int:
        """Remove the temporary files that killed writes left behind.

        The app runs it at start. An error in one workspace does not stop
        the others. It also removes the temporary files of use index saves
        that a crash left in the index folder. Return the count removed.
        """
        count = await asyncio.to_thread(self._sweep_index_sync)
        for name in await self._names():
            try:
                count += await self.get(name).sweep()
            except OSError, WorkspaceError:
                _LOG.warning("cannot clean the workspace of agent %s", name)
        return count
