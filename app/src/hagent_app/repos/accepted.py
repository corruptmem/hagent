"""The accepted snapshot of the guarded paths of a code agent (TASK-109).

The **accepted snapshot** holds the bytes of each guarded file that the
app accepted last. The record ``ACCEPTED_FILE`` in the git
directory maps each path to the object ID of a blob in the git directory.
The git directory belongs to the app, so the code of the agent cannot
change the snapshot. The repack keeps each object (``--keep-unreachable``)
and ``gc.auto`` is off, so no blob of the snapshot goes away.

The first read of a repository with no record takes the guarded files of
the last commit of ``main``: the files that the old protection or the
agent commit held.

The **scan** lists the guarded files of the working tree. It reads each
file with the rules of design-code-first 5.4 (``tree.read_file``): no
symlink, regular files only, one link, at most ``MAX_FILE_BYTES``. A file
that the rules refuse is a refused change: the app writes the accepted
bytes back.

The record file is small, but a disk under load can make each read or
write slow. So the async consumers read and write it in a worker thread
(``load_record``, ``save_record``), never on the event loop (TASK-220).
Each write takes the lock of its record file: two writes in two threads
then never share the temporary file.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from hagent_app.common.threads import run_to_end
from hagent_app.repos.git import BRANCH_REF, Git
from hagent_app.repos.tree import Refusal, read_file

ACCEPTED_FILE = "hagent-accepted.json"
MAX_FILE_BYTES = 4 * 1024 * 1024
# The most guarded files of one scan. Past it, the scan stops.
MAX_FILES = 2000
_GLOB = frozenset("*?[")
# The count of record file locks. A record file maps to one lock by its
# path, so the locks take a fixed amount of memory. Two repositories on the
# same lock only wait for each other.
RECORD_LOCKS = 64
_RECORD_LOCKS = tuple(threading.Lock() for _ in range(RECORD_LOCKS))


def _record_lock(git_dir: Path) -> threading.Lock:
    """The lock of the record file of ``git_dir``."""
    return _RECORD_LOCKS[hash(git_dir.absolute()) % RECORD_LOCKS]


class AcceptedUnavailableError(OSError):
    """The app cannot read the accepted snapshot. Each consumer of a
    guarded path then fails closed."""


@dataclass(frozen=True)
class AcceptedView:
    """The accepted bytes of the guarded paths of one repository
    (TASK-109). Each consumer of a guarded path reads them in place of the
    working tree: the commit, the run tree, the copy of a test run, the
    instructions and the private skills. So a change that the app has not
    accepted never reaches them, also while the worker writes the tree
    during a check."""

    guarded: Callable[[str], bool]
    files: Mapping[str, bytes]

    def names(self, keep: Callable[[str], bool]) -> list[bytes]:
        """The accepted paths that ``keep`` takes, as git names."""
        return [p.encode() for p in self.files if keep(p)]


def read_accepted(
    tree: Path, path: str, limit: int, view: AcceptedView | None
) -> bytes | Refusal:
    """The bytes of ``path`` for a copy: the accepted bytes of a guarded
    path (a guarded path with no accepted bytes is missing), else the bytes
    of the tree under the read rules."""
    if view is not None and view.guarded(path):
        data = view.files.get(path)
        if data is None:
            return Refusal("missing")
        if len(data) > limit:
            return Refusal("too_large")
        return data
    return read_file(tree, path, limit, any_mode=True)


def read_record(git_dir: Path) -> dict[str, str] | None:
    """Path to blob ID, or ``None`` when the repository has no record."""
    try:
        data = json.loads((git_dir / ACCEPTED_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def store_record(git_dir: Path, record: dict[str, str]) -> None:
    """Store the record atomically (mode 0600), under the lock of the
    record file."""
    target = git_dir / ACCEPTED_FILE
    temp = git_dir / f"{ACCEPTED_FILE}.tmp"
    text = json.dumps(record, sort_keys=True)
    with _record_lock(git_dir):
        temp.write_text(text, encoding="utf-8")
        temp.chmod(0o600)
        temp.replace(target)


async def load_record(git_dir: Path) -> dict[str, str] | None:
    """``read_record`` in a worker thread. A cancel waits until the thread
    ends (``run_to_end``), as for ``save_record``."""
    return await run_to_end(read_record, git_dir)


async def save_record(git_dir: Path, record: dict[str, str]) -> None:
    """``store_record`` in a worker thread. The thread gets a copy of
    ``record``: a change of the caller after the call never reaches it.

    A cancel waits until the thread ends (``run_to_end``, not
    ``asyncio.to_thread``). The callers hold ``repos.lock`` around the read
    and the write of the record. So the next holder of the lock never reads
    the record while an earlier write still runs."""
    await run_to_end(store_record, git_dir, dict(record))


def _roots(patterns: tuple[str, ...]) -> set[str]:
    """The folders (or files) that hold each match of ``patterns``: the
    part of each pattern before its first glob part."""
    roots: set[str] = set()
    for pattern in patterns:
        parts: list[str] = []
        for part in pattern.strip("/").split("/"):
            if _GLOB & set(part):
                break
            parts.append(part)
        roots.add("/".join(parts))
    return roots


def _spellings(tree: Path, root: str) -> list[str]:
    """Each path of ``tree`` that spells ``root`` in another case, and
    ``root`` itself. The guard matches paths with no regard to case (the
    harness rule), so the scan must find each spelling. It follows no
    symlink."""
    found = [""]
    for part in root.split("/") if root else []:
        folded = part.casefold()
        nxt: list[str] = []
        for rel in found:
            full = tree / rel if rel else tree
            try:
                info = os.lstat(full)
                names = (
                    [p.name for p in full.iterdir()]
                    if stat.S_ISDIR(info.st_mode)
                    else []
                )
            except OSError:
                names = []
            matches = {n for n in names if n.casefold() == folded} | {part}
            nxt.extend(f"{rel}/{n}" if rel else n for n in sorted(matches))
        found = nxt[:MAX_FILES]
    return found


def scan(
    tree: Path, patterns: tuple[str, ...], guarded: Callable[[str], bool]
) -> dict[str, bytes | Refusal]:
    """The guarded files of ``tree``: path to bytes, or the refusal. The
    walk follows no symlink. A symlink or another non-file at a guarded
    path is a refusal."""
    found: dict[str, bytes | Refusal] = {}
    stack = sorted(
        {s for r in _roots(patterns) for s in _spellings(tree, r)}, reverse=True
    )
    seen: set[str] = set()
    while stack and len(found) < MAX_FILES:
        rel = stack.pop()
        if rel in seen:
            continue
        seen.add(rel)
        full = tree / rel if rel else tree
        try:
            info = os.lstat(full)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            if rel == ".git" or rel.startswith(".hagent"):
                continue
            if rel.casefold() in {f.casefold() for f in _files(patterns)}:
                # A folder at a guarded file path: a refused file.
                found[rel] = Refusal("not_a_file")
                continue
            try:
                names = sorted((p.name for p in full.iterdir()), reverse=True)
            except OSError:
                continue
            stack.extend(f"{rel}/{n}" if rel else n for n in names)
            continue
        if rel and guarded(rel):
            found[rel] = read_file(tree, rel, MAX_FILE_BYTES, any_mode=True)
    return found


def _files(patterns: tuple[str, ...]) -> set[str]:
    """The patterns that name one file: no glob part."""
    return {p.strip("/") for p in patterns if not _GLOB & set(p)}


async def update(
    git: Git,
    git_dir: Path,
    edits: Mapping[str, Callable[[bytes | None], bytes | None]],
) -> None:
    """Change the accepted bytes of each path of ``edits`` (old bytes to
    new bytes, ``None``: no file). The app calls it for its own writes,
    under the repository lock. A repository with no record stays without
    one: the first load takes ``main``."""
    record = await load_record(git_dir)
    if record is None:
        return
    for path, edit in edits.items():
        sha = record.get(path)
        old = None if sha is None else await git.read_blob(sha)
        new = edit(old)
        if new is None:
            record.pop(path, None)
        else:
            record[path] = await git.store_blob(new)
    await save_record(git_dir, record)


@dataclass
class Snapshot:
    """The accepted snapshot of one repository, in memory."""

    git: Git
    git_dir: Path
    record: dict[str, str]

    @classmethod
    async def load(
        cls, git: Git, git_dir: Path, guarded: Callable[[str], bool]
    ) -> Snapshot:
        """The snapshot of the record, or of ``main`` when there is none."""
        record = await load_record(git_dir)
        if record is None:
            record = {}
            if await git.head() is not None:
                out = await git.run("ls-tree", "-r", "-z", "--full-tree", BRANCH_REF)
                for item in out.split(b"\0"):
                    if not item:
                        continue
                    meta, _, name = item.partition(b"\t")
                    path = name.decode("utf-8", "surrogateescape")
                    fields = meta.split()
                    if len(fields) == 3 and fields[1] == b"blob" and guarded(path):  # noqa: PLR2004 - mode, type, ID
                        record[path] = fields[2].decode()
            await save_record(git_dir, record)
        return cls(git, git_dir, record)

    async def read(self, path: str) -> bytes | None:
        """The accepted bytes of ``path``, or ``None`` (no accepted file)."""
        sha = self.record.get(path)
        return None if sha is None else await self.git.read_blob(sha)

    async def sha(self, path: str) -> str | None:
        """The blob ID of ``path`` in the stored record now, or ``None``."""
        record = await load_record(self.git_dir)
        return None if record is None else record.get(path)

    async def accept(self, path: str, data: bytes | None) -> None:
        """Make ``data`` the accepted bytes of ``path`` (``None``: the path
        has no accepted file). It reads the stored record again, so that a
        write of the app since the load stays."""
        record = await load_record(self.git_dir) or dict(self.record)
        if data is None:
            record.pop(path, None)
        else:
            record[path] = await self.git.store_blob(data)
        await save_record(self.git_dir, record)
        self.record = record
