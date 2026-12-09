"""The sandbox service: runs code for agents in their workspaces.

Design section 19.1 describes the sandbox. This module adds the parts
around the launcher:

- **Outer UID**: each agent workspace gets its own user ID from the
  ``sandbox_uids`` table. The app never gives a UID to a second workspace.
- **Ownership**: the app writes workspace files as root, mode 0600. Before
  each run, the service gives every entry of the workspace to the outer
  UID. It follows no symlink.
- **Quota**: the workspace quota (design section 13.5) also covers files
  that sandbox code writes. A file counts with its apparent size or its
  disk blocks, whichever is larger. The file size rlimit is the free quota
  at the start, at most 64 MiB. While the code runs, the service counts the
  workspace about every 0.5 s and stops the run at the quota. If the
  workspace is still over the quota after the run, the files stay, the
  result says so, and new runs and tool writes fail until the agent deletes
  files.
- **Disk guard**: a file that the code unlinks while it holds it open uses
  disk blocks that no walk sees. So the watch also checks the free space of
  the data folder, and stops the run below ``sandbox_min_free_disk_mb``.
- **Eviction** (task-50): with ``workspace.eviction`` ``lru``, a run that
  passes the quota still stops. Then, still under the lock, the app
  removes the least recently used files until the workspace is back under
  its limits. The run's new and changed files go last. The result lists
  the removed paths.
- **Lock**: the workspace lock is held for the whole run. So a tool write
  and a run never overlap, and two runs of one workspace never overlap.
- **UID lock** (TASK-187): RLIMIT_NPROC counts every task of an outer UID.
  So the one-off runs of one outer UID (workspace runs, commands in a
  working tree, one-off workers, scratch runs) take turns: each run gets
  its full process limit. A rule run has its own outer UID (the key
  ``<agent ID>/rule``), so it never waits for a long workspace run (design
  section 10.8). A run waits at most its wall time for the lock, then
  fails with ``sandbox_busy``. A run that waited more than
  ``WAIT_NOTE_SECONDS`` gets a note.
- **Limit notes** (TASK-187): a run that hit a limit gets a note that names
  the limit, its setting and value, and the observed use
  (``sandbox/notes.py``).
- **Probe**: at start, the service runs one tiny command. The result tells
  the UI and the tool whether the sandbox works on this system.
- **Scratch runs**: a rule script (design section 10.8) runs in a new empty
  folder under ``sandbox-rules`` instead of the agent workspace. The folder
  belongs to the outer UID of the agent, has a small quota, and goes away
  after the run. The service removes left-over folders at start.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import platform
import shutil
import stat
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from hagent_app.agents.definition import AgentDefinition
from hagent_app.sandbox.host_guard import HostMemoryGuard
from hagent_app.sandbox.launcher import (
    MIB,
    WORKSPACE_MOUNT,
    Language,
    LimitName,
    Limits,
    RunResult,
    Runtime,
    SandboxStartError,
    check_workspace,
    run,
)
from hagent_app.sandbox.notes import NoteValues, limit_note, wait_note
from hagent_app.sandbox.seccomp import SeccompUnavailableError
from hagent_app.settings.model import (
    DEFAULT_SANDBOX_LIMITS,
    DEFAULT_SANDBOX_MIN_FREE_DISK_MB,
)
from hagent_app.storage import Database
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.stores import StoreError
from hagent_app.workspace.files import (
    AgentWorkspace,
    WorkspaceError,
    disk_size,
    safe_text,
)
from hagent_app.workspace.usage import report

_LOG = logging.getLogger(__name__)

# Outer UIDs. The probe uses the first one. Workspaces get the next ones.
# The range must not hold users of other processes on the host, because
# RLIMIT_NPROC counts every process of a UID (DOCS.md names the range).
UID_BASE = 200_000
UID_MAX = 299_999
# Set this environment variable to 1 to use the sandbox when the app does
# not run as root (development only): every workspace then shares the app
# user, and the chain sets no process limit.
SAME_UID_ENV = "HAGENT_SANDBOX_SAME_UID"
PROBE_DIR = "sandbox-probe"
# The parent of the scratch folders of rule scripts (design section 10.8).
SCRATCH_DIR = "sandbox-rules"
# The quota and the entry limit of one scratch folder. Rule scripts get
# their data on stdin and give their result on stdout; files are for
# temporary use only. /tmp (64 MiB) is also there.
SCRATCH_QUOTA_BYTES = 16 * 1024 * 1024
SCRATCH_MAX_ENTRIES = 100
# A failed removal of a scratch folder is tried again after this time.
SCRATCH_REMOVE_ATTEMPTS = 2
SCRATCH_RETRY_SECONDS = 0.5
# The timer of the component removes scratch folders older than this. It
# is longer than the longest wall time (600 s), so no running run loses
# its folder.
SCRATCH_MAX_AGE_SECONDS = 3600
# The deepest folder that the unlock walk reaches (development mode only).
_UNLOCK_DEPTH = 100
PROBE_TEXT = "hagent-sandbox-ok"
# The most entries in each list of changed files.
MAX_CHANGED = 200
# The most invocations whose run count the service keeps.
_MAX_COUNTED = 1000
_TEMP_PREFIX = ".hagent-tmp-"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# The largest file that one run can write (RLIMIT_FSIZE), also with free
# quota. With OPEN_FILES and the process limit it bounds the blocks of
# unlinked files between two checks of the disk guard.
_FILE_LIMIT = 64 * MIB
# The watch checks the free disk space at each tick, and walks the
# workspace at every WALK_EVERY-th tick.
WATCH_SECONDS = 0.1
WALK_EVERY = 5
# The least address space of one process: Python with numpy, pandas and
# scipy needs about 200 MiB.
MIN_PROCESS_MEMORY_MB = 256
# A run that waited longer than this for the UID lock gets a note.
WAIT_NOTE_SECONDS = 1.0


class SandboxBusyError(StoreError):
    """Another run of the same outer UID held the UID lock for the whole
    wait (``Sandbox.uid_lock``). ``code`` is ``sandbox_busy``."""

    def __init__(self, waited: float) -> None:
        super().__init__(
            "sandbox_busy",
            f"another run of this agent held the sandbox for {round(waited)} s, "
            "the wall time of this run, so this run did not start. The runs "
            "of one agent take turns. Try again when the other run ends.",
        )


@dataclass(slots=True)
class _UidLock:
    """The lock of one outer UID and the count of its holders and waiters."""

    lock: asyncio.Lock
    users: int = 0


class SandboxUnavailableError(ToolUnavailableError):
    """The sandbox does not work on this system. The message says why.

    The executor returns it to the model with the code ``unavailable``.
    """


@dataclass(frozen=True, slots=True)
class SandboxStatus:
    """The result of the start-up probe."""

    available: bool
    reason: str | None
    checked_at: str | None
    mode: str
    rootfs: str

    def to_data(self) -> dict[str, Any]:
        """The JSON form (``GET /api/sandbox``)."""
        return {
            "available": self.available,
            "reason": self.reason,
            "checked_at": self.checked_at,
            "mode": self.mode,
            "rootfs": self.rootfs,
        }


@dataclass(frozen=True, slots=True)
class EffectiveLimits:
    """The limits of one run, from the definition, the settings and defaults."""

    cpu_seconds: int
    wall_seconds: int
    memory_mb: int
    processes: int
    run_memory_mb: int
    output_kb: int
    runs_per_turn: int

    def to_data(self) -> dict[str, int]:
        """The JSON form."""
        return {
            "cpu_seconds": self.cpu_seconds,
            "wall_seconds": self.wall_seconds,
            "memory_mb": self.memory_mb,
            "processes": self.processes,
            "run_memory_mb": self.run_memory_mb,
            "output_kb": self.output_kb,
            "runs_per_turn": self.runs_per_turn,
        }


def effective_limits(
    definition: AgentDefinition, settings: Mapping[str, Any]
) -> EffectiveLimits:
    """The limits of a run for a definition.

    The ``sandbox_limits`` setting, or else the built-in default, is a
    ceiling. A definition value can only lower it. ``run_memory_mb`` is at
    least ``memory_mb``.

    The process limit no longer goes down until memory times processes
    fits in ``run_memory_mb`` (TASK-187): RLIMIT_NPROC counts threads, and
    the threads of a process share one address space. The launcher bounds
    the private memory of a run with ``run_memory_mb`` instead. The kernel
    still bounds the address space of a run with ``processes`` times
    ``memory_mb``; the low default of ``processes`` keeps that product
    finite.
    """
    own = definition.sandbox.model_dump()
    values: dict[str, int] = {}
    for name, default in DEFAULT_SANDBOX_LIMITS.items():
        ceiling = settings.get(name)
        if not isinstance(ceiling, int):
            ceiling = default
        value = own.get(name)
        values[name] = min(value, ceiling) if isinstance(value, int) else ceiling
    memory = max(values["memory_mb"], MIN_PROCESS_MEMORY_MB)
    values["memory_mb"] = memory
    values["run_memory_mb"] = max(values["run_memory_mb"], memory)
    values["processes"] = max(1, values["processes"])
    return EffectiveLimits(**values)


def note_values(
    limits: EffectiveLimits,
    result: RunResult,
    *,
    file_bytes: int,
    reserved_tasks: int = 0,
) -> NoteValues:
    """The values of the limit notes of one run."""
    return NoteValues(
        processes=limits.processes,
        memory_mb=limits.memory_mb,
        run_memory_mb=limits.run_memory_mb,
        cpu_seconds=limits.cpu_seconds,
        wall_seconds=limits.wall_seconds,
        output_kb=limits.output_kb,
        file_bytes=file_bytes,
        reserved_tasks=reserved_tasks,
        peak_tasks=result.peak_tasks,
        peak_rss_bytes=result.peak_rss_bytes,
    )


def limit_notes(result: RunResult, values: NoteValues) -> list[str]:
    """The limit notes of a run: the limit or the hint, and the output limit
    when the output was cut by another stop."""
    notes: list[str] = []
    note = limit_note(result.limit, result.limit_hint, values)
    if note is not None:
        notes.append(note)
    cut = result.stdout_bytes > len(result.stdout) or result.stderr_bytes > len(
        result.stderr
    )
    if cut and result.limit != "output":
        output = limit_note("output", None, values)
        if output is not None:
            notes.append(output)
    return notes


# ------------------------------------------------------------ file walks


@dataclass(frozen=True, slots=True)
class _Entry:
    kind: str
    size: int
    mtime_ns: int
    inode: int
    # The quota size (``disk_size``): blocks count too.
    quota: int = 0


def _kind(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


def _walk(root: Path) -> Iterator[tuple[str, int, str, os.stat_result]]:
    """Each entry below ``root``: path text, folder descriptor, raw name, lstat.

    It follows no symlink: each folder opens by name relative to its parent
    descriptor, with ``O_NOFOLLOW``. The folder descriptor is valid only
    during the step. The path text is safe UTF-8 (``safe_text``).
    """
    pending: list[tuple[str, int]] = [("", os.open(root, _DIR_FLAGS))]
    try:
        while pending:
            prefix, fd = pending.pop()
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        name = entry.name
                        try:
                            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        path = prefix + safe_text(name)
                        yield path, fd, name, info
                        if stat.S_ISDIR(info.st_mode):
                            try:
                                sub = os.open(
                                    name, _DIR_FLAGS | os.O_NONBLOCK, dir_fd=fd
                                )
                            except OSError:
                                continue
                            pending.append((path + "/", sub))
            finally:
                os.close(fd)
    finally:
        for _, fd in pending:
            os.close(fd)


def snapshot(
    root: Path, limit: int, skip: tuple[str, ...] = ()
) -> tuple[dict[str, _Entry], bool]:
    """The entries of the workspace with type, size and time, at most ``limit``.

    The second value is False if the walk stopped at the limit. Sandbox
    code can make many empty files, so no walk is unbounded.

    ``skip`` names top-level folders that the walk leaves out with each
    entry below them (the brain folder of a code agent, TASK-87).
    """
    entries: dict[str, _Entry] = {}
    skipped = tuple(f"{name}/" for name in skip)
    # Every entry counts, also a name with the prefix of the app temporary
    # files: sandbox code can choose that name too.
    for path, _, _, info in _walk(root):
        if skip and (path in skip or path.startswith(skipped)):
            continue
        if len(entries) >= limit:
            return entries, False
        kind = _kind(info.st_mode)
        entries[path] = _Entry(
            kind,
            info.st_size if kind == "file" else 0,
            info.st_mtime_ns,
            info.st_ino,
            # Every kind counts: folders keep their blocks (review-36b).
            disk_size(info),
        )
    return entries, True


def usage(root: Path, limit: int, skip: tuple[str, ...] = ()) -> tuple[int, int]:
    """The quota size of the workspace and the count of entries.

    The size counts every entry and the workspace folder itself
    (``disk_size``). The walk stops after ``limit`` + 1 entries.

    ``skip`` names top-level folders of the app that do not count, with
    each entry below them: the brain folder of a code agent (TASK-66.18).
    Such a folder counts as usual when it is not a folder of root (as
    root): only the app can make it.
    """
    size = root_size(root)
    count = 0
    skipped: list[str] = []
    as_root = os.geteuid() == 0
    for path, _, _, info in _walk(root):
        if skip:
            if (
                path in skip
                and stat.S_ISDIR(info.st_mode)
                and (not as_root or info.st_uid == 0)
            ):
                skipped.append(path + "/")
                continue
            if skipped and path.startswith(tuple(skipped)):
                continue
        count += 1
        size += disk_size(info)
        if count > limit:
            break
    return size, count


def tasks_of(uid: int) -> int:
    """The count of tasks (processes and threads) of the real UID ``uid``.

    RLIMIT_NPROC counts these tasks. It reads ``/proc``; a process that
    ends during the walk does not count. Without ``/proc`` it returns 0.
    """
    count = 0
    try:
        names = [p.name for p in Path("/proc").iterdir()]
    except OSError:
        return 0
    for name in names:
        if not name.isdigit():
            continue
        try:
            with Path(f"/proc/{name}/status").open("rb") as handle:
                text = handle.read(4096)
        except OSError:
            continue
        real: int | None = None
        threads = 0
        for line in text.splitlines():
            if line.startswith(b"Uid:"):
                real = int(line.split()[1])
            elif line.startswith(b"Threads:"):
                threads = int(line.split()[1])
        if real == uid:
            count += max(threads, 1)
    return count


def root_size(root: Path) -> int:
    """The quota size of the workspace folder itself."""
    return disk_size(os.lstat(root))


def free_disk(path: Path) -> int:
    """The free bytes of the file system of ``path`` for unprivileged users."""
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def give_to(root: Path, uid: int) -> None:
    """Give the workspace and every entry in it to ``uid``. Follow no symlink.

    The app writes files as root with mode 0600. The sandbox user must own
    them to read them. The root folder gets mode 0700. Each file and folder
    loses its setuid, setgid and sticky bits and its group and other bits
    (review-36 N6); the app never runs a workspace file, but a file at rest
    then gives nothing to another user.
    """
    root_fd = os.open(root, _DIR_FLAGS)
    try:
        os.fchown(root_fd, uid, uid)
        os.fchmod(root_fd, 0o700)
    finally:
        os.close(root_fd)
    for _, dir_fd, name, info in _walk(root):
        with contextlib.suppress(FileNotFoundError):
            if info.st_uid != uid or info.st_gid != uid:
                os.chown(name, uid, uid, dir_fd=dir_fd, follow_symlinks=False)
            mode = stat.S_IMODE(info.st_mode)
            if not stat.S_ISLNK(info.st_mode) and mode & ~0o700:
                # Not a symlink, and no sandbox code runs now: the entry
                # cannot change between the stat and the chmod.
                os.chmod(name, mode & 0o700, dir_fd=dir_fd)


def allow_search(start: Path, stop: Path) -> None:
    """Add the search bit for others to each folder from ``start`` to ``stop``.

    bwrap runs as the workspace UID and must reach the workspace folder by
    its path. The bit lets a process pass through a folder; it does not
    let it list the folder. The sandbox itself sees none of these folders.
    """
    folder = start
    while True:
        info = os.lstat(folder)
        if not stat.S_ISDIR(info.st_mode):
            msg = f"{folder} is not a folder"
            raise OSError(msg)
        if not info.st_mode & stat.S_IXOTH:
            folder.chmod(stat.S_IMODE(info.st_mode) | stat.S_IXOTH)
        if folder == stop or stop not in folder.parents:
            return
        folder = folder.parent


def changes(
    before: Mapping[str, _Entry],
    after: Mapping[str, _Entry],
    *,
    complete: bool = True,
) -> dict[str, Any]:
    """The created, modified and deleted entries, at most ``MAX_CHANGED`` each."""
    created = sorted(p for p in after if p not in before)
    deleted = sorted(p for p in before if p not in after) if complete else []
    modified = sorted(
        p
        for p in after
        if p in before and after[p] != before[p] and after[p].kind != "dir"
    )

    def items(paths: list[str], source: Mapping[str, _Entry]) -> list[dict[str, Any]]:
        return [
            {
                "path": p,
                "kind": source[p].kind,
                "size": source[p].size if source[p].kind == "file" else 0,
            }
            for p in paths[:MAX_CHANGED]
        ]

    return {
        "created": items(created, after),
        "modified": items(modified, after),
        "deleted": [{"path": p, "kind": before[p].kind} for p in deleted[:MAX_CHANGED]],
        "truncated": not complete
        or max(len(created), len(modified), len(deleted)) > MAX_CHANGED,
    }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _unlock(parent: Path, name: str) -> None:
    """Give the owner rwx on ``name`` and on each folder below it.

    Only for the development mode without root, where the app and the
    sandbox code share one UID: a folder with mode 0 then blocks the
    removal. It opens each folder with ``O_NOFOLLOW`` and stops at a depth
    bound, because sandbox code can make deep trees.
    """
    try:
        fd = os.open(parent, _DIR_FLAGS)
    except OSError:
        return
    try:
        _unlock_entry(fd, name, 0)
    finally:
        os.close(fd)


def _unlock_entry(dir_fd: int, name: str, depth: int) -> None:
    if depth > _UNLOCK_DEPTH:
        return
    # O_PATH with O_DIRECTORY and O_NOFOLLOW pins the folder itself (a
    # symlink gives ENOTDIR) and needs no read permission. The chmod and the
    # second open go through the descriptor, so a swap after the check
    # cannot redirect them (review-38 NEW-1).
    try:
        pin = os.open(
            name,
            os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=dir_fd,
        )
    except OSError:
        return
    try:
        here = f"/proc/self/fd/{pin}"
        info = os.fstat(pin)
        os.chmod(here, stat.S_IMODE(info.st_mode) | 0o700)  # noqa: PTH101 - a /proc fd path
        sub = os.open(here, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return
    finally:
        os.close(pin)
    try:
        for entry in os.listdir(sub):  # noqa: PTH208 - a descriptor
            _unlock_entry(sub, entry, depth + 1)
    finally:
        os.close(sub)


def _remove_entry(parent: Path, name: str) -> bool:
    """Remove ``name`` in ``parent``. Follow no symlink. Return True if done.

    ``shutil.rmtree`` with ``dir_fd`` works on descriptors and follows no
    symlink. An error leaves the entry and returns False.
    """
    try:
        parent_fd = os.open(parent, _DIR_FLAGS)
    except OSError:
        return False
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(name, dir_fd=parent_fd)
        else:
            os.unlink(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return False
    except OSError as err:
        _LOG.warning("cannot remove %s/%s: %s", parent, name, err)
        return False
    finally:
        os.close(parent_fd)
    return True


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


# ------------------------------------------------------------ UID store


class SandboxUids:
    """The outer UID of each agent workspace (table ``sandbox_uids``)."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._lock = asyncio.Lock()

    async def uid_for(self, agent_id: str) -> int:
        """The UID of the agent. Give it the next free UID on first use."""
        async with self._lock:
            return await self._db.run(lambda conn: self._uid_sync(conn, agent_id))

    @staticmethod
    def _uid_sync(conn: Any, agent_id: str) -> int:
        row = conn.execute(
            "SELECT uid FROM sandbox_uids WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is not None:
            return int(row[0])
        top = conn.execute("SELECT MAX(uid) FROM sandbox_uids").fetchone()[0]
        uid = max(int(top) if top is not None else UID_BASE, UID_BASE) + 1
        if uid > UID_MAX:
            msg = "no sandbox user ID is free"
            raise SandboxUnavailableError(msg)
        conn.execute(
            "INSERT INTO sandbox_uids (agent_id, uid, created_at) VALUES (?, ?, ?)",
            (agent_id, uid, _now()),
        )
        return uid


# ------------------------------------------------------------ service


class UidSource(Protocol):
    """Gives the outer UID of an agent workspace (``SandboxUids``)."""

    async def uid_for(self, agent_id: str) -> int:
        """The outer UID of the agent."""
        ...


class Sandbox:
    """Runs agent code in the sandbox, with limits and the workspace quota."""

    def __init__(  # noqa: PLR0913 - one argument for each part of the service
        self,
        uids: UidSource | None,
        data_dir: Path,
        runtime: Runtime | None = None,
        *,
        min_free_disk_mb: Callable[[], int | None] | None = None,
        allow_same_uid: bool | None = None,
        memory_guard: HostMemoryGuard | None = None,
    ) -> None:
        self._uids = uids
        # The host memory guard (TASK-189). It guards the workspace runs,
        # the commands in a working tree and the one-off workers, not the
        # scratch runs (rule scripts and environment checks) and not the
        # probe.
        self.memory_guard = memory_guard
        self._data_dir = data_dir
        self.runtime = runtime or Runtime()
        self._min_free_disk_mb = min_free_disk_mb
        if allow_same_uid is None:
            allow_same_uid = os.environ.get(SAME_UID_ENV) == "1"
        self._allow_same_uid = allow_same_uid
        self._status = SandboxStatus(
            False,
            "the probe has not run yet",
            None,
            self._mode(),
            str(self.runtime.rootfs),
        )
        self._runs: OrderedDict[str, int] = OrderedDict()
        self._uid_locks: dict[str, _UidLock] = {}

    def _mode(self) -> str:
        return "isolated_uid" if self.runtime.as_root else "same_uid"

    @property
    def status(self) -> SandboxStatus:
        """The result of the last probe."""
        return self._status

    def min_free_disk_bytes(self) -> int:
        """The ``sandbox_min_free_disk_mb`` setting in bytes."""
        value = self._min_free_disk_mb() if self._min_free_disk_mb else None
        if value is None:
            value = DEFAULT_SANDBOX_MIN_FREE_DISK_MB
        return value * MIB

    def require_available(self) -> None:
        """Raise ``SandboxUnavailableError`` with the probe reason."""
        if not self._status.available:
            reason = self._status.reason or "unknown reason"
            msg = f"the sandbox does not work on this system: {reason}"
            raise SandboxUnavailableError(msg)

    # ------------------------------------------------------------ probe

    def _preflight(self) -> str | None:
        """Why the sandbox cannot work, before a run, or ``None``."""
        if platform.system() != "Linux":
            return "the sandbox needs Linux"
        if not self.runtime.as_root and not self._allow_same_uid:
            return (
                "the app does not run as root, so each workspace cannot have "
                f"its own user; set {SAME_UID_ENV}=1 only for development"
            )
        if not self.runtime.rootfs.is_dir():
            return f"the sandbox root file system {self.runtime.rootfs} is missing"
        names = ["bwrap", "prlimit", "choom", "nice", "chrt"]
        if self.runtime.as_root:
            names.append("setpriv")
        if self.runtime.new_keyring:
            names.append("keyctl")
        for name in names:
            if shutil.which(name, path=self.runtime.chain_path) is None:
                return f"the program {name} is missing"
        return None

    async def probe(self) -> SandboxStatus:
        """Run one tiny command in the sandbox. Store and return the status."""
        reason = self._preflight()
        if reason is None:
            reason = await self._probe_run()
        self._status = SandboxStatus(
            reason is None, reason, _now(), self._mode(), str(self.runtime.rootfs)
        )
        if reason is None:
            _LOG.info("the code sandbox works (%s)", self._mode())
        else:
            _LOG.warning("the code sandbox is not available: %s", reason)
        return self._status

    async def _probe_run(self) -> str | None:
        folder = self._data_dir / PROBE_DIR
        try:
            await asyncio.to_thread(self._prepare_probe, folder)
            result = await run(
                self.runtime,
                Limits(cpu_seconds=5, wall_seconds=15, output_bytes=4096),
                workspace=folder,
                outer_uid=UID_BASE,
                language="bash",
                code=f"echo {PROBE_TEXT}",
            )
        except (OSError, SandboxStartError, SeccompUnavailableError) as err:
            return str(err)
        if result.exit_code != 0 or PROBE_TEXT not in _text(result.stdout):
            detail = _text(result.stderr).strip().splitlines()
            last = detail[-1] if detail else f"exit code {result.exit_code}"
            return f"bwrap failed: {last[:300]}"
        return None

    def _prepare_probe(self, folder: Path) -> None:
        with contextlib.suppress(FileExistsError):
            folder.mkdir(mode=0o700, parents=True)
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            msg = f"{folder} is not a folder"
            raise OSError(msg)
        if self.runtime.as_root:
            allow_search(folder.parent, self._data_dir)
            give_to(folder, UID_BASE)

    # ------------------------------------------------------------ runs

    def runs_in(self, invocation_id: str | None) -> int:
        """The count of runs of an invocation so far.

        Calls without an invocation ID share one count, so the limit always
        applies. Every turn path sets an ID.
        """
        return self._runs.get(invocation_id or "", 0)

    def count_run(self, invocation_id: str | None) -> None:
        """Count one run of the invocation that ``run`` does not make, for
        example a test run of a code agent (``code/test_runs.py``)."""
        self._count(invocation_id)

    def _count(self, invocation_id: str | None) -> None:
        key = invocation_id or ""
        self._runs[key] = self._runs.get(key, 0) + 1
        self._runs.move_to_end(key)
        while len(self._runs) > _MAX_COUNTED:
            self._runs.popitem(last=False)

    async def run(
        self,
        workspace: AgentWorkspace,
        limits: EffectiveLimits,
        language: Language,
        code: str,
        *,
        invocation_id: str | None = None,
    ) -> dict[str, Any]:
        """Run code in the workspace of an agent. Return the tool result.

        The run counts as a run of the invocation (``runs_per_turn``). A
        code agent has no agent workspace (``workspace_of`` refuses it), so
        no workspace run shares the outer UID of a live worker.
        """
        self.require_available()
        self._count(invocation_id)
        return await self._run(workspace, limits, language, code, guarded=True)

    async def _run(  # noqa: PLR0913 - one argument for each launch part
        self,
        workspace: AgentWorkspace,
        limits: EffectiveLimits,
        language: Language,
        code: str,
        stdin: bytes | None = None,
        *,
        ro_binds: tuple[tuple[Path, str], ...] = (),
        interpreter: str | None = None,
        uid_key: str | None = None,
        fill: Callable[[Path], None] | None = None,
        workspace_mount: str = WORKSPACE_MOUNT,
        extra_env: Mapping[str, str] | None = None,
        inherit_fds: tuple[int, ...] = (),
        guarded: bool = False,
    ) -> dict[str, Any]:
        """One run in ``workspace``. The callers check and count it.

        ``uid_key`` names the ``sandbox_uids`` key of the outer UID. The
        default is the agent of the workspace.

        ``stdin`` goes to the standard input of the code. ``ro_binds``,
        ``interpreter``, ``workspace_mount`` and ``extra_env`` go to the
        launcher (``launcher.run``). ``fill`` writes the first files of the
        folder in a thread, before the walk and before the folder goes to the
        outer UID. The run holds the UID lock of its outer UID
        (``uid_lock``).
        """
        key = uid_key or workspace.agent_id
        async with self.uid_lock(key, limits.wall_seconds) as waited:
            data = await self._run_locked(
                workspace,
                limits,
                language,
                code,
                stdin,
                ro_binds=ro_binds,
                interpreter=interpreter,
                uid_key=uid_key,
                fill=fill,
                workspace_mount=workspace_mount,
                extra_env=extra_env,
                inherit_fds=inherit_fds,
                guarded=guarded,
            )
        if waited > WAIT_NOTE_SECONDS:
            data["notes"].append(wait_note(waited))
        return data

    async def _run_locked(  # noqa: PLR0913, PLR0915 - one linear run sequence
        self,
        workspace: AgentWorkspace,
        limits: EffectiveLimits,
        language: Language,
        code: str,
        stdin: bytes | None = None,
        *,
        ro_binds: tuple[tuple[Path, str], ...] = (),
        interpreter: str | None = None,
        uid_key: str | None = None,
        fill: Callable[[Path], None] | None = None,
        workspace_mount: str = WORKSPACE_MOUNT,
        extra_env: Mapping[str, str] | None = None,
        inherit_fds: tuple[int, ...] = (),
        guarded: bool = False,
    ) -> dict[str, Any]:
        """``_run`` under the UID lock."""
        root = workspace.root
        async with workspace.lock:
            workspace.workspace  # noqa: B018 - creates the folder
            if fill is not None:
                await asyncio.to_thread(fill, root)
            uid = UID_BASE
            if self.runtime.as_root:
                if self._uids is None:
                    msg = "the sandbox user IDs are not available"
                    raise SandboxUnavailableError(msg)
                uid = await self._uids.uid_for(uid_key or workspace.agent_id)
            max_entries = workspace.max_entries
            before, complete, start_evicted = await self._evict_before(workspace)
            if not complete or len(before) > max_entries:
                raise WorkspaceError(
                    "workspace_entries",
                    f"the workspace holds more than {max_entries} files and "
                    "folders, so the sandbox cannot start. Delete files with "
                    "workspace.delete.",
                )
            used = sum(e.quota for e in before.values()) + root_size(root)
            free = workspace.quota_bytes - used
            if free <= 0:
                return self._over_quota(workspace, used)
            min_free = self.min_free_disk_bytes()
            disk = await asyncio.to_thread(free_disk, root)
            if disk < min_free:
                raise WorkspaceError(
                    "disk_space",
                    f"the data folder has {disk // MIB} MiB free; the sandbox "
                    f"needs at least {min_free // MIB} MiB free to start",
                )
            if self.runtime.as_root:
                owner = (await asyncio.to_thread(os.lstat, root)).st_uid
                if UID_BASE <= owner <= UID_MAX and owner != uid:
                    _LOG.warning(
                        "the workspace of agent %s belonged to sandbox user %d; "
                        "it now belongs to %d",
                        workspace.agent_id,
                        owner,
                        uid,
                    )
                # The walk above bounds this walk: no sandbox code runs now.
                await asyncio.to_thread(allow_search, root.parent, self._data_dir)
                await asyncio.to_thread(give_to, root, uid)
            launch = Limits(
                cpu_seconds=limits.cpu_seconds,
                wall_seconds=float(limits.wall_seconds),
                memory_bytes=limits.memory_mb * MIB,
                processes=limits.processes,
                file_bytes=min(free, _FILE_LIMIT),
                output_bytes=limits.output_kb * 1024,
            )

            ticks = 0

            async def watch() -> LimitName | None:
                # statvfs is cheap: every tick (0.1 s). The walk costs more:
                # every fifth tick (0.5 s).
                nonlocal ticks
                ticks += 1
                if free_disk(root) < min_free:
                    return "disk_space"
                if ticks % WALK_EVERY:
                    return None
                total, count = await asyncio.to_thread(usage, root, max_entries)
                if count > max_entries:
                    return "workspace_entries"
                return "workspace_quota" if total > workspace.quota_bytes else None

            result = await run(
                self.runtime,
                launch,
                workspace=root,
                outer_uid=uid,
                language=language,
                code=code,
                watch=watch,
                watch_seconds=WATCH_SECONDS,
                stdin=stdin,
                ro_binds=ro_binds,
                interpreter=interpreter,
                workspace_mount=workspace_mount,
                extra_env=extra_env,
                inherit_fds=inherit_fds,
                run_memory_bytes=limits.run_memory_mb * MIB,
                guard=self.memory_guard if guarded else None,
            )
            after, complete = await asyncio.to_thread(
                snapshot, root, 2 * max_entries + 1
            )
            final, final_complete, evicted = await self._evict_after(
                workspace, before, after, complete=complete, limit=result.limit
            )
            evicted = start_evicted + evicted
            if self.runtime.as_root and final_complete:
                # Clear the mode bits that the code set (bounded walk).
                await asyncio.to_thread(give_to, root, uid)
        workspace.changed()
        values = note_values(limits, result, file_bytes=launch.file_bytes)
        data = self._result(
            workspace, result, before, final, complete=final_complete, values=values
        )
        # The changes of the run itself, before the eviction.
        data["changed"] = changes(before, after, complete=complete)
        if evicted:
            data.update(report(evicted))
            data["notes"].append(
                f"a workspace limit was passed, so the app evicted "
                f"{len(evicted)} least recently used files (listed in "
                "'evicted'). After a run that the quota watch stopped, the "
                "files of that run go first; else they go last."
            )
        return data

    async def _evict_before(
        self, workspace: AgentWorkspace
    ) -> tuple[dict[str, _Entry], bool, list[str]]:
        """The entries before a run. Evict first if the workspace is over a
        limit already, for example after a person lowered the quota.

        The caller holds the workspace lock. Return the entries, whether
        the walk finished, and the evicted paths.
        """
        root = workspace.root
        limit = workspace.max_entries + 1
        before, complete = await asyncio.to_thread(snapshot, root, limit)
        used = sum(e.quota for e in before.values()) + root_size(root)
        over = used >= workspace.quota_bytes
        too_many = not complete or len(before) > workspace.max_entries
        if workspace.eviction != "lru" or not (over or too_many):
            return before, complete, []
        # A run needs at least one free byte to start.
        evicted = await workspace.evict_after_run((), need_bytes=1)
        if not evicted:
            return before, complete, []
        before, complete = await asyncio.to_thread(snapshot, root, limit)
        return before, complete, evicted

    async def _evict_after(
        self,
        workspace: AgentWorkspace,
        before: Mapping[str, _Entry],
        after: dict[str, _Entry],
        *,
        complete: bool,
        limit: str | None = None,
    ) -> tuple[dict[str, _Entry], bool, list[str]]:
        """Bring the workspace back under its limits after a run (task-50).

        The caller holds the workspace lock. First, the run's new and
        changed files get a use record of now: sandbox code can give fresh
        files old times (``tar -x``, ``cp -p``). Then, if the workspace is
        over a limit, the app evicts files. The run's files go last, or
        first when the quota watch stopped the run (``limit``), so that one
        runaway run cannot empty the workspace. Return the entries after
        the eviction, whether that walk finished, and the evicted paths.
        """
        root = workspace.root
        late = {
            path
            for path, entry in after.items()
            if entry.kind == "file"
            and (
                (old := before.get(path)) is None
                or (old.mtime_ns, old.size, old.inode)
                != (entry.mtime_ns, entry.size, entry.inode)
            )
        }
        await workspace.note_run_files(late)
        used = sum(e.quota for e in after.values()) + root_size(root)
        over = used > workspace.quota_bytes
        too_many = not complete or len(after) > workspace.max_entries
        if workspace.eviction != "lru" or not (over or too_many):
            return after, complete, []
        runaway = limit in {"workspace_quota", "workspace_entries"}
        evicted = await workspace.evict_after_run(late, runaway=runaway)
        if not evicted:
            return after, complete, []
        final, final_complete = await asyncio.to_thread(
            snapshot, root, 2 * workspace.max_entries + 1
        )
        return final, final_complete, evicted

    # ------------------------------------------------------------ scratch

    @property
    def scratch_root(self) -> Path:
        """The parent folder of the scratch folders."""
        return self._data_dir / SCRATCH_DIR

    def clear_scratch(self, older_than: float | None = None) -> int:
        """Remove left-over scratch folders. Return the count.

        Without ``older_than``, remove every folder: call it at start, before
        any scratch run. With it, remove only folders whose last change is
        more than ``older_than`` seconds ago. The component does that on a
        timer, for folders that a run could not remove.
        """
        root = self.scratch_root
        try:
            names = os.listdir(root)  # noqa: PTH208 - names only
        except FileNotFoundError:
            return 0
        now = time.time()
        count = 0
        for name in names:
            if older_than is not None:
                try:
                    info = os.lstat(root / name)
                except FileNotFoundError:
                    continue
                if now - info.st_mtime < older_than:
                    continue
            if self._remove(root, name):
                count += 1
        return count

    def _remove(self, parent: Path, name: str) -> bool:
        """Remove a scratch folder. Follow no symlink.

        Without root (development), sandbox code can remove the owner bits
        of a folder, so the removal fails. Then the app gives the owner
        bits back and tries again. As root the removal never needs that.
        """
        if _remove_entry(parent, name):
            return True
        if self.runtime.as_root or not (parent / name).exists():
            return False
        _unlock(parent, name)
        return _remove_entry(parent, name)

    @contextlib.asynccontextmanager
    async def uid_lock(
        self, key: str, max_wait: float | None = None
    ) -> AsyncIterator[float]:
        """Hold the lock of the outer UID of the ``sandbox_uids`` key ``key``.
        Yield the seconds that the caller waited for it.

        RLIMIT_NPROC counts every task of a UID. So two runs of one UID at
        the same time would share one process limit, and one run could
        starve the other (TASK-187). With the lock, the one-off runs of one
        UID take turns. The live worker of a code agent is not a one-off
        run: a command reserves room for it (``run_in_tree``).

        The callers give their wall time as ``max_wait``. So a run waits at
        most one wall time for the lock, and a queue of runs cannot hold a
        call for many wall times. After ``max_wait`` the lock raises
        ``SandboxBusyError``. The lock of a key goes away when no caller
        holds it or waits for it.
        """
        entry = self._uid_locks.get(key)
        if entry is None:
            entry = self._uid_locks[key] = _UidLock(asyncio.Lock())
        entry.users += 1
        started = time.monotonic()
        try:
            try:
                async with asyncio.timeout(max_wait):
                    await entry.lock.acquire()
            except TimeoutError as err:
                raise SandboxBusyError(time.monotonic() - started) from err
            try:
                yield time.monotonic() - started
            finally:
                entry.lock.release()
        finally:
            entry.users -= 1
            if entry.users == 0 and self._uid_locks.get(key) is entry:
                del self._uid_locks[key]

    async def run_scratch(  # noqa: PLR0913 - one argument for each launch part
        self,
        agent_id: str,
        limits: EffectiveLimits,
        language: Language,
        code: str,
        *,
        stdin: bytes | None = None,
        ro_binds: tuple[tuple[Path, str], ...] = (),
        interpreter: str | None = None,
        uid_key: str | None = None,
        fill: Callable[[Path], None] | None = None,
        quota_bytes: int = SCRATCH_QUOTA_BYTES,
        max_entries: int = SCRATCH_MAX_ENTRIES,
        workspace_mount: str = WORKSPACE_MOUNT,
        extra_env: Mapping[str, str] | None = None,
        inherit_fds: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        """Run code in a new empty folder that belongs to the agent's UID.

        ``fill`` writes files into the new folder before the run, with the
        limits ``quota_bytes`` and ``max_entries`` (a test run of a code
        agent copies its tree, design-code-first 9.5). ``workspace_mount``
        is the sandbox path of the folder, and ``extra_env`` holds more
        variables for the code. The code inherits the descriptors
        ``inherit_fds`` (the control socket of a command of a code turn).

        ``uid_key`` names another outer UID (a key of ``sandbox_uids``) in
        place of the UID of the agent. The import check and the rule runs use
        it: RLIMIT_NPROC counts each task of a UID, so a run on the UID of the
        agent would share the process limit of its worker and of its
        workspace runs (design-code-first 9.5, TASK-187).

        ``ro_binds`` and ``interpreter`` are opt-in parts of the launch
        (``launcher.run``). The import check of an agent environment uses
        them (design-code-first 8.3).

        The agent workspace is not visible. The run holds the UID lock of
        its outer UID, not the lock of the agent workspace, and does not
        count as a run of the invocation. The
        folder goes away after the run, also when the run fails. Every
        other part of a run (UID, limits, quota watch, disk guard) is the
        same as in ``run``.
        """
        self.require_available()
        root = self.scratch_root
        folder = root / f"{agent_id}-{uuid.uuid4().hex}"
        workspace = AgentWorkspace(
            agent_id,
            folder,
            quota_bytes,
            asyncio.Lock(),
            max_entries=max_entries,
            # A scratch folder is new and goes away after the run.
            eviction="off",
        )
        try:
            return await self._run(
                workspace,
                limits,
                language,
                code,
                stdin,
                ro_binds=ro_binds,
                interpreter=interpreter,
                uid_key=uid_key or agent_id,
                fill=fill,
                workspace_mount=workspace_mount,
                extra_env=extra_env,
                inherit_fds=inherit_fds,
            )
        finally:
            # Shielded: a cancelled run still removes its folder.
            await asyncio.shield(self._remove_scratch(folder))

    async def run_in_tree(  # noqa: PLR0913 - one argument for each launch part
        self,
        agent_id: str,
        tree: Path,
        limits: EffectiveLimits,
        code: str,
        *,
        quota_bytes: int,
        max_entries: int,
        app_folders: tuple[str, ...] = (),
        stdin: bytes | None = None,
        ro_binds: tuple[tuple[Path, str], ...] = (),
        workspace_mount: str = WORKSPACE_MOUNT,
        extra_env: Mapping[str, str] | None = None,
        inherit_fds: tuple[int, ...] = (),
        reserve_tasks: int = 0,
    ) -> dict[str, Any]:
        """Run bash ``code`` in place on the working tree of a code agent
        (design-code-first 9.5, TASK-87). Return the run result.

        - The tree is the writable bind at ``workspace_mount``. Each folder
          of ``app_folders`` (the brain folder) gets a read-only bind over
          it. The caller makes sure that each one is a real folder of the
          app. A missing one is left out.
        - The run has the outer UID of the worker of the agent, as the
          worker has the same tree. RLIMIT_NPROC counts each task of that
          UID, also the threads of a live worker. So the process limit of
          the run is its own limit plus room for the other tasks of the UID:
          ``reserve_tasks`` (the full allowance of the worker), or else the
          tasks at the start. The worker guard stops a worker above its own
          allowance, so the command gets its own processes also when the
          worker grows, and the total of the UID stays at most the two
          allowances (TASK-187).
        - The app never changes the owner or the mode of a tree file here:
          the live worker can write the tree at the same time.
        - The tree quota (``quota_bytes``, ``max_entries``, the brain folder
          left out, as for the worker) and the free disk space apply before
          and during the run. Nothing is evicted.
        - One run at a time for each outer UID (``uid_lock``). The run waits
          at most its wall time for the lock (``SandboxBusyError``). The run
          does not count as a run of the invocation: the caller counts it.

        The result has ``changed``: the entries that the run created,
        modified and deleted, from a bounded walk without the brain folder.
        """
        self.require_available()
        async with self.uid_lock(agent_id, limits.wall_seconds) as waited:
            uid = UID_BASE
            if self.runtime.as_root:
                if self._uids is None:
                    msg = "the sandbox user IDs are not available"
                    raise SandboxUnavailableError(msg)
                uid = await self._uids.uid_for(agent_id)
            binds: list[tuple[Path, str]] = []
            for name in app_folders:
                folder = tree / name
                if await asyncio.to_thread(folder.is_dir):
                    check_workspace(folder)
                    binds.append((folder, f"{workspace_mount}/{name}"))
            free = await self._tree_room(tree, quota_bytes, max_entries, app_folders)
            min_free = self.min_free_disk_bytes()
            shared = 0
            if self.runtime.as_root:
                # The worker guard keeps the live worker within its own
                # allowance (``reserve_tasks``), so the room is exact. With
                # no reservation, the room is the tasks at the start.
                shared = reserve_tasks or await asyncio.to_thread(tasks_of, uid)
            launch = Limits(
                cpu_seconds=limits.cpu_seconds,
                wall_seconds=float(limits.wall_seconds),
                memory_bytes=limits.memory_mb * MIB,
                processes=limits.processes + shared,
                file_bytes=min(free, _FILE_LIMIT),
                output_bytes=limits.output_kb * 1024,
            )
            walk = 2 * max_entries + 1
            before, _ = await asyncio.to_thread(snapshot, tree, walk, app_folders)
            ticks = 0

            async def watch() -> LimitName | None:
                nonlocal ticks
                ticks += 1
                if free_disk(tree) < min_free:
                    return "disk_space"
                if ticks % WALK_EVERY:
                    return None
                total, found = await asyncio.to_thread(
                    usage, tree, max_entries, app_folders
                )
                if found > max_entries:
                    return "workspace_entries"
                return "workspace_quota" if total > quota_bytes else None

            result = await run(
                self.runtime,
                launch,
                workspace=tree,
                outer_uid=uid,
                language="bash",
                code=code,
                watch=watch,
                watch_seconds=WATCH_SECONDS,
                stdin=stdin,
                ro_binds=ro_binds,
                workspace_mount=workspace_mount,
                extra_env=extra_env,
                inherit_fds=inherit_fds,
                file_binds=tuple(binds),
                run_memory_bytes=limits.run_memory_mb * MIB,
                guard=self.memory_guard,
            )
            after, complete = await asyncio.to_thread(snapshot, tree, walk, app_folders)
            used, count = await asyncio.to_thread(usage, tree, max_entries, app_folders)
        data = self._tree_result(
            result,
            changes(before, after, complete=complete),
            used=used,
            count=count,
            quota_bytes=quota_bytes,
            max_entries=max_entries,
        )
        data["notes"].extend(
            limit_notes(
                result,
                note_values(
                    limits, result, file_bytes=launch.file_bytes, reserved_tasks=shared
                ),
            )
        )
        if waited > WAIT_NOTE_SECONDS:
            data["notes"].append(wait_note(waited))
        return data

    async def _tree_room(
        self,
        tree: Path,
        quota_bytes: int,
        max_entries: int,
        app_folders: tuple[str, ...],
    ) -> int:
        """The free quota of the working tree before a command. Raise
        ``WorkspaceError`` when the tree or the disk has no room."""
        used, count = await asyncio.to_thread(usage, tree, max_entries, app_folders)
        if count > max_entries:
            raise WorkspaceError(
                "workspace_entries",
                f"the working tree holds more than {max_entries} files and "
                "folders, so the command cannot start. Remove files first.",
            )
        free = quota_bytes - used
        if free <= 0:
            raise WorkspaceError(
                "workspace_quota",
                f"the working tree uses {used} of {quota_bytes} bytes, so "
                "the command cannot start. Remove files first.",
            )
        min_free = self.min_free_disk_bytes()
        disk = await asyncio.to_thread(free_disk, tree)
        if disk < min_free:
            raise WorkspaceError(
                "disk_space",
                f"the data folder has {disk // MIB} MiB free; the sandbox "
                f"needs at least {min_free // MIB} MiB free to start",
            )
        return free

    @staticmethod
    def _tree_result(  # noqa: PLR0913 - one argument for each part of the result
        result: RunResult,
        changed: dict[str, Any],
        *,
        used: int,
        count: int,
        quota_bytes: int,
        max_entries: int,
    ) -> dict[str, Any]:
        """The result of a command in the working tree (``run_in_tree``)."""
        notes = list(result.notes)
        limit = result.limit
        if limit is None and count > max_entries:
            limit = "workspace_entries"
        if limit is None and used > quota_bytes:
            limit = "workspace_quota"
        if count > max_entries:
            notes.append(
                f"the working tree holds more than {max_entries} files and "
                "folders. Commands and file writes fail until you remove files."
            )
        if used > quota_bytes:
            notes.append(
                f"the working tree uses {used} of {quota_bytes} bytes. Commands "
                "and file writes fail until you remove files."
            )
        if limit == "disk_space":
            notes.append(
                "the data folder ran low on free space, so the command stopped."
            )
        return {
            "exit_code": result.exit_code,
            "stdout": _text(result.stdout),
            "stderr": _text(result.stderr),
            "stdout_bytes": result.stdout_bytes,
            "stderr_bytes": result.stderr_bytes,
            "stdout_truncated": result.stdout_bytes > len(result.stdout),
            "stderr_truncated": result.stderr_bytes > len(result.stderr),
            "seconds": round(result.seconds, 3),
            "limit": limit,
            "limit_hint": result.limit_hint,
            "changed": changed,
            "used_bytes": used,
            "quota_bytes": quota_bytes,
            "notes": notes,
        }

    async def uid_of(self, key: str) -> int:
        """The outer UID of the ``sandbox_uids`` key ``key`` (as root), else
        ``UID_BASE``. The one-off workers of code agents use the key
        ``<agent ID>/test`` (design-code-first 9.5)."""
        if not self.runtime.as_root:
            return UID_BASE
        if self._uids is None:
            msg = "the sandbox user IDs are not available"
            raise SandboxUnavailableError(msg)
        return await self._uids.uid_for(key)

    async def remove_scratch(self, folder: Path) -> None:
        """Remove a scratch folder below ``scratch_root`` that a caller made."""
        await self._remove_scratch(folder)

    async def _remove_scratch(self, folder: Path) -> None:
        """Remove the folder of a scratch run. Try twice.

        After a cancel, a sandbox process can still write for a short time,
        so the first removal can fail. The timer of the component removes
        a folder that stays (``clear_scratch``).
        """
        for attempt in range(SCRATCH_REMOVE_ATTEMPTS):
            if await asyncio.to_thread(self._remove, folder.parent, folder.name):
                return
            if not await asyncio.to_thread(folder.exists):
                return
            if attempt + 1 < SCRATCH_REMOVE_ATTEMPTS:
                await asyncio.sleep(SCRATCH_RETRY_SECONDS)
        _LOG.warning("cannot remove the scratch folder %s", folder)

    def _over_quota(self, workspace: AgentWorkspace, used: int) -> dict[str, Any]:
        raise WorkspaceError(
            "workspace_quota",
            f"the workspace uses {used} of {workspace.quota_bytes} bytes, so the "
            "sandbox cannot start. Delete files with workspace.delete, or ask a "
            "person to raise the quota.",
        )

    def _result(  # noqa: PLR0913 - one argument for each part of the result
        self,
        workspace: AgentWorkspace,
        result: RunResult,
        before: Mapping[str, _Entry],
        after: Mapping[str, _Entry],
        *,
        complete: bool,
        values: NoteValues,
    ) -> dict[str, Any]:
        used = sum(e.quota for e in after.values()) + root_size(workspace.root)
        over = used > workspace.quota_bytes
        too_many = not complete or len(after) > workspace.max_entries
        limit = result.limit
        if too_many and limit is None:
            limit = "workspace_entries"
        if over and limit is None:
            limit = "workspace_quota"
        notes = list(result.notes)
        if limit == "disk_space":
            notes.append(
                "the data folder ran low on free space, so the run stopped. "
                "Files that the code deleted while it held them open used "
                "the space; it is free again now."
            )
        if too_many:
            notes.append(
                f"the workspace holds more than {workspace.max_entries} files "
                "and folders. New runs and tool writes fail until you delete "
                "files with workspace.delete."
            )
        if over:
            notes.append(
                f"the workspace uses {used} of {workspace.quota_bytes} bytes. "
                "The files stay. New runs and tool writes fail until you "
                "delete files with workspace.delete."
            )
        notes.extend(limit_notes(result, values))
        return {
            "exit_code": result.exit_code,
            "stdout": _text(result.stdout),
            "stderr": _text(result.stderr),
            "stdout_bytes": result.stdout_bytes,
            "stderr_bytes": result.stderr_bytes,
            "stdout_truncated": result.stdout_bytes > len(result.stdout),
            "stderr_truncated": result.stderr_bytes > len(result.stderr),
            "seconds": round(result.seconds, 3),
            "limit": limit,
            "limit_hint": result.limit_hint,
            "changed": changes(before, after, complete=complete),
            "used_bytes": used,
            "quota_bytes": workspace.quota_bytes,
            "notes": notes,
        }
