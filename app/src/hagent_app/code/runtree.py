"""The run tree of a code agent (design-code-first 9.3 and 5.4).

Terms:

- **Run tree**: a read-only copy of the code of the working tree. The
  worker imports the entry function from it, never from the working tree,
  because an edit can be half done. Each reload makes a new run tree.
- **Run folder**: ``<repository base>/run/<name>/``. It holds the run tree
  in ``code/`` and the approved protected files in ``protected/``.

A reload copies the tracked and the untracked, not ignored, files of
``src/`` and ``agent.toml``. The hardened git runner lists them
(``ls-files``). The copy reads each file with the rules of
design-code-first 5.4 (``tree.read_file``): it follows no symlink, it
accepts regular files only, it refuses a file with more than one link or
on another file system, and it reads at most ``MAX_FILE_BYTES``. The code
of the agent sets the modes of its files, so the mode rule does not apply
here. A refused file never enters the run tree. The record names it with
the reason only, never with its content.

The sandbox binds the protected files read-only over ``/repo``: a file
bind for each file at the top (``core.toml``, ``OPERATOR.md``) and a folder
bind for ``env/``. A file bind in a folder does not protect the folder: the
worker could rename it. The bind source is the app copy in ``protected/``,
never the file in the tree: bwrap follows a symlink in a bind source.

The run folder belongs to the app. As root, its group is the group of the
outer UID of the agent, and the modes are 0750 and 0640. So the worker can
read it, and no other sandbox user can.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from hagent_app.repos.accepted import AcceptedView, read_accepted
from hagent_app.repos.tree import Refusal

RUN_DIR = "run"
CODE_DIR = "code"
PROTECTED_DIR = "protected"
COPY_PATHS = ("src", "agent.toml")
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_FILES = 10_000
MAX_TOTAL_BYTES = 64 * 1024 * 1024
_DIR_MODE = 0o750
_FILE_MODE = 0o640
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@dataclass(frozen=True, slots=True)
class RunTree:
    """One run folder.

    ``commit`` is the commit SHA of ``main`` at the copy, or ``None``.
    ``dirty`` is True when the working tree held changes that no commit
    holds. ``refused`` lists each file that the copy refused, with the
    reason.
    """

    name: str
    folder: Path
    commit: str | None
    dirty: bool
    files: int
    refused: tuple[tuple[str, str], ...]

    @property
    def code(self) -> Path:
        """The run tree: the worker sees it at ``/code``."""
        return self.folder / CODE_DIR

    @property
    def protected(self) -> Path:
        """The app copies of the approved protected files."""
        return self.folder / PROTECTED_DIR


def run_root(base: Path) -> Path:
    """The parent of the run folders of one repository."""
    return base / RUN_DIR


def _mkdir(path: Path, group: int | None) -> None:
    path.mkdir(mode=_DIR_MODE, exist_ok=True)
    if group is not None:
        os.chown(path, 0, group)
    path.chmod(_DIR_MODE)


def _write(root: Path, path: str, data: bytes, group: int | None) -> None:
    """Write ``data`` at ``path`` below ``root``. The run folder is new and
    belongs to the app, so plain paths are safe here."""
    target = root
    for part in path.split("/")[:-1]:
        target = target / part
        if not target.is_dir():
            _mkdir(target, group)
    target = target / path.rsplit("/", 1)[-1]
    fd = os.open(
        target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _FILE_MODE
    )
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    if group is not None:
        os.chown(target, 0, group)
    target.chmod(_FILE_MODE)


def _safe_path(raw: bytes) -> str | None:
    """A tree path from ``ls-files``, or ``None`` when the copy skips it."""
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    parts = path.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        return None
    if path != "agent.toml" and parts[0] != "src":
        return None
    return path


def copy_tree(  # noqa: PLR0913 - one argument for each part of the copy
    tree: Path,
    names: list[bytes],
    protected: dict[str, bytes],
    folder: Path,
    *,
    group: int | None,
    commit: str | None,
    dirty: bool,
    accepted: AcceptedView | None = None,
) -> RunTree:
    """Make the run folder ``folder`` from the files ``names`` of ``tree``.

    It runs in a worker thread. The caller holds the repository lock. A
    guarded path gets its accepted bytes (``accepted``, TASK-109), never
    the bytes of the tree.
    """
    _mkdir(folder, group)
    code = folder / CODE_DIR
    _mkdir(code, group)
    refused: list[tuple[str, str]] = []
    total = 0
    count = 0
    for raw in sorted(set(names)):
        path = _safe_path(raw)
        if path is None:
            refused.append((raw.decode("utf-8", "replace")[:200], "path"))
            continue
        if count >= MAX_FILES:
            refused.append((path, "too_many_files"))
            continue
        data = read_accepted(tree, path, MAX_FILE_BYTES, accepted)
        if isinstance(data, Refusal):
            # A tracked file that the tree no longer has is a deletion.
            if data.reason != "missing":
                refused.append((path, data.reason))
            continue
        if total + len(data) > MAX_TOTAL_BYTES:
            refused.append((path, "total_size"))
            continue
        _write(code, path, data, group)
        total += len(data)
        count += 1
    shelf = folder / PROTECTED_DIR
    _mkdir(shelf, group)
    for path, data in protected.items():
        _write(shelf, path, data, group)
    return RunTree(folder.name, folder, commit, dirty, count, tuple(refused))


def new_folder(base: Path) -> Path:
    """A new run folder path below ``base`` (not made yet)."""
    return run_root(base) / f"r-{secrets.token_hex(8)}"


def ensure_run_root(base: Path, group: int | None) -> None:
    """Make the parent of the run folders, mode 0750."""
    root = run_root(base)
    root.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    if group is not None:
        os.chown(root, 0, group)
    root.chmod(_DIR_MODE)


def remove(folder: Path) -> None:
    """Remove a run folder. The app made each entry, so no entry is a link
    of the agent. A missing folder is not an error."""
    with contextlib.suppress(FileNotFoundError):
        if stat.S_ISDIR(os.lstat(folder).st_mode):
            shutil.rmtree(folder)


def remove_others(base: Path, keep: set[str]) -> int:
    """Remove each run folder of ``base`` that ``keep`` does not name."""
    root = run_root(base)
    try:
        names = os.listdir(root)  # noqa: PTH208 - names only
    except FileNotFoundError:
        return 0
    count = 0
    for name in names:
        if name not in keep:
            remove(root / name)
            count += 1
    return count


def allow_group_search(path: Path, group: int) -> None:
    """Let the group ``group`` pass through the app folder ``path``.

    The repository base and the repository root are app folders with mode
    0700. bwrap runs as the outer UID of the agent, so it needs search
    access to reach ``tree/`` and ``run/``. The git directory keeps mode
    0700, so the agent never reads it.
    """
    fd = os.open(path, _DIR_FLAGS)
    try:
        info = os.fstat(fd)
        if info.st_uid != 0:
            return
        os.fchown(fd, 0, group)
        os.fchmod(fd, 0o710)
    finally:
        os.close(fd)


def allow_search(path: Path) -> None:
    """Let each user pass through the shared app folder ``path`` (mode 0711).

    The repository root holds the folders of all agents. Each base folder
    below it allows only the group of its agent (``allow_group_search``).
    """
    fd = os.open(path, _DIR_FLAGS)
    try:
        if os.fstat(fd).st_uid == 0:
            os.fchmod(fd, 0o711)
    finally:
        os.close(fd)
