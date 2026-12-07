"""The read-write workspace of a turn on the working tree (design-code-first
7.2 point 2, 9.5, 9.6 and 11.4).

The conversation of a code agent edits its working tree with the harness
``FileSystem`` tools and runs commands with the harness ``Shell`` tool. Both
work on the workspace of the run. This module gives that workspace. It
shows the tree at ``/repo``, the path of the tree in the sandbox, with the
same workspace reference as the read-only ``TreeWorkspace``, so the message
history of earlier turns still names this workspace.

Terms:

- **Protected part**: the first part of a tree path that names a protected
  file or folder: ``core.toml``, ``OPERATOR.md`` or ``env``
  (``PROTECTED_TOPS``). The operator owns these (design-code-first 7.1).
- **Brain part**: the first part ``.hagent`` of a brain path
  (``repos/brain.py``). Only the app writes it (TASK-66.18). The backend
  refuses it as it refuses a protected part, with its own message.

Reads follow the rules of design-code-first 5.4 in any file mode
(``TreeBackend``): the code of the agent sets the modes of its own files, so
the 0600 rule of the protected-file sync does not apply (TASK-66.8 note N3).

Writes go through ``repos/tree.py``: atomic, with no symlink followed, and
as the outer UID of the agent (design-code-first 9.4 "Ownership"). The
backend refuses a write, a new folder and a removal of each path with a
protected part. This is the last of the three layers of the file tools:
``FileSystem`` marks the protected paths read-only, the tool executor
refuses them in ``authorize`` (``tools/tree_tools.py``), and this backend
refuses them again. A check of the last part only is not enough:
``write_file`` replaces each entry that is in the way, so a write of
``env/x/y`` or ``core.toml/x`` would remove a protected file.

Two backends:

- ``RepoFiles``: files only. It has no ``run`` method. The harness then
  walks the tree for ``search_files``, ``find_files`` and ``file_info``,
  so a file tool never starts a sandbox process.
- ``RepoCommands``: files and commands. ``run`` gives each command to the
  test runner (``code/test_runs.py``): a new sandbox process in place on
  the tree (TASK-87). ``Shell`` uses it.

The workspace of the run gives the raw output of a command: a harness tool
such as ``smart_search`` reads it (``rg`` and its exit status line on the
stderr). ``Shell`` gets its own workspace on the same tree
(``commands_workspace``). Its runner puts the output in ``hagent_data``
frames and adds the notes of the app (TASK-206).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.workspaces import (
    CommandResult,
    Workspace,
    WorkspaceBackend,
    WorkspaceReadOnlyError,
)

from hagent_app.code.tree_workspace import MAX_READ_BYTES, ROOT, TreeBackend, tree_path
from hagent_app.repos import tree as tree_files
from hagent_app.repos.brain import BRAIN_DIR, BRAIN_TOPS, refuses_agent_write_parts
from hagent_app.repos.render import PROTECTED_PATHS
from hagent_app.sandbox.service import usage

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.messages import WorkspaceRef

# The first parts of the protected paths: the top-level files and the
# ``env`` folder (design-code-first 7.2 point 1 binds the whole folder).
PROTECTED_TOPS: frozenset[str] = frozenset(p.split("/", 1)[0] for p in PROTECTED_PATHS)
# The same parts in lower case. The compare ignores case, as the read-only
# patterns of the harness do (review 66.8.3 N6).
_PROTECTED_LOWER: frozenset[str] = frozenset(top.lower() for top in PROTECTED_TOPS)
# The most parts of a tree path. A deeper path is refused: each part of a
# new path is a new folder (review 66.8.3 S2).
MAX_PATH_PARTS = 64
# The quota size of one new folder, for the room check.
FOLDER_BYTES = 4096
# The most bytes of one write. The reads of the workspace stop at the same
# size, so the agent can read back each file that it writes.
MAX_WRITE_BYTES = MAX_READ_BYTES

# The outer UID of the agent for new files, or ``None`` (no root).
type OwnerSource = Callable[[], Awaitable[int | None]]
# Runs one command (a bash script) in a new sandbox process.
type CommandRunner = Callable[
    [str, float | None, Mapping[str, str] | None], Awaitable[CommandResult]
]


# The first parts that no tool of the agent writes: the protected parts and
# the brain part.
READ_ONLY_TOPS: frozenset[str] = PROTECTED_TOPS | BRAIN_TOPS
# The message of a refused write of a brain path.
BRAIN_REFUSAL = (
    "{path} is a file of the conversation history, and only the app writes "
    "it. Read and search it; keep your own notes in knowledge/."
)


def protected_part(parts: Sequence[str]) -> bool:
    """True if the tree path ``parts`` starts with a protected part."""
    return bool(parts) and parts[0].lower() in _PROTECTED_LOWER


def new_entries(tree: Path, parts: Sequence[str]) -> int:
    """The count of entries that a write or a new folder at ``parts`` adds
    to ``tree``. A part that is missing or is not a folder counts as new,
    and so does each part after it. The count follows no symlink."""
    path = tree
    for index, name in enumerate(parts):
        path /= name
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return len(parts) - index
        is_last = index == len(parts) - 1
        if not is_last and not stat.S_ISDIR(info.st_mode):
            return len(parts) - index
    return 0


def tree_usage(tree: Path, limit: int) -> tuple[int, int]:
    """The quota size and the count of entries of the files of the agent in
    ``tree``: ``usage`` without the brain folder (TASK-66.18). Only the app
    writes the brain folder, and ``brain.prune_plan`` bounds it, so it
    does not use up the quota of the agent. It runs in a thread."""
    return usage(tree, limit, skip=(BRAIN_DIR,))


def room_error(
    tree: Path,
    parts: Sequence[str],
    data_bytes: int,
    quota: tuple[int, int],
) -> tuple[str, str] | None:
    """Check that a change fits in the tree quota (design-code-first 23).

    ``quota`` holds the quota in bytes and the most entries of the tree:
    the limits that the start of the worker applies. The change adds
    ``data_bytes`` bytes and the new entries of ``parts``. Return the code
    and the text of the limit that the change passes, or ``None``. It runs
    in a thread: the walk reads the whole tree.
    """
    quota_bytes, max_entries = quota
    used, count = tree_usage(tree, max_entries)
    added = new_entries(tree, parts)
    if count + added > max_entries:
        return (
            "workspace_entries",
            f"the working tree holds {count} files and folders, and the "
            f"change adds {added}; the most is {max_entries}. Remove files "
            "with remove_path first.",
        )
    if used + data_bytes + added * FOLDER_BYTES > quota_bytes:
        return (
            "workspace_quota",
            f"the working tree uses {used} of {quota_bytes} bytes, and the "
            f"change adds {data_bytes}. Remove files with remove_path first.",
        )
    return None


def writable_parts(path: str) -> list[str]:
    """The tree parts of ``path`` for a change. Raise ``PermissionError``
    for a path outside the tree, for the tree root, and for a path with a
    protected part."""
    parts = tree_path(path)
    if parts is None:
        msg = f"the path is outside the working tree: {path}"
        raise PermissionError(msg)
    if not parts:
        msg = "the root of the working tree cannot change"
        raise PermissionError(msg)
    if len(parts) > MAX_PATH_PARTS:
        msg = f"the path has {len(parts)} parts; the most is {MAX_PATH_PARTS}"
        raise PermissionError(msg)
    if refuses_agent_write_parts(parts):
        raise WorkspaceReadOnlyError(BRAIN_REFUSAL.format(path=path))
    if protected_part(parts):
        msg = (
            f"{path} is a protected file of the operator. Write a change "
            "request in requests/ to ask for a change."
        )
        raise WorkspaceReadOnlyError(msg)
    return parts


class RepoFiles(TreeBackend):
    """The working tree as a read-write file backend (no commands).

    ``owner`` gives the outer UID of the agent for new files and folders.
    ``lock`` is the repository lock: each change holds it, so a change never
    overlaps a git command or the copy of a reload. ``quota`` holds the
    quota in bytes and the most entries of the tree, or ``None``. With it,
    each write and new folder checks the room again under the lock: the
    check of the executor runs before the lock, so parallel calls of one
    model response can each pass it.
    """

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        tree: Path,
        agent_id: str,
        *,
        owner: OwnerSource | None = None,
        lock: asyncio.Lock | None = None,
        limit: int = MAX_READ_BYTES,
        quota: tuple[int, int] | None = None,
    ) -> None:
        super().__init__(tree, agent_id, limit=limit)
        self._owner = owner
        self._lock = lock
        self._quota = quota

    async def _check_room(self, parts: Sequence[str], data_bytes: int) -> None:
        if self._quota is None:
            return
        error = await asyncio.to_thread(
            room_error, self._tree, parts, data_bytes, self._quota
        )
        if error is not None:
            code, text = error
            msg = f"{code}: {text}"
            raise PermissionError(msg)

    @contextlib.asynccontextmanager
    async def _changing(self) -> AsyncIterator[int | None]:
        owner = await self._owner() if self._owner is not None else None
        if self._lock is None:
            yield owner
            return
        async with self._lock:
            yield owner

    async def write_bytes(self, path: str, data: bytes) -> None:  # type: ignore[override]
        parts = writable_parts(path)
        if len(data) > MAX_WRITE_BYTES:
            msg = f"the file has {len(data)} bytes; the most is {MAX_WRITE_BYTES}"
            raise ValueError(msg)
        name = "/".join(parts)
        async with self._changing() as owner:
            await self._check_room(parts, len(data))
            try:
                await asyncio.to_thread(
                    tree_files.write_file, self._tree, name, data, owner
                )
            except tree_files.TreeError as err:
                raise PermissionError(str(err)) from err

    async def make_dir(self, path: str) -> None:  # type: ignore[override]
        parts = writable_parts(path)
        name = "/".join(parts)
        async with self._changing() as owner:
            await self._check_room(parts, 0)
            try:
                await asyncio.to_thread(tree_files.make_folder, self._tree, name, owner)
            except OSError as err:
                msg = f"cannot make the folder {path}: {err.strerror}"
                raise PermissionError(msg) from err

    async def remove(self, path: str) -> None:  # type: ignore[override]
        parts = writable_parts(path)
        name = "/".join(parts)
        async with self._changing():
            try:
                found = await asyncio.to_thread(
                    tree_files.remove_path, self._tree, name
                )
            except tree_files.TreeError as err:
                raise PermissionError(str(err)) from err
        if not found:
            msg = f"no such file in the working tree: {path}"
            raise FileNotFoundError(msg)


class RepoCommands(RepoFiles):
    """The working tree with commands. Each command runs in a new sandbox
    process in place on the tree (``code/test_runs.py``)."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        tree: Path,
        agent_id: str,
        *,
        commands: CommandRunner,
        owner: OwnerSource | None = None,
        lock: asyncio.Lock | None = None,
        limit: int = MAX_READ_BYTES,
        quota: tuple[int, int] | None = None,
    ) -> None:
        super().__init__(
            tree, agent_id, owner=owner, lock=lock, limit=limit, quota=quota
        )
        self._commands = commands

    async def run(
        self,
        command: str | Sequence[str],
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - the workspace protocol
    ) -> CommandResult:
        """Run ``command`` in a new sandbox process, from ``/repo``."""
        if shell:
            if not isinstance(command, str):
                msg = "a shell command must be a string"
                raise TypeError(msg)
            script = command
        else:
            if isinstance(command, str):
                msg = "an argv command must be a sequence"
                raise TypeError(msg)
            import shlex  # noqa: PLC0415 - only for argv commands

            script = shlex.join(command)
        return await self._commands(script, timeout, env)


@dataclass(kw_only=True)
class RepoWorkspace(AbstractCapability[None]):
    """Gives a run the read-write workspace of one working tree.

    With ``commands``, the workspace of the run can run commands (``Shell``).
    ``files_workspace`` gives the same tree without commands, for the file
    tools. A reference from the message history that names another
    workspace gets ``None``: history never redirects a change to another
    tree.
    """

    tree: Path
    agent_id: str
    owner: OwnerSource | None = None
    lock: asyncio.Lock | None = None
    commands: CommandRunner | None = None
    quota: tuple[int, int] | None = None
    id: str | None = "hagent_repo_workspace"

    def files_backend(self) -> RepoFiles:
        """The file backend of the tree, with no ``run`` method."""
        return RepoFiles(
            self.tree,
            self.agent_id,
            owner=self.owner,
            lock=self.lock,
            quota=self.quota,
        )

    def files_workspace(self) -> Workspace:
        """The tree as a workspace without commands, for the file tools."""
        return Workspace(self.files_backend())

    def commands_workspace(self, commands: CommandRunner) -> Workspace:
        """The tree as a workspace whose commands go to ``commands``. The
        ``Shell`` tool gets it with a runner that frames the output for the
        model. The workspace of the run keeps the raw runner (TASK-206)."""
        return Workspace(
            RepoCommands(
                self.tree,
                self.agent_id,
                commands=commands,
                owner=self.owner,
                lock=self.lock,
                quota=self.quota,
            )
        )

    def get_workspace(
        self, ctx: RunContext[None], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        backend: RepoFiles
        if self.commands is not None:
            backend = RepoCommands(
                self.tree,
                self.agent_id,
                commands=self.commands,
                owner=self.owner,
                lock=self.lock,
                quota=self.quota,
            )
        else:
            backend = self.files_backend()
        if ref is not None and ref != backend.ref:
            return None
        return Workspace(backend)


__all__ = [
    "BRAIN_REFUSAL",
    "MAX_PATH_PARTS",
    "MAX_WRITE_BYTES",
    "PROTECTED_TOPS",
    "READ_ONLY_TOPS",
    "ROOT",
    "RepoCommands",
    "RepoFiles",
    "RepoWorkspace",
    "new_entries",
    "protected_part",
    "room_error",
    "tree_usage",
    "writable_parts",
]
