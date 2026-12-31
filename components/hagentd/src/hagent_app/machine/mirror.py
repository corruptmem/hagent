"""The mirror of a git repository in a machine (TASK-241.7, design-machine
section 21).

Terms:

- **Machine repository**: a git repository in a machine that the machine
  registered by name and path (``repos.py``). The machine is hostile: root
  in it makes each file, name and link of the repository.
- **Quarantine**: a bare git repository that the app makes with its own
  configuration. The app copies only object files into it, by a fixed name
  list. It is a cache: the app can delete it at each time.
- **Mirror**: a bare git repository that the app owns, one for each
  (agent, repository). Its ``main`` gets only commits that ``git fetch``
  checked (``transfer.fsckObjects``). ``RemotePusher`` pushes it.

Rules:

- The app never runs git on a folder that the machine wrote, and never
  copies a file that git reads as configuration or as a program
  (``config``, ``hooks/``, ``info/``, ``objects/info/alternates``,
  ``commondir``). It reads ``HEAD``, ``refs/heads/main`` and ``packed-refs``
  in Python and writes ``refs/heads/main`` of the quarantine itself.
- The app follows links only on the way to the folder that the machine
  registered (``browse.walk``: the app resolves each link itself, inside
  the machine). Below it, the app follows no link: ``.git`` must be a
  folder, and each copied file must be a regular file before and after its
  open. A ``.git`` file (a ``gitdir:`` link) is refused.
- Only ``main`` is mirrored, and only a repository with SHA-1 object names,
  loose refs or ``packed-refs`` (no reftable) and no ``shallow`` file.
- Objects never change, so the app copies only the names that the
  quarantine does not hold. It writes each file under a temporary name and
  renames it when it is complete. It removes the files that the machine no
  longer holds. It copies only packs (``pack-<hex>.pack``): ``git
  index-pack --fsck-objects`` makes each index again and checks each
  object. The fetch checks that no object of ``main`` is missing.
- Each git step on hostile data runs with an address-space limit
  (``skills.fetch.limited``), small pack windows, a time limit, a byte limit
  of its output and a kill of its process group.
- The fetch goes from the quarantine into the staging ref
  ``refs/hagent/incoming`` of the mirror. When ``main`` of the mirror is no
  ancestor of the new commit, the mirror keeps its ``main`` and the state
  says ``diverged``. The app never forces.
- A failed check or fetch deletes the quarantine, so a bad object does not
  stay. The next sync copies again.
- A sync has limits for files, bytes per file, total bytes and time. The
  file limit counts each entry of ``objects/``, also a name that is no
  object, so a listing never grows without a bound. All repositories of one
  agent share one more byte limit (``agent_bytes``).
- Each file and directory handle of the machine is closed after its use.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hagent_app.backup.gate import GIT_WRITES, Guard
from hagent_app.machine.browse import BrowseError, Reader, walk
from hagent_app.machine.sftp import Attrs, SftpError
from hagent_app.skills.fetch import (
    GIT_MEMORY_BYTES,
    GIT_MEMORY_OPTIONS,
    FetchError,
    GitFetcher,
)

_LOG = logging.getLogger(__name__)

MIB = 1024 * 1024
# The one branch of a mirror.
MAIN = "refs/heads/main"
# The staging ref of a fetch.
INCOMING = "refs/hagent/incoming"
_HEAD_TEXT = b"ref: refs/heads/main"
_SHA1 = re.compile(rb"[0-9a-f]{40}")
_SHA256 = re.compile(rb"[0-9a-f]{64}")
_LOOSE_DIR = re.compile(rb"[0-9a-f]{2}")
_LOOSE = re.compile(rb"[0-9a-f]{38}")
_PACK = re.compile(rb"pack-[0-9a-f]{40}\.pack")
_ZERO = "0" * 40
# The files of one pack in the quarantine: the copied pack, and the index
# and the reverse index that ``index-pack`` makes.
_PACK_FILES = (".pack", ".idx", ".rev")
# The prefix of a file that a copy writes now.
_TEMP = ".hagent-tmp-"
# The state file of one mirror, next to its git directories.
STATE_FILE = "mirror.json"
# The longest error text that the state keeps.
ERROR_CHARS = 500
# The delay before the next sync after a failure, and the longest delay.
BASE_DELAY = 60.0
MAX_DELAY = 3600.0
# The largest list of one folder of a commit.
LIST_BYTES = 1 * MIB


@dataclass(frozen=True, slots=True)
class MirrorLimits:
    """The runaway limits of one sync (design-machine section 21.5)."""

    # The entries of ``objects/`` that a listing reads (each name counts).
    files: int = 200_000
    loose_bytes: int = 64 * MIB
    pack_bytes: int = 1024 * MIB
    # The bytes of the quarantine, and of the mirror.
    total_bytes: int = 2048 * MIB
    # The bytes of all quarantines and mirrors of one agent.
    agent_bytes: int = 8192 * MIB
    ref_bytes: int = 1 * MIB
    # The whole sync, and one read call.
    sync_seconds: float = 900.0
    read_seconds: float = 30.0
    git_seconds: float = 600.0
    git_memory: int = GIT_MEMORY_BYTES
    links: int = 40
    parts: int = 256


class MirrorError(Exception):
    """A sync that the app refuses or that failed. ``message`` holds no file
    content and no file name of the machine."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Tip:
    """The git directory of a machine repository and the commit of its
    ``main`` (``None``: no commit yet)."""

    git_dir: bytes
    commit: str | None


@dataclass(frozen=True, slots=True)
class MirrorState:
    """The state of one mirror (``STATE_FILE``).

    - ``commit``: ``main`` of the mirror, at ``mirrored_at``.
    - ``machine_commit``: ``main`` in the machine at the last read, at
      ``seen_at``.
    - ``diverged``: ``main`` in the machine is no descendant of ``commit``.
      The mirror keeps ``commit``.
    - ``error``: the error of the last sync, ``failures`` in a row, and
      ``retry_at``: the earliest next try.
    """

    commit: str | None = None
    mirrored_at: str | None = None
    machine_commit: str | None = None
    seen_at: str | None = None
    diverged: bool = False
    error: str | None = None
    failures: int = 0
    retry_at: str | None = None
    attempt_at: str | None = None

    def to_data(self) -> dict[str, Any]:
        return asdict(self)

    def but(self, **changes: Any) -> MirrorState:
        return replace(self, **changes)


def load_state(folder: Path) -> MirrorState:
    """The stored state, or the empty state for a missing or bad file."""
    try:
        data = json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return MirrorState()
    if not isinstance(data, dict):
        return MirrorState()
    names = {f.name for f in fields(MirrorState)}
    try:
        return MirrorState(**{k: v for k, v in data.items() if k in names})
    except TypeError:
        return MirrorState()


def store_state(folder: Path, state: MirrorState) -> None:
    """Write the state in one step (a new file, then a rename)."""
    path = folder / STATE_FILE
    temp = path.with_name(f".{STATE_FILE}.{os.getpid()}")
    temp.write_text(json.dumps(state.to_data(), sort_keys=True), encoding="utf-8")
    temp.replace(path)


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One entry of a commit. ``kind`` is ``file``, ``folder``, ``link`` or
    ``submodule``. ``path`` starts at the root of the repository."""

    path: str
    kind: str
    ident: str
    size: int | None


def _entry(line: bytes) -> TreeEntry:
    """One record of ``git ls-tree -z --long``."""
    facts, _, path = line.partition(b"\t")
    mode, _type, ident, size = facts.decode("ascii").split()
    kind = {"040000": "folder", "120000": "link", "160000": "submodule"}.get(
        mode, "file"
    )
    return TreeEntry(
        path.decode("utf-8", "replace"),
        kind,
        ident,
        int(size) if size.isdigit() else None,
    )


@dataclass(frozen=True, slots=True)
class MirrorPaths:
    """The folders of one mirror. ``folder`` holds them all."""

    folder: Path

    @property
    def mirror(self) -> Path:
        return self.folder / "mirror.git"

    @property
    def quarantine(self) -> Path:
        return self.folder / "quarantine.git"

    @property
    def home(self) -> Path:
        return self.folder / "home"


def _safe_part(part: str) -> bool:
    """A name that is one folder below its parent."""
    return bool(part) and "/" not in part and part not in {".", ".."}


def _plain_dir(path: Path) -> bool:
    """A folder of an agent or of a repository. A name with a dot is a work folder of
    the app."""
    return path.is_dir() and not path.is_symlink() and not path.name.startswith(".")


def _join(base: bytes, *parts: bytes) -> bytes:
    return base.rstrip(b"/") + b"".join(b"/" + p for p in parts)


# ------------------------------------------------------------------ reads


async def _lstat(reader: Reader, path: bytes) -> Attrs | None:
    try:
        return await reader.lstat(path)
    except SftpError as err:
        if err.not_found:
            return None
        raise


async def _small(reader: Reader, path: bytes, limit: int) -> bytes | None:
    """The bytes of a small regular file, or ``None`` when it is missing.
    No link is followed: the type is checked before and after the open."""
    attrs = await _lstat(reader, path)
    if attrs is None:
        return None
    if not attrs.is_file:
        raise MirrorError("bad_repository", "a git file is not a regular file")
    if attrs.size > limit:
        raise MirrorError("too_large", "a ref file is above its limit")
    handle, attrs = await reader.open(path)
    try:
        if not attrs.is_file:
            raise MirrorError("bad_repository", "a git file is not a regular file")
        data = b""
        while len(data) <= limit:
            part = await reader.read(handle, len(data), limit + 1 - len(data))
            if not part:
                break
            data += part
    finally:
        await reader.close(handle)
    if len(data) > limit:
        raise MirrorError("too_large", "a ref file is above its limit")
    return data


def _commit(text: bytes) -> str:
    value = text.strip()
    if _SHA1.fullmatch(value):
        return value.decode()
    if _SHA256.fullmatch(value):
        raise MirrorError(
            "unsupported_repository", "the repository uses SHA-256 object names"
        )
    raise MirrorError("bad_repository", "refs/heads/main is not a commit name")


def _packed(text: bytes) -> str | None:
    """The commit of ``main`` in a ``packed-refs`` text."""
    for line in text.splitlines():
        if line.startswith((b"#", b"^")):
            continue
        sha, _, name = line.partition(b" ")
        if name.strip() == MAIN.encode():
            return _commit(sha)
    return None


async def read_tip(reader: Reader, path: bytes, limits: MirrorLimits) -> Tip:
    """The git directory and the commit of ``main`` of the repository at
    ``path``. Raise ``MirrorError``."""
    try:
        top, attrs = await walk(reader, path, links=limits.links, parts=limits.parts)
    except BrowseError as err:
        raise MirrorError("no_repository", err.message) from None
    except SftpError as err:
        if err.not_found:
            raise MirrorError("no_repository", "no folder at this path") from None
        raise
    if not attrs.is_dir:
        raise MirrorError("no_repository", "the path is not a folder")
    git_dir = _join(top, b".git")
    found = await _lstat(reader, git_dir)
    if found is None:
        raise MirrorError("no_repository", "the folder holds no .git folder")
    if found.is_file:
        raise MirrorError(
            "git_file",
            "the .git entry is a file (a gitdir link): register the folder "
            "that holds the git directory",
        )
    if not found.is_dir:
        raise MirrorError("bad_repository", ".git is not a folder")
    if await _lstat(reader, _join(git_dir, b"shallow")) is not None:
        raise MirrorError("unsupported_repository", "the repository is shallow")
    if await _lstat(reader, _join(git_dir, b"reftable")) is not None:
        raise MirrorError("unsupported_repository", "the repository uses reftable")
    head = await _small(reader, _join(git_dir, b"HEAD"), 256)
    if head is None or head.rstrip(b"\n") != _HEAD_TEXT:
        raise MirrorError(
            "unsupported_head", "HEAD must name refs/heads/main (main only for now)"
        )
    loose = await _small(reader, _join(git_dir, b"refs", b"heads", b"main"), 256)
    if loose is not None:
        return Tip(git_dir, _commit(loose))
    packed = await _small(reader, _join(git_dir, b"packed-refs"), limits.ref_bytes)
    return Tip(git_dir, None if packed is None else _packed(packed))


class _Listing:
    """The entries of the directories of one listing, as they come. Each
    entry counts against ``limit``, also a name that is no object, so a
    hostile folder cannot make the app keep or read an unbounded list."""

    def __init__(self, reader: Reader, limit: int) -> None:
        self._reader = reader
        self._limit = limit
        self.seen = 0

    async def entries(self, path: bytes) -> AsyncGenerator[tuple[bytes, Attrs]]:
        async with contextlib.aclosing(self._reader.entries(path)) as found:
            async for entry in found:
                self.seen += 1
                if self.seen > self._limit:
                    msg = "the objects folder has too many entries"
                    raise MirrorError("too_large", msg)
                yield entry


async def list_objects(
    reader: Reader, git_dir: bytes, limits: MirrorLimits
) -> dict[str, tuple[bytes, int]]:
    """The object files of the repository by their name under ``objects/``
    (``ab/cdef...`` or ``pack/pack-<hex>.pack``), with their path and size.
    Only regular files with a name of the fixed list count. Raise
    ``MirrorError`` when the entries of the folders (each name, also a name
    that is no object) go above the file limit."""
    objects = _join(git_dir, b"objects")
    attrs = await _lstat(reader, objects)
    if attrs is None or not attrs.is_dir:
        raise MirrorError("bad_repository", "the repository has no objects folder")
    found: dict[str, tuple[bytes, int]] = {}
    listing = _Listing(reader, limits.files)
    # The folders to read after the top: a directory handle of the top
    # stays open only while the top is read.
    folders: list[bytes] = []
    async with contextlib.aclosing(listing.entries(objects)) as top:
        async for name, entry in top:
            if entry.is_dir and (_LOOSE_DIR.fullmatch(name) or name == b"pack"):
                folders.append(name)
    for name in folders:
        folder = _join(objects, name)
        async with contextlib.aclosing(listing.entries(folder)) as leaves:
            async for leaf, item in leaves:
                if not item.is_file:
                    continue
                if name == b"pack":
                    if _PACK.fullmatch(leaf):
                        found[f"pack/{leaf.decode()}"] = (
                            _join(folder, leaf),
                            item.size,
                        )
                elif _LOOSE.fullmatch(leaf):
                    key = f"{name.decode()}/{leaf.decode()}"
                    found[key] = (_join(folder, leaf), item.size)
    return found


# ------------------------------------------------------------------ git


# The options of each git step of a mirror. The fetch adds the file
# protocol (``_FETCH_OPTIONS``).
_OPTIONS = (
    "protocol.allow=never",
    f"core.hooksPath={os.devnull}",
    "core.fsmonitor=false",
    "core.autocrlf=false",
    "core.logAllRefUpdates=false",
    "credential.helper=",
    "submodule.recurse=false",
    "fetch.recurseSubmodules=false",
    "transfer.fsckObjects=true",
    "fetch.fsckObjects=true",
    "gc.auto=0",
    "maintenance.auto=false",
    "init.defaultBranch=main",
    *GIT_MEMORY_OPTIONS,
)
_FETCH_OPTIONS = ("protocol.file.allow=always",)
# ``git fetch`` copies the commits, changes no ref and lists what it would change. So
# the app can compare the settings again before a ref moves, and holds no lock during a
# fetch. A ref cannot move to a commit that is not there.
LIST_CHANGES = ("--dry-run", "--porcelain")


class MirrorGit(GitFetcher):
    """The git steps of a mirror, with the limits of ``GitFetcher``
    (address space, output bytes, time, a kill of the process group)."""

    def __init__(self, limits: MirrorLimits, git: str = "git") -> None:
        super().__init__(
            timeout=limits.git_seconds,
            memory_bytes=limits.git_memory,
            max_repo_bytes=limits.total_bytes,
            git=git,
        )

    async def step(
        self,
        home: Path,
        git_dir: Path,
        *args: str,
        options: tuple[str, ...] = (),
        watch: bool = False,
    ) -> str:
        """Run ``git <args>`` on ``git_dir``. Raise ``MirrorError``. With
        ``watch``, git stops when ``git_dir`` grows past the byte limit."""
        command, env = self._step(home, git_dir, args, options)
        try:
            if watch:
                return await self._run(command, env, repo=git_dir, watch=True)
            return await self._run(command, env, repo=None)
        except FetchError as err:
            raise MirrorError(err.code, err.message) from None

    async def output(
        self, home: Path, git_dir: Path, *args: str, max_output: int
    ) -> bytes:
        """The output of ``git <args>`` on ``git_dir``, at most ``max_output``
        bytes. Raise ``MirrorError``."""
        command, env = self._step(home, git_dir, args, ())
        try:
            return await self._run_bytes(command, env, repo=None, max_output=max_output)
        except FetchError as err:
            raise MirrorError(err.code, err.message) from None

    def _step(
        self, home: Path, git_dir: Path, args: Sequence[str], options: Sequence[str]
    ) -> tuple[list[str], dict[str, str]]:
        """The command line and the environment of one step."""
        command = [self._git]
        for option in (*_OPTIONS, *options):
            command += ["-c", option]
        command += [f"--git-dir={git_dir}", *args]
        env = self.environment(str(home)) | {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        }
        return command, env


def changes(text: str) -> list[tuple[str, str, str]]:
    """The output of ``LIST_CHANGES``: each ref with its old and its new commit."""
    # A line is ``<flag> <old> <new> <ref>``. The flag can be a space.
    found = (line[2:].split(" ", 2) for line in text.split("\n") if line)
    return [(ref, old, new) for old, new, ref in found]


def _now() -> datetime:
    return datetime.now(UTC)


def _size(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size  # noqa: PTH118
    return total


def _local_objects(quarantine: Path) -> set[str]:
    """The object files of the quarantine by name, and its temporary
    files (``_TEMP``, which a stopped copy left)."""
    objects = quarantine / "objects"
    found: set[str] = set()
    if not objects.is_dir():
        return found
    for folder in objects.iterdir():
        if not folder.is_dir() or folder.is_symlink():
            continue
        if folder.name == "pack":
            found |= {
                f"pack/{f.name}"
                for f in folder.iterdir()
                if f.name.endswith(_PACK_FILES) or f.name.startswith(_TEMP)
            }
        elif _LOOSE_DIR.fullmatch(folder.name.encode()):
            found |= {f"{folder.name}/{f.name}" for f in folder.iterdir()}
    return found


def _prune(quarantine: Path, keep: set[str]) -> int:
    """Remove each object file that the machine no longer lists, each
    index of a removed pack and each temporary file. Return the count."""
    removed = 0
    for name in _local_objects(quarantine):
        stem, dot, suffix = name.rpartition(".")
        base = f"{stem}.pack" if dot and f".{suffix}" in _PACK_FILES else name
        if base in keep and _TEMP not in name:
            continue
        with contextlib.suppress(OSError):
            (quarantine / "objects" / name).unlink()
            removed += 1
    return removed


def _part(data: bytes) -> bytes:
    """One read of a copy. An empty read before the end: the file became
    shorter."""
    if not data:
        raise MirrorError("changed", "an object file became shorter")
    return data


def _open_temp(path: Path) -> Any:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    return os.fdopen(fd, "wb")


def _write_ref(quarantine: Path, commit: str) -> None:
    path = quarantine / "refs" / "heads" / "main"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".main.hagent")
    temp.write_text(commit + "\n", encoding="ascii")
    temp.replace(path)


class Mirror:
    """The mirror of machine repositories under ``root`` (one folder for
    each agent and repository)."""

    def __init__(
        self,
        root: Path,
        limits: MirrorLimits | None = None,
        *,
        git: str = "git",
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.root = root
        self.limits = limits or MirrorLimits()
        self._git = MirrorGit(self.limits, git)
        self._clock = clock

    def available(self) -> bool:
        return self._git.available()

    def paths(self, agent_id: str, name: str) -> MirrorPaths:
        return MirrorPaths(self.root / agent_id / name)

    def state(self, agent_id: str, name: str) -> MirrorState:
        return load_state(self.paths(agent_id, name).folder)

    def save(self, agent_id: str, name: str, state: MirrorState) -> None:
        folder = self.paths(agent_id, name).folder
        folder.mkdir(parents=True, exist_ok=True)
        store_state(folder, state)

    def remove(self, agent_id: str, name: str) -> None:
        """Delete the mirror of one repository (a delete of its
        registration)."""
        if _safe_part(agent_id) and _safe_part(name):
            shutil.rmtree(self.paths(agent_id, name).folder, ignore_errors=True)

    def remove_agent(self, agent_id: str) -> None:
        """Delete each mirror of an agent (a delete of the agent)."""
        if _safe_part(agent_id):
            shutil.rmtree(self.root / agent_id, ignore_errors=True)

    def folders(self) -> list[str]:
        """The folder of each mirror as ``<agent ID>/<name>``: the direct
        folders of ``root`` and their direct folders. A link counts as no
        folder."""
        found: list[str] = []
        if not self.root.is_dir():
            return found
        for agent in self.root.iterdir():
            if not _plain_dir(agent):
                continue
            found.extend(
                f"{agent.name}/{repo.name}"
                for repo in agent.iterdir()
                if _plain_dir(repo)
            )
        return sorted(found)

    def remove_empty(self) -> None:
        """Delete each agent folder that holds nothing."""
        if not self.root.is_dir():
            return
        for agent in self.root.iterdir():
            if _plain_dir(agent):
                with contextlib.suppress(OSError):
                    agent.rmdir()

    async def head(self, agent_id: str, name: str) -> str | None:
        """``main`` of the mirror, or ``None``."""
        paths = self.paths(agent_id, name)
        if not (paths.mirror / "HEAD").is_file():
            return None
        return await self._resolve(paths, paths.mirror, MAIN)

    async def entries(
        self, agent_id: str, name: str, commit: str, path: str, *, inside: bool
    ) -> list[TreeEntry]:
        """The entry at ``path`` of a commit, or with ``inside`` the entries of
        the folder at ``path`` (an empty ``path`` is the root). git takes the
        path as it is, with no pattern."""
        paths = self.paths(agent_id, name)
        where = [] if not path else [f"{path}/" if inside else path]
        out = await self._git.output(
            paths.home,
            paths.mirror,
            "ls-tree",
            "-z",
            "--long",
            "--full-tree",
            "--end-of-options",
            commit,
            *where,
            max_output=LIST_BYTES,
        )
        return [_entry(line) for line in out.split(b"\0") if line]

    async def blob(self, agent_id: str, name: str, ident: str, size: int) -> bytes:
        """The content of a file object of at most ``size`` bytes."""
        paths = self.paths(agent_id, name)
        return await self._git.output(
            paths.home, paths.mirror, "cat-file", "blob", ident, max_output=size
        )

    # -------------------------------------------------------------- sync

    async def sync(
        self,
        reader: Reader,
        agent_id: str,
        name: str,
        path: bytes,
        guard: Guard,
    ) -> MirrorState:
        """Read ``main`` of the repository at ``path`` and copy a new commit
        into the mirror. Return the new state; the state also holds each
        error. The refs of the mirror change inside ``guard``: it holds
        ``GIT_WRITES`` and the lock under which the pusher reads ``main``. The
        caller sets the time limit."""
        paths = self.paths(agent_id, name)
        state = await asyncio.to_thread(load_state, paths.folder)
        now = self._clock().isoformat()
        try:
            tip = await read_tip(reader, path, self.limits)
            seen = state.machine_commit
            state = state.but(machine_commit=tip.commit, seen_at=now)
            # No new commit: the mirror has it, or it diverged and the
            # machine still has the same commit.
            if (
                tip.commit is None
                or (tip.commit == state.commit and not state.diverged)
                or (state.diverged and tip.commit == seen and state.error is None)
            ):
                state = state.but(error=None, failures=0, retry_at=None)
            else:
                state = await self._copy(reader, paths, tip, guard, state)
        except MirrorError as err:
            state = self.failed(state, f"{err.code}: {err.message}")
        except SftpError as err:
            code = "no_access" if err.denied else "read_failed"
            state = self.failed(state, f"{code}: the machine could not read a file")
        state = state.but(attempt_at=now)
        await asyncio.to_thread(self.save, agent_id, name, state)
        return state

    def failed(self, state: MirrorState, text: str) -> MirrorState:
        """``state`` with an error and the time of the next try: the delay
        doubles with each failure in a row (``BASE_DELAY`` to
        ``MAX_DELAY``)."""
        failures = state.failures + 1
        delay = min(BASE_DELAY * 2 ** (failures - 1), MAX_DELAY)
        retry = self._clock() + timedelta(seconds=delay)
        _LOG.warning(
            "machine repository mirror: the sync failed (%d in a row): %s",
            failures,
            text,
        )
        return state.but(
            error=text[:ERROR_CHARS], failures=failures, retry_at=retry.isoformat()
        )

    async def _copy(
        self,
        reader: Reader,
        paths: MirrorPaths,
        tip: Tip,
        guard: Guard,
        state: MirrorState,
    ) -> MirrorState:
        assert tip.commit is not None  # noqa: S101 - checked by the caller
        await self._init(paths)
        try:
            listed = await list_objects(reader, tip.git_dir, self.limits)
            await asyncio.to_thread(_prune, paths.quarantine, set(listed))
            await self._fetch_files(reader, paths.quarantine, listed)
            await self._index_packs(paths, listed)
            await asyncio.to_thread(_write_ref, paths.quarantine, tip.commit)
            return await self._fetch(paths, tip.commit, guard, state)
        except MirrorError:
            # A bad object or a limit: copy again from nothing next time. A
            # read fault of the machine (``SftpError``) or a time limit keeps
            # the copied files, so the next sync goes on from them.
            await asyncio.to_thread(shutil.rmtree, paths.quarantine, ignore_errors=True)
            raise

    async def _init(self, paths: MirrorPaths) -> None:
        for folder in (paths.home, paths.folder):
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        for repo in (paths.mirror, paths.quarantine):
            if not (repo / "HEAD").is_file():
                await asyncio.to_thread(shutil.rmtree, repo, ignore_errors=True)
                await self._git.step(
                    paths.home,
                    repo,
                    "init",
                    "--quiet",
                    "--bare",
                    "--template=",
                    "--initial-branch=main",
                )

    async def _fetch_files(
        self, reader: Reader, quarantine: Path, listed: dict[str, tuple[bytes, int]]
    ) -> None:
        have = await asyncio.to_thread(_local_objects, quarantine)
        total = await asyncio.to_thread(_size, quarantine)
        # All quarantines and mirrors of the agent (L2): a runaway bound.
        agent_total = await asyncio.to_thread(_size, quarantine.parent.parent)
        for name, (path, size) in sorted(listed.items()):
            if name in have:
                continue
            limit = (
                self.limits.pack_bytes
                if name.startswith("pack/")
                else self.limits.loose_bytes
            )
            if size > limit:
                raise MirrorError("too_large", "an object file is above its limit")
            total += size
            if total > self.limits.total_bytes:
                raise MirrorError("too_large", "the repository is above its limit")
            agent_total += size
            if agent_total > self.limits.agent_bytes:
                msg = "the repositories of this machine are above their limit"
                raise MirrorError("too_large", msg)
            await self._copy_file(reader, path, quarantine / "objects" / name, size)

    async def _copy_file(
        self, reader: Reader, path: bytes, target: Path, size: int
    ) -> None:
        """Copy one regular file of ``size`` bytes. No link is followed."""
        async with asyncio.timeout(self.limits.read_seconds):
            attrs = await reader.lstat(path)
            if not attrs.is_file:
                raise MirrorError("bad_repository", "an object is not a regular file")
            handle, attrs = await reader.open(path)
        try:
            await self._read_into(reader, handle, attrs, target, size)
        finally:
            await reader.close(handle)

    async def _read_into(
        self, reader: Reader, handle: bytes, attrs: Attrs, target: Path, size: int
    ) -> None:
        if not attrs.is_file or attrs.size != size:
            raise MirrorError("changed", "an object file changed during the copy")
        temp = target.with_name(_TEMP + target.name)
        await asyncio.to_thread(temp.unlink, missing_ok=True)
        out = await asyncio.to_thread(_open_temp, temp)
        try:
            at = 0
            while at < size:
                async with asyncio.timeout(self.limits.read_seconds):
                    part = await reader.read(handle, at, size - at)
                await asyncio.to_thread(out.write, _part(part))
                at += len(part)
        except BaseException:
            await asyncio.to_thread(out.close)
            await asyncio.to_thread(temp.unlink, missing_ok=True)
            raise
        await asyncio.to_thread(out.close)
        await asyncio.to_thread(temp.replace, target)

    async def _index_packs(
        self, paths: MirrorPaths, listed: dict[str, tuple[bytes, int]]
    ) -> None:
        """Make the index of each pack. ``--fsck-objects`` checks each object
        of the pack. It does not check the links between objects, as
        ``--strict`` does: a pack can name an object of a later pack, and a
        cruft pack can name an object that git removed. The fetch into the
        mirror checks the links of each object of ``main``."""
        for name in sorted(listed):
            if not name.startswith("pack/"):
                continue
            pack = paths.quarantine / "objects" / name
            if pack.with_suffix(".idx").is_file():
                continue
            await self._git.step(
                paths.home,
                paths.quarantine,
                "index-pack",
                "--fsck-objects",
                "--threads=1",
                str(pack),
                watch=True,
            )

    async def _resolve(self, paths: MirrorPaths, repo: Path, ref: str) -> str | None:
        out = await self._git.step(
            paths.home,
            repo,
            "for-each-ref",
            "--format=%(objectname)",
            "--end-of-options",
            ref,
        )
        found = out.strip()
        return found if _SHA1.fullmatch(found.encode()) else None

    async def _fetch(
        self, paths: MirrorPaths, commit: str, guard: Guard, state: MirrorState
    ) -> MirrorState:
        """Fetch ``commit`` from the quarantine into the mirror and move
        ``main`` when it is a fast-forward."""
        async with GIT_WRITES.write():
            out = await self._git.step(
                paths.home,
                paths.mirror,
                "fetch",
                *LIST_CHANGES,
                "--no-tags",
                "--no-recurse-submodules",
                "--end-of-options",
                f"file://{paths.quarantine}",
                f"+{MAIN}:{INCOMING}",
                options=_FETCH_OPTIONS,
                watch=True,
            )
        moves = changes(out)
        incoming = (
            moves[0][2] if moves else await self._resolve(paths, paths.mirror, INCOMING)
        )
        if incoming != commit:
            raise MirrorError("changed", "the fetch gave another commit")
        async with guard():
            # It keeps the commit also when ``main`` does not move.
            await self._git.step(
                paths.home, paths.mirror, "update-ref", INCOMING, commit
            )
            old = await self._resolve(paths, paths.mirror, MAIN)
            if old is not None and old != commit:
                ahead = await self._git.step(
                    paths.home,
                    paths.mirror,
                    "rev-list",
                    "--max-count=1",
                    "--end-of-options",
                    old,
                    f"^{commit}",
                )
                if ahead.strip():
                    _LOG.warning(
                        "machine repository mirror %s: main in the machine is no "
                        "descendant of the mirror; the mirror keeps %s",
                        paths.folder.name,
                        old[:12],
                    )
                    return state.but(
                        diverged=True, error=None, failures=0, retry_at=None
                    )
            if old != commit:
                await self._git.step(
                    paths.home,
                    paths.mirror,
                    "update-ref",
                    MAIN,
                    commit,
                    old or _ZERO,
                )
        now = self._clock().isoformat()
        return state.but(
            commit=commit,
            mirrored_at=now if old != commit else state.mirrored_at,
            diverged=False,
            error=None,
            failures=0,
            retry_at=None,
        )
