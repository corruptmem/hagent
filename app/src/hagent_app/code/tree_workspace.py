"""A read-only workspace on the working tree of a code agent.

The conversation of a code agent (``code/conversation.py``) gives each run
a Pydantic AI workspace. The harness capabilities ``RepoContext`` and
``Skills`` read ``AGENTS.md`` and the private skills through it.

The workspace shows the tree at the virtual root ``/repo``, the path of the
tree in the sandbox. The app reads the tree as root, so each read follows
the rules of design-code-first 5.4 (``repos/tree.py``):

- It follows no symlink. It opens each folder from the tree root with
  ``O_NOFOLLOW``.
- It accepts regular files with one link on the file system of the tree.
- It accepts at most ``MAX_READ_BYTES`` for each file.

An entry that the rules refuse is not in the workspace: ``stat`` and
``exists`` do not find it, and ``list_dir`` leaves it out. So a symlink
such as ``AGENTS.md -> /data/options.json`` never reaches the model, also
not in an error text.

Each write and each command fails with ``WorkspaceReadOnlyError``. The file
tools of TASK-66.8.3 use a sandbox backend instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import posixpath
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Never

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import WorkspaceRef
from pydantic_ai.workspaces import (
    FileEntry,
    ReadOnlyWorkspace,
    Workspace,
    WorkspaceBackend,
    WorkspaceReadOnlyError,
)

from hagent_app.repos.tree import Refusal, read_file

if TYPE_CHECKING:
    from pydantic_ai import RunContext

# The path of the working tree in the sandbox and in this workspace.
ROOT = "/repo"
# The provider name of the workspace reference.
PROVIDER = "hagent_tree"
# The most bytes of one read.
MAX_READ_BYTES = 1024 * 1024
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_ONLY = "the working tree is read-only in this workspace"


def tree_path(path: str) -> list[str] | None:
    """The parts of ``path`` below ``ROOT``: ``[]`` for the root itself, or
    ``None`` for a path outside the tree."""
    if not path.startswith("/"):
        path = posixpath.join(ROOT, path)
    normal = posixpath.normpath(path)
    if normal == ROOT:
        return []
    if not normal.startswith(ROOT + "/"):
        return None
    return normal[len(ROOT) + 1 :].split("/")


def _accepted(info: os.stat_result, root_dev: int, limit: int) -> bool:
    """True for an entry that the read rules accept: a folder, or a regular
    file with one link and at most ``limit`` bytes, on the file system of
    the tree."""
    if info.st_dev != root_dev:
        return False
    if stat.S_ISDIR(info.st_mode):
        return True
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit


class _Folder:
    """An open folder of the tree, reached without a symlink."""

    def __init__(self, tree: Path, parts: Sequence[str]) -> None:
        self.fds: list[int] = []
        try:
            self.fds.append(os.open(tree, _DIR_FLAGS))
            self.root_dev = os.fstat(self.fds[0]).st_dev
            for name in parts:
                self.fds.append(os.open(name, _DIR_FLAGS, dir_fd=self.fds[-1]))
        except OSError:
            self.close()
            raise

    @property
    def fd(self) -> int:
        return self.fds[-1]

    def close(self) -> None:
        for fd in reversed(self.fds):
            with contextlib.suppress(OSError):
                os.close(fd)
        self.fds = []


def _not_found(path: str) -> FileNotFoundError:
    return FileNotFoundError(f"no such file in the working tree: {path}")


def _entry(tree: Path, path: str, limit: int) -> tuple[str, bool, int | None]:
    """The absolute path, the folder flag and the size of an accepted entry.
    Raise ``FileNotFoundError`` for a missing or refused entry."""
    parts = tree_path(path)
    if parts is None:
        raise _not_found(path)
    if not parts:
        return ROOT, True, None
    try:
        folder = _Folder(tree, parts[:-1])
    except OSError as err:
        raise _not_found(path) from err
    try:
        info = os.stat(parts[-1], dir_fd=folder.fd, follow_symlinks=False)
    except OSError as err:
        raise _not_found(path) from err
    finally:
        folder.close()
    if not _accepted(info, folder.root_dev, limit):
        raise _not_found(path)
    full = posixpath.join(ROOT, *parts)
    if stat.S_ISDIR(info.st_mode):
        return full, True, None
    return full, False, info.st_size


def _list(tree: Path, path: str, limit: int) -> list[FileEntry]:
    parts = tree_path(path)
    if parts is None:
        raise _not_found(path)
    try:
        folder = _Folder(tree, parts)
    except NotADirectoryError as err:
        raise NotADirectoryError(f"not a folder: {path}") from err  # noqa: TRY003 - the builtin error
    except OSError as err:
        raise _not_found(path) from err
    base = posixpath.join(ROOT, *parts)
    found: list[FileEntry] = []
    try:
        with os.scandir(folder.fd) as entries:
            for item in entries:
                try:
                    info = item.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not _accepted(info, folder.root_dev, limit):
                    continue
                is_dir = stat.S_ISDIR(info.st_mode)
                found.append(
                    FileEntry(
                        name=item.name,
                        path=posixpath.join(base, item.name),
                        is_dir=is_dir,
                        size=None if is_dir else info.st_size,
                    )
                )
    finally:
        folder.close()
    return sorted(found, key=lambda e: e.name)


def _read(tree: Path, path: str, limit: int) -> bytes:
    parts = tree_path(path)
    if parts is None:
        raise _not_found(path)
    if not parts:
        raise IsADirectoryError(f"a folder: {path}")  # noqa: TRY003 - the builtin error
    if _entry(tree, path, limit)[1]:
        raise IsADirectoryError(f"a folder: {path}")  # noqa: TRY003 - the builtin error
    data = read_file(tree, "/".join(parts), limit, any_mode=True)
    if isinstance(data, Refusal):
        raise _not_found(path)
    return data


@dataclass(frozen=True, slots=True)
class FileCheck:
    """The result of ``check_file``: the size in bytes of the entry (also of
    a refused one), and the reason why the read rules refuse it, or
    ``None`` for an accepted file."""

    size: int | None
    reason: str | None


def _refusal(info: os.stat_result, root_dev: int, limit: int) -> str | None:
    mode = info.st_mode
    rules = (
        (stat.S_ISLNK(mode), "it is a symlink"),
        (stat.S_ISDIR(mode), "it is a folder"),
        (not stat.S_ISREG(mode), "it is not a regular file"),
        (info.st_dev != root_dev, "it is on another file system"),
        (info.st_nlink != 1, "it has more than one hard link"),
        (info.st_size > limit, f"it has more than {limit} bytes"),
    )
    return next((reason for refused, reason in rules if refused), None)


def check_file(tree: Path, path: str, limit: int = MAX_READ_BYTES) -> FileCheck:
    """Tell why the workspace does not show the file ``path``, with the same
    rules as the reads. The reason is ``it does not exist`` for a missing
    file or folder on the way."""
    parts = tree_path(path)
    if not parts:
        return FileCheck(None, "it is not a file of the tree")
    try:
        folder = _Folder(tree, parts[:-1])
    except FileNotFoundError:
        return FileCheck(None, "it does not exist")
    except OSError:
        return FileCheck(None, "a folder on its path is not a plain folder")
    try:
        info = os.stat(parts[-1], dir_fd=folder.fd, follow_symlinks=False)
    except FileNotFoundError:
        return FileCheck(None, "it does not exist")
    except OSError as err:
        return FileCheck(None, f"the app cannot read it ({err.strerror})")
    finally:
        folder.close()
    size = info.st_size if stat.S_ISREG(info.st_mode) else None
    return FileCheck(size, _refusal(info, folder.root_dev, limit))


class TreeBackend:
    """The workspace backend of one working tree (read-only, no commands).

    It implements ``WorkspaceBackend``, ``SupportsFilesystem`` and
    ``SupportsRealpath`` of Pydantic AI. The tree holds no symlink that the
    workspace shows, so ``realpath`` only normalises the path.
    """

    def __init__(self, tree: Path, agent_id: str, *, limit: int = MAX_READ_BYTES):
        self._tree = tree
        self._limit = limit
        self._ref = WorkspaceRef(provider=PROVIDER, id=agent_id)

    @property
    def ref(self) -> WorkspaceRef:
        return self._ref

    async def working_dir(self) -> str:
        return ROOT

    async def read_bytes(self, path: str) -> bytes:
        return await asyncio.to_thread(_read, self._tree, path, self._limit)

    async def check(self, path: str) -> FileCheck:
        """Tell why the read rules refuse the file ``path`` (``check_file``)."""
        return await asyncio.to_thread(check_file, self._tree, path, self._limit)

    async def write_bytes(self, path: str, data: bytes) -> Never:
        raise WorkspaceReadOnlyError(_READ_ONLY)

    async def stat(self, path: str) -> FileEntry:
        full, is_dir, size = await asyncio.to_thread(
            _entry, self._tree, path, self._limit
        )
        name = posixpath.basename(full) or "/"
        return FileEntry(name=name, path=full, is_dir=is_dir, size=size)

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        return await asyncio.to_thread(_list, self._tree, path, self._limit)

    async def make_dir(self, path: str) -> Never:
        raise WorkspaceReadOnlyError(_READ_ONLY)

    async def remove(self, path: str) -> Never:
        raise WorkspaceReadOnlyError(_READ_ONLY)

    async def exists(self, path: str) -> bool:
        try:
            await asyncio.to_thread(_entry, self._tree, path, self._limit)
        except FileNotFoundError:
            return False
        return True

    async def realpath(self, path: str) -> str:
        if not path.startswith("/"):
            path = posixpath.join(ROOT, path)
        return posixpath.normpath(path)


@dataclass(kw_only=True)
class TreeWorkspace(AbstractCapability[None]):
    """Gives a run the read-only workspace of one working tree.

    A reference from the message history that names another workspace gets
    ``None``: history never redirects the reads to another tree.
    """

    tree: Path
    agent_id: str
    id: str | None = "hagent_tree_workspace"

    def get_workspace(
        self, ctx: RunContext[None], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        backend = TreeBackend(self.tree, self.agent_id)
        if ref is not None and ref != backend.ref:
            return None
        return ReadOnlyWorkspace(Workspace(backend))
