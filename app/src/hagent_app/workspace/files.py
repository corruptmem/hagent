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
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from pydantic_ai.workspaces import LocalWorkspaceBackend, Workspace

from hagent_app.tools.stores import StoreError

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
FOLDER_SORTS = ("name", "size", "modified")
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
    """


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

    def _store_sync(
        self, path: str, size: int, fill: Callable[[int], int]
    ) -> dict[str, Any]:
        """Write ``size`` bytes to ``path``. ``fill`` writes them to a descriptor.

        The order: open the existing folders, walk the workspace (and remove
        left-over temporary files), check the entry limit and the quota,
        then create the missing folders and write. A refused write changes
        nothing.
        """
        dir_fd, name, missing = self._open_existing(path)
        try:
            old = None if missing else self._existing_size(dir_fd, name)
            used, entries = self._scan(clean=True, stop_after=self.max_entries)
            new_entries = len(missing) + (1 if old is None else 0)
            if entries + new_entries > self.max_entries:
                raise WorkspaceError(
                    "workspace_entries",
                    f"the workspace holds at most {self.max_entries} files and "
                    "folders. Delete files with workspace.delete, or ask a "
                    "person to raise the limit. Nothing was written.",
                )
            after = used - (old or 0) + size
            if after > self.quota_bytes:
                raise WorkspaceError(
                    "workspace_quota",
                    f"the write needs {size} bytes; the workspace uses "
                    f"{used} of {self.quota_bytes} bytes. Delete files with "
                    "workspace.delete, or ask a person to raise the quota. "
                    "Nothing was written.",
                )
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
        return {"path": path, "bytes": written, "used_bytes": after - size + written}

    def _write_sync(self, path: str, data: bytes) -> dict[str, Any]:
        return self._store_sync(path, len(data), lambda fd: _write_all(fd, data))

    def _copy_sync(self, source: str, destination: str) -> dict[str, Any]:
        src_fd, info = self._open_file(source)
        try:
            size = info.st_size
            return self._store_sync(
                destination, size, lambda fd: _copy_range(src_fd, fd, size)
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

    def _list_sync(self) -> dict[str, Any]:
        entries: list[FileInfo] = []
        used = self._root_size()
        total = 0
        for path, info in self._walk():
            used += disk_size(info)
            total += 1
            if len(entries) < MAX_LIST_ENTRIES:
                kind = _kind(info.st_mode)
                size = info.st_size if kind == "file" else 0
                entries.append(
                    FileInfo(safe_text(path), kind, size, _iso(info.st_mtime))
                )
        entries.sort(key=lambda e: e.path)
        return {
            "files": [e.to_data() for e in entries],
            "count": total,
            "truncated": total > len(entries),
            "used_bytes": used,
            "quota_bytes": self.quota_bytes,
            "max_entries": self.max_entries,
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

    async def write_bytes(self, path: str, data: bytes) -> dict[str, Any]:
        """Write a file. Fail with ``workspace_quota`` or ``workspace_entries``
        and write nothing if the write would pass a limit."""
        async with self._lock:
            result = await asyncio.to_thread(self._write_sync, path, data)
        self._changed()
        return result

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
        if size > max_bytes or len(data) > max_bytes:
            raise WorkspaceError(
                "too_large", f"{path!r} has {size} bytes; the limit is {max_bytes}"
            )
        return data

    async def copy(self, source: str, destination: str) -> dict[str, Any]:
        """Copy a file inside the workspace, in parts. The quota applies."""
        async with self._lock:
            result = await asyncio.to_thread(self._copy_sync, source, destination)
        self._changed()
        return result

    async def delete(self, path: str) -> dict[str, Any]:
        """Delete a file, a symlink or a folder with its content."""
        async with self._lock:
            kind = await asyncio.to_thread(self._delete_sync, path)
        self._changed()
        return {"deleted": path, "kind": kind}

    async def clear(self) -> int:
        """Delete every entry of the workspace. Return the count of top entries."""
        async with self._lock:
            count = await asyncio.to_thread(self._clear_sync)
        self._changed()
        return count

    async def listing(self) -> dict[str, Any]:
        """The entries, the used bytes, the quota and the entry limit."""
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
    """

    def __init__(
        self,
        base: Path,
        default_quota_mb: Callable[[], int],
        on_change: Callable[[str], None] | None = None,
        *,
        max_entries: Callable[[], int] | None = None,
    ) -> None:
        self.base = base
        self._default_quota_mb = default_quota_mb
        self._max_entries = max_entries
        self._on_change = on_change
        self._locks: dict[str, asyncio.Lock] = {}
        self._caches: dict[str, ListingCache] = {}
        self._removed: set[str] = set()

    def quota_mb(self, quota_mb: int | None) -> int:
        """The effective quota in MiB for a definition value."""
        return quota_mb if quota_mb is not None else self._default_quota_mb()

    def max_entries(self) -> int:
        """The effective entry limit."""
        return self._max_entries() if self._max_entries else DEFAULT_MAX_ENTRIES

    def get(self, agent_id: str, quota_mb: int | None = None) -> AgentWorkspace:
        """The workspace of one agent. ``quota_mb`` is the definition value."""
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
        )

    def for_agent(self, agent: Any) -> AgentWorkspace:
        """The workspace of an agent snapshot, with its definition quota."""
        return self.get(agent.id, agent.definition.workspace.quota_mb)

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
        if not _AGENT_ID.fullmatch(agent_id):
            return False
        lock = self._locks.setdefault(agent_id, asyncio.Lock())
        async with lock:
            self._removed.add(agent_id)
            removed = await asyncio.to_thread(self._remove_sync, agent_id)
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
        return removed

    async def sweep(self) -> int:
        """Remove the temporary files that killed writes left behind.

        The app runs it at start. An error in one workspace does not stop
        the others. Return the count removed.
        """
        count = 0
        for name in await self._names():
            try:
                count += await self.get(name).sweep()
            except OSError, WorkspaceError:
                _LOG.warning("cannot clean the workspace of agent %s", name)
        return count
