"""The sandbox service: runs code for agents in their workspaces.

Design section 19.1 describes the sandbox. This module adds the parts
around the launcher:

- **Outer UID**: each agent workspace gets its own user ID from the
  ``sandbox_uids`` table. The app never gives a UID to a second workspace.
- **Ownership**: the app writes workspace files as root, mode 0600. Before
  each run, the service gives every entry of the workspace to the outer
  UID. It follows no symlink.
- **Quota**: the workspace quota (design section 13.5) also covers files
  that sandbox code writes. The file size rlimit is the free quota at the
  start. While the code runs, the service counts the workspace about every
  0.5 s and stops the run at the quota. If the workspace is still over the
  quota after the run, the files stay, the result says so, and new runs
  and tool writes fail until the agent deletes files.
- **Lock**: the workspace lock is held for the whole run. So a tool write
  and a run never overlap, and two runs of one workspace never overlap.
- **Probe**: at start, the service runs one tiny command. The result tells
  the UI and the tool whether the sandbox works on this system.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import platform
import shutil
import stat
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hagent_app.agents.definition import AgentDefinition
from hagent_app.sandbox.launcher import (
    MIB,
    Language,
    LimitName,
    Limits,
    RunResult,
    Runtime,
    SandboxStartError,
    run,
)
from hagent_app.sandbox.seccomp import SeccompUnavailableError
from hagent_app.settings.model import DEFAULT_SANDBOX_LIMITS
from hagent_app.storage import Database
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.workspace.files import AgentWorkspace, WorkspaceError

_LOG = logging.getLogger(__name__)

# Outer UIDs. The probe uses the first one. Workspaces get the next ones.
UID_BASE = 200_000
UID_MAX = 1_000_000_000
PROBE_DIR = "sandbox-probe"
PROBE_TEXT = "hagent-sandbox-ok"
# The most entries in each list of changed files.
MAX_CHANGED = 200
# The most invocations whose run count the service keeps.
_MAX_COUNTED = 1000
_TEMP_PREFIX = ".hagent-tmp-"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_LIMIT = 1024 * MIB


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
    output_kb: int
    runs_per_turn: int

    def to_data(self) -> dict[str, int]:
        """The JSON form."""
        return {
            "cpu_seconds": self.cpu_seconds,
            "wall_seconds": self.wall_seconds,
            "memory_mb": self.memory_mb,
            "processes": self.processes,
            "output_kb": self.output_kb,
            "runs_per_turn": self.runs_per_turn,
        }


def effective_limits(
    definition: AgentDefinition, settings: Mapping[str, Any]
) -> EffectiveLimits:
    """The definition value, else the setting, else the built-in default."""
    own = definition.sandbox.model_dump()
    values: dict[str, int] = {}
    for name, default in DEFAULT_SANDBOX_LIMITS.items():
        value = own.get(name)
        if value is None:
            value = settings.get(name)
        values[name] = value if isinstance(value, int) else default
    return EffectiveLimits(**values)


# ------------------------------------------------------------ file walks


@dataclass(frozen=True, slots=True)
class _Entry:
    kind: str
    size: int
    mtime_ns: int
    inode: int


def _kind(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


def _walk(root: Path) -> Iterator[tuple[str, int, str, os.stat_result]]:
    """Each entry below ``root``: path, folder descriptor, name, lstat data.

    It follows no symlink. The folder descriptor is valid only during the
    step.
    """
    root_fd = os.open(root, _DIR_FLAGS)
    try:
        for folder, dirs, files, dir_fd in os.fwalk(
            ".", dir_fd=root_fd, follow_symlinks=False
        ):
            prefix = "" if folder == "." else folder.removeprefix("./") + "/"
            for name in dirs + files:
                try:
                    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                yield prefix + name, dir_fd, name, info
    finally:
        os.close(root_fd)


def snapshot(root: Path, limit: int) -> tuple[dict[str, _Entry], bool]:
    """The entries of the workspace with type, size and time, at most ``limit``.

    The second value is False if the walk stopped at the limit. Sandbox
    code can make many empty files, so no walk is unbounded.
    """
    entries: dict[str, _Entry] = {}
    # Every entry counts, also a name with the prefix of the app temporary
    # files: sandbox code can choose that name too.
    for path, _, _, info in _walk(root):
        if len(entries) >= limit:
            return entries, False
        entries[path] = _Entry(
            _kind(info.st_mode), info.st_size, info.st_mtime_ns, info.st_ino
        )
    return entries, True


def usage(root: Path, limit: int) -> tuple[int, int]:
    """The size of the regular files and the count of entries.

    The walk stops after ``limit`` + 1 entries.
    """
    size = count = 0
    for *_, info in _walk(root):
        count += 1
        if stat.S_ISREG(info.st_mode):
            size += info.st_size
        if count > limit:
            break
    return size, count


def give_to(root: Path, uid: int) -> None:
    """Give the workspace and every entry in it to ``uid``. Follow no symlink.

    The app writes files as root with mode 0600. The sandbox user must own
    them to read them. The root folder gets mode 0700.
    """
    root_fd = os.open(root, _DIR_FLAGS)
    try:
        os.fchown(root_fd, uid, uid)
        os.fchmod(root_fd, 0o700)
    finally:
        os.close(root_fd)
    for _, dir_fd, name, info in _walk(root):
        if info.st_uid != uid or info.st_gid != uid:
            with contextlib.suppress(FileNotFoundError):
                os.chown(name, uid, uid, dir_fd=dir_fd, follow_symlinks=False)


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


class Sandbox:
    """Runs agent code in the sandbox, with limits and the workspace quota."""

    def __init__(
        self,
        uids: SandboxUids | None,
        data_dir: Path,
        runtime: Runtime | None = None,
    ) -> None:
        self._uids = uids
        self._data_dir = data_dir
        self.runtime = runtime or Runtime()
        self._status = SandboxStatus(
            False,
            "the probe has not run yet",
            None,
            self._mode(),
            str(self.runtime.rootfs),
        )
        self._runs: OrderedDict[str, int] = OrderedDict()

    def _mode(self) -> str:
        return "isolated_uid" if self.runtime.as_root else "same_uid"

    @property
    def status(self) -> SandboxStatus:
        """The result of the last probe."""
        return self._status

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
        if not self.runtime.rootfs.is_dir():
            return f"the sandbox root file system {self.runtime.rootfs} is missing"
        names = ["bwrap", "prlimit", "choom"]
        if self.runtime.as_root:
            names.append("setpriv")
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
        """Run code in the workspace of an agent. Return the tool result."""
        self.require_available()
        self._count(invocation_id)
        root = workspace.root
        async with workspace.lock:
            workspace.workspace  # noqa: B018 - creates the folder
            uid = UID_BASE
            if self.runtime.as_root:
                if self._uids is None:
                    msg = "the sandbox user IDs are not available"
                    raise SandboxUnavailableError(msg)
                uid = await self._uids.uid_for(workspace.agent_id)
            max_entries = workspace.max_entries
            before, complete = await asyncio.to_thread(snapshot, root, max_entries + 1)
            if not complete or len(before) > max_entries:
                raise WorkspaceError(
                    "workspace_entries",
                    f"the workspace holds more than {max_entries} files and "
                    "folders, so the sandbox cannot start. Delete files with "
                    "workspace.delete.",
                )
            used = sum(e.size for e in before.values() if e.kind == "file")
            free = workspace.quota_bytes - used
            if free <= 0:
                return self._over_quota(workspace, used)
            if self.runtime.as_root:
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

            async def watch() -> LimitName | None:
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
            )
            after, complete = await asyncio.to_thread(
                snapshot, root, 2 * max_entries + 1
            )
        workspace.changed()
        return self._result(workspace, result, before, after, complete=complete)

    def _over_quota(self, workspace: AgentWorkspace, used: int) -> dict[str, Any]:
        raise WorkspaceError(
            "workspace_quota",
            f"the workspace uses {used} of {workspace.quota_bytes} bytes, so the "
            "sandbox cannot start. Delete files with workspace.delete, or ask a "
            "person to raise the quota.",
        )

    def _result(
        self,
        workspace: AgentWorkspace,
        result: RunResult,
        before: Mapping[str, _Entry],
        after: Mapping[str, _Entry],
        *,
        complete: bool,
    ) -> dict[str, Any]:
        used = sum(e.size for e in after.values() if e.kind == "file")
        over = used > workspace.quota_bytes
        too_many = not complete or len(after) > workspace.max_entries
        limit = result.limit
        if too_many and limit is None:
            limit = "workspace_entries"
        if over and limit is None:
            limit = "workspace_quota"
        notes = list(result.notes)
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
        if result.stdout_bytes > len(result.stdout) or result.stderr_bytes > len(
            result.stderr
        ):
            notes.append(
                "the output passed the output limit, so the run stopped; write "
                "large output to a workspace file"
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
            "changed": changes(before, after, complete=complete),
            "used_bytes": used,
            "quota_bytes": workspace.quota_bytes,
            "notes": notes,
        }
