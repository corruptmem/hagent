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
  index-pack --strict`` makes each index again and checks each object.
- Each git step on hostile data runs with an address-space limit
  (``skills.fetch.limited``), small pack windows, a time limit, a byte limit
  of its output and a kill of its process group.
- The fetch goes from the quarantine into the staging ref
  ``refs/hagent/incoming`` of the mirror. When ``main`` of the mirror is no
  ancestor of the new commit, the mirror keeps its ``main`` and the state
  says ``diverged``. The app never forces.
- A failed check or fetch deletes the quarantine, so a bad object does not
  stay. The next sync copies again.
- A sync has limits for files, bytes per file, total bytes and time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
from collections.abc import AsyncGenerator, Callable
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hagent_app.backup.gate import GIT_WRITES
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


@dataclass(frozen=True, slots=True)
class MirrorLimits:
    """The runaway limits of one sync (design-machine section 21.5)."""

    files: int = 200_000
    loose_bytes: int = 64 * MIB
    pack_bytes: int = 1024 * MIB
    # The bytes of the quarantine, and of the mirror.
    total_bytes: int = 2048 * MIB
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
    if not attrs.is_file:
        raise MirrorError("bad_repository", "a git file is not a regular file")
    data = b""
    while len(data) <= limit:
        part = await reader.read(handle, len(data), limit + 1 - len(data))
        if not part:
            break
        data += part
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


async def _all(
    entries: AsyncGenerator[tuple[bytes, Attrs]],
) -> list[tuple[bytes, Attrs]]:
    async with contextlib.aclosing(entries) as found:
        return [entry async for entry in found]


async def list_objects(
    reader: Reader, git_dir: bytes, limits: MirrorLimits
) -> dict[str, tuple[bytes, int]]:
    """The object files of the repository by their name under ``objects/``
    (``ab/cdef...`` or ``pack/pack-<hex>.pack``), with their path and size.
    Only regular files with a name of the fixed list count. Raise
    ``MirrorError`` above the file limit."""
    objects = _join(git_dir, b"objects")
    attrs = await _lstat(reader, objects)
    if attrs is None or not attrs.is_dir:
        raise MirrorError("bad_repository", "the repository has no objects folder")
    found: dict[str, tuple[bytes, int]] = {}

    def add(name: str, path: bytes, size: int) -> None:
        if len(found) >= limits.files:
            raise MirrorError("too_large", "the repository has too many object files")
        found[name] = (path, size)

    for name, entry in await _all(reader.entries(objects)):
        if _LOOSE_DIR.fullmatch(name) and entry.is_dir:
            folder = _join(objects, name)
            for leaf, item in await _all(reader.entries(folder)):
                if _LOOSE.fullmatch(leaf) and item.is_file:
                    key = f"{name.decode()}/{leaf.decode()}"
                    add(key, _join(folder, leaf), item.size)
        elif name == b"pack" and entry.is_dir:
            folder = _join(objects, b"pack")
            for leaf, item in await _all(reader.entries(folder)):
                if _PACK.fullmatch(leaf) and item.is_file:
                    add(f"pack/{leaf.decode()}", _join(folder, leaf), item.size)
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
        try:
            if watch:
                return await self._run(command, env, repo=git_dir, watch=True)
            return await self._run(command, env, repo=None)
        except FetchError as err:
            raise MirrorError(err.code, err.message) from None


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
        shutil.rmtree(self.paths(agent_id, name).folder, ignore_errors=True)

    def remove_agent(self, agent_id: str) -> None:
        """Delete each mirror of an agent (a delete of the agent)."""
        if agent_id and "/" not in agent_id and agent_id not in {".", ".."}:
            shutil.rmtree(self.root / agent_id, ignore_errors=True)

    async def head(self, agent_id: str, name: str) -> str | None:
        """``main`` of the mirror, or ``None``."""
        paths = self.paths(agent_id, name)
        if not (paths.mirror / "HEAD").is_file():
            return None
        return await self._resolve(paths, paths.mirror, MAIN)

    # -------------------------------------------------------------- sync

    async def sync(
        self,
        reader: Reader,
        agent_id: str,
        name: str,
        path: bytes,
        lock: asyncio.Lock,
    ) -> MirrorState:
        """Read ``main`` of the repository at ``path`` and copy a new commit
        into the mirror. Return the new state; the state also holds each
        error. ``lock`` guards the ref update of the mirror (the pusher reads
        ``main`` under it). The caller sets the time limit."""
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
                state = await self._copy(reader, paths, tip, lock, state)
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
        lock: asyncio.Lock,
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
            return await self._fetch(paths, tip.commit, lock, state)
        except MirrorError as err:
            if err.code not in {"read_failed", "no_access"}:
                # A bad object or a limit: copy again from nothing next time.
                await asyncio.to_thread(
                    shutil.rmtree, paths.quarantine, ignore_errors=True
                )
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
        """Make the index of each pack: ``index-pack --strict`` checks each
        object of it."""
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
                "--strict",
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
        self, paths: MirrorPaths, commit: str, lock: asyncio.Lock, state: MirrorState
    ) -> MirrorState:
        """Fetch ``commit`` from the quarantine into the mirror and move
        ``main`` when it is a fast-forward."""
        async with GIT_WRITES.write():
            await self._git.step(
                paths.home,
                paths.mirror,
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-recurse-submodules",
                "--no-write-fetch-head",
                "--end-of-options",
                f"file://{paths.quarantine}",
                f"+{MAIN}:{INCOMING}",
                options=_FETCH_OPTIONS,
                watch=True,
            )
        incoming = await self._resolve(paths, paths.mirror, INCOMING)
        if incoming != commit:
            raise MirrorError("changed", "the fetch gave another commit")
        async with lock:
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
                async with GIT_WRITES.write():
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
