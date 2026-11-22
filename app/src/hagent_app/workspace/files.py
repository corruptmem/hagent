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
   not a regular file.
4. A write goes to a new temporary file in the target folder, then
   ``os.replace`` moves it into place. The replace never follows a symlink.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai.workspaces import LocalWorkspaceBackend, Workspace

from hagent_app.tools.stores import StoreError

WORKSPACES_DIR = "workspaces"
MAX_PATH_CHARS = 255
MAX_DEPTH = 8
MAX_READ_BYTES = 100_000
DEFAULT_READ_BYTES = 20_000
MAX_LIST_ENTRIES = 5000
MIB = 1024 * 1024
_AGENT_ID = re.compile(r"[a-f0-9]{32}")
_PATH_CHARS = re.compile(r"[A-Za-z0-9_\-./ ]{1,255}")
_TEMP_PREFIX = ".hagent-tmp-"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class WorkspaceError(StoreError):
    """A workspace call failed. The executor returns the code to the model.

    Codes: ``workspace_path`` (the path is not permitted or leaves the
    workspace), ``workspace_quota`` (the write would pass the quota),
    ``not_found``, ``not_a_file`` and ``exists``.
    """


def check_path(value: str) -> str:
    """Check a workspace path as text. Return it, or raise ``ValueError``.

    The check refuses an absolute path, ``.`` and ``..`` parts, empty
    parts, more than ``MAX_DEPTH`` parts and other characters than letters,
    digits, ``_``, ``-``, ``.``, space and ``/``.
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
    if parts[-1].startswith(_TEMP_PREFIX):
        msg = "the name is reserved for temporary files"
        raise ValueError(msg)
    return value


def _parts(path: str) -> list[str]:
    try:
        return check_path(path).split("/")
    except ValueError as err:
        raise WorkspaceError("workspace_path", str(err)) from err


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


class AgentWorkspace:
    """The workspace of one agent: safe file operations with a quota.

    ``workspace`` gives the same folder as a ``pydantic_ai`` ``Workspace``
    for the sandbox (task-36) and for spilled tool results (task-37). That
    object does not confine paths. Model tools must use the methods of
    this class, through the tool executor.
    """

    def __init__(
        self,
        agent_id: str,
        root: Path,
        quota_bytes: int,
        lock: asyncio.Lock,
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        if not _AGENT_ID.fullmatch(agent_id):
            msg = f"not an agent ID: {agent_id!r}"
            raise ValueError(msg)
        self.agent_id = agent_id
        self.root = root
        self.quota_bytes = quota_bytes
        self._lock = lock
        self._on_change = on_change

    # ------------------------------------------------------------ helpers

    def _ensure_root(self) -> None:
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            self.root.mkdir(mode=0o700)
        info = os.lstat(self.root)
        if not stat.S_ISDIR(info.st_mode):
            raise WorkspaceError(
                "workspace_path", "the workspace folder is not a folder"
            )

    def _open_root(self) -> int:
        self._ensure_root()
        return os.open(self.root, _DIR_FLAGS)

    def _open_parent(self, path: str, *, create: bool) -> tuple[int, str]:
        """Open the folder that holds ``path``. Return its descriptor and the name.

        Each folder opens with ``O_NOFOLLOW``, so a symlink fails the call.
        """
        *folders, name = _parts(path)
        fd = self._open_root()
        try:
            for folder in folders:
                try:
                    next_fd = os.open(folder, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(folder, 0o700, dir_fd=fd)
                    next_fd = os.open(folder, _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = next_fd
        except OSError as err:
            os.close(fd)
            raise _path_error(path, err) from err
        return fd, name

    def _check_sync(self, path: str, *, must_exist: bool) -> None:
        """Check each existing part of ``path``. Create and change nothing."""
        parts = _parts(path)
        try:
            info = os.lstat(self.root)
        except FileNotFoundError:
            if must_exist:
                raise WorkspaceError(
                    "not_found", f"{path!r} does not exist in the workspace"
                ) from None
            return
        if not stat.S_ISDIR(info.st_mode):
            raise WorkspaceError(
                "workspace_path", "the workspace folder is not a folder"
            )
        fd = os.open(self.root, _DIR_FLAGS)
        try:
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

    def _walk(self) -> Iterator[tuple[str, os.stat_result]]:
        """Each entry below the root with its ``lstat`` data. It follows no symlink."""
        root_fd = self._open_root()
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
                    yield prefix + name, info
        finally:
            os.close(root_fd)

    def _usage(self) -> int:
        return sum(
            info.st_size for _, info in self._walk() if stat.S_ISREG(info.st_mode)
        )

    def _existing_size(self, dir_fd: int, name: str) -> int:
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return 0
        if stat.S_ISDIR(info.st_mode):
            raise WorkspaceError("not_a_file", f"{name!r} is a folder")
        return info.st_size if stat.S_ISREG(info.st_mode) else 0

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change(self.agent_id)

    # ---------------------------------------------------------- sync core

    def _write_sync(self, path: str, data: bytes) -> dict[str, Any]:
        dir_fd, name = self._open_parent(path, create=True)
        try:
            old = self._existing_size(dir_fd, name)
            used = self._usage()
            after = used - old + len(data)
            if after > self.quota_bytes:
                raise WorkspaceError(
                    "workspace_quota",
                    f"the write needs {len(data)} bytes; the workspace uses "
                    f"{used} of {self.quota_bytes} bytes. Delete files with "
                    "workspace.delete, or ask a person to raise the quota. "
                    "Nothing was written.",
                )
            temp = _TEMP_PREFIX + secrets.token_hex(8)
            fd = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            try:
                with os.fdopen(fd, "wb", closefd=True) as handle:
                    handle.write(data)
                os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temp, dir_fd=dir_fd)
                raise
        finally:
            os.close(dir_fd)
        return {"path": path, "bytes": len(data), "used_bytes": after}

    def _read_sync(self, path: str, offset: int, limit: int) -> tuple[bytes, int]:
        dir_fd, name = self._open_parent(path, create=False)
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
            if not stat.S_ISREG(info.st_mode):
                raise WorkspaceError("not_a_file", f"{path!r} is not a regular file")
            return os.pread(fd, limit, offset), info.st_size
        finally:
            os.close(fd)

    def _delete_sync(self, path: str) -> str:
        dir_fd, name = self._open_parent(path, create=False)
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
        root_fd = self._open_root()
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
        used = 0
        total = 0
        for path, info in self._walk():
            if stat.S_ISREG(info.st_mode):
                used += info.st_size
            if path.rsplit("/", 1)[-1].startswith(_TEMP_PREFIX):
                continue
            total += 1
            if len(entries) < MAX_LIST_ENTRIES:
                kind = _kind(info.st_mode)
                size = info.st_size if kind == "file" else 0
                entries.append(FileInfo(path, kind, size, _iso(info.st_mtime)))
        entries.sort(key=lambda e: e.path)
        return {
            "files": [e.to_data() for e in entries],
            "count": total,
            "truncated": total > len(entries),
            "used_bytes": used,
            "quota_bytes": self.quota_bytes,
        }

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

    async def check(self, path: str, *, must_exist: bool = False) -> None:
        """Check a path before a call: no symlink and no file on the way.

        The tools run it in ``authorize``. It changes nothing. Each file
        operation checks the path again, because the folder can change.
        """
        await asyncio.to_thread(self._check_sync, path, must_exist=must_exist)

    async def write_bytes(self, path: str, data: bytes) -> dict[str, Any]:
        """Write a file. Fail with ``workspace_quota`` and write nothing if
        the total size would pass the quota."""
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
        if size > max_bytes:
            raise WorkspaceError(
                "too_large", f"{path!r} has {size} bytes; the limit is {max_bytes}"
            )
        return data

    async def copy(self, source: str, destination: str) -> dict[str, Any]:
        """Copy a file inside the workspace. The quota applies."""
        async with self._lock:
            data, _ = await asyncio.to_thread(
                self._read_sync, source, 0, self.quota_bytes + 1
            )
            result = await asyncio.to_thread(self._write_sync, destination, data)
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
        """The entries, the used bytes and the quota."""
        return await asyncio.to_thread(self._list_sync)

    async def usage(self) -> int:
        """The total size of the regular files in bytes."""
        return await asyncio.to_thread(self._usage)


class Workspaces:
    """The workspaces of every agent, under ``<data folder>/workspaces``.

    ``default_quota_mb`` gives the quota of an agent whose definition sets
    none (the ``workspace_quota_mb`` setting). ``on_change`` receives the
    agent ID after each change of a workspace.
    """

    def __init__(
        self,
        base: Path,
        default_quota_mb: Callable[[], int],
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        self.base = base
        self._default_quota_mb = default_quota_mb
        self._on_change = on_change
        self._locks: dict[str, asyncio.Lock] = {}

    def quota_mb(self, quota_mb: int | None) -> int:
        """The effective quota in MiB for a definition value."""
        return quota_mb if quota_mb is not None else self._default_quota_mb()

    def get(self, agent_id: str, quota_mb: int | None = None) -> AgentWorkspace:
        """The workspace of one agent. ``quota_mb`` is the definition value."""
        if not _AGENT_ID.fullmatch(agent_id):
            msg = f"not an agent ID: {agent_id!r}"
            raise ValueError(msg)
        lock = self._locks.setdefault(agent_id, asyncio.Lock())
        return AgentWorkspace(
            agent_id,
            self.base / agent_id,
            self.quota_mb(quota_mb) * MIB,
            lock,
            self._on_change,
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
        """Remove the folder of a deleted agent. Return True if it existed."""
        if not _AGENT_ID.fullmatch(agent_id):
            return False
        lock = self._locks.setdefault(agent_id, asyncio.Lock())
        async with lock:
            removed = await asyncio.to_thread(self._remove_sync, agent_id)
        self._locks.pop(agent_id, None)
        if removed and self._on_change is not None:
            self._on_change(agent_id)
        return removed

    async def remove_orphans(self, live_ids: set[str]) -> list[str]:
        """Remove the folders of agents that no longer exist."""

        def names() -> list[str]:
            try:
                return sorted(p.name for p in self.base.iterdir())
            except FileNotFoundError:
                return []

        removed = []
        for name in await asyncio.to_thread(names):
            if _AGENT_ID.fullmatch(name) and name not in live_ids:
                await self.remove(name)
                removed.append(name)
        return removed
