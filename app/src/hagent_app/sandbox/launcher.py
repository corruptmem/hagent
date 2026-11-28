"""The launcher of the code sandbox (design section 19.1).

Terms:

- **bwrap** (bubblewrap): a small program that starts a process in new
  Linux namespaces with a mount tree that the caller builds.
- **Namespace**: a kernel feature that gives a process its own view of one
  resource (users, processes, network, mounts, host name, IPC).
- **rlimit**: a per-process resource limit of the kernel.
- **Outer UID**: the user ID of the sandbox processes outside the sandbox.
  Each workspace has its own outer UID. Inside, the code runs as UID 1000.

The launch chain, outermost first (spike task-34):

1. ``choom -n 1000``: the kernel OOM killer stops sandbox processes first.
2. ``setpriv``: drop from root to the outer UID, with no groups and no
   inheritable capabilities. Only when the app runs as root.
3. ``prlimit``: CPU time, address space, process count, file size, open
   files and core size.
4. ``bwrap``: new user, PID, IPC, UTS, network and cgroup namespaces. The
   read-only sandbox root file system is ``/``. The workspace is the only
   writable bind, at ``/workspace``. There is no ``/proc``.

The code never comes from the workspace. The launcher copies it from a
unnamed temporary file into the private ``/tmp`` of the sandbox (bwrap ``--file``),
and starts ``python3 -I`` or ``bash --noprofile --norc`` on that copy. So no
workspace file runs because of its name.

The launcher can send data to the standard input of the code through a
pipe (rule scripts, design section 10.8). Without data, the standard input
is ``/dev/null``.

The launcher reads at most ``Limits.output_bytes`` of each output stream.
More output stops the run. The app kills the process group of the chain at
the wall time. ``--die-with-parent`` and the PID namespace then stop every
sandbox process.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from hagent_app.sandbox.seccomp import seccomp_filter

type Language = Literal["bash", "python"]
type LimitName = Literal[
    "cpu_time",
    "wall_time",
    "memory",
    "processes",
    "file_size",
    "output",
    "workspace_quota",
    "workspace_entries",
    "disk_space",
    "killed",
]

ROOTFS = Path("/opt/sandbox-root")
INNER_UID = 1000
WORKSPACE_MOUNT = "/workspace"
# The code file in the private tmpfs of the sandbox.
CODE_DIR = "/tmp/.hagent"  # noqa: S108 - a private tmpfs inside the sandbox
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"
# The uv-managed CPython 3.14 of the sandbox root (design-code-first 8.1).
# The image installs it at /opt/python/3.14 in the root and links it here.
SANDBOX_PYTHON = "/usr/local/bin/python3.14"
SANDBOX_PYTHON_HOME = "/opt/python/3.14"
# The mount point of an agent environment (design-code-first 8.2).
ENV_MOUNT = "/env"
# The PATH of the launch chain. The app starts the chain with only this
# variable, so the app token never reaches the chain.
CHAIN_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
MIB = 1024 * 1024
TMP_BYTES = 64 * MIB
# Few open files: each one can hold disk blocks of an unlinked file
# that no walk sees (review-36 H1).
OPEN_FILES = 64
# The processes of bwrap itself in each run.
BWRAP_PROCESSES = 2
# The line that "keyctl session -" writes to stderr.
_KEYRING_LINE = re.compile(rb"\AJoined session keyring: \d+\n")
# How long the launcher waits for the output pipes to close after a kill.
_DRAIN_SECONDS = 5.0
# How long a cancelled run waits for the killed chain to end.
_CANCEL_WAIT_SECONDS = 2.0
_CHUNK = 65536

# The environment of the sandboxed code. HOME is the private /tmp, not the
# workspace, so that Python finds no user site folder and no start-up file
# in the workspace. PYTHONSAFEPATH keeps the current folder out of
# sys.path for every Python that the code starts.
SANDBOX_ENV: dict[str, str] = {
    "PATH": SANDBOX_PATH,
    "HOME": "/tmp",  # noqa: S108 - a private tmpfs inside the sandbox
    "TMPDIR": "/tmp",  # noqa: S108 - a private tmpfs inside the sandbox
    "LANG": "C.UTF-8",
    "PYTHONNOUSERSITE": "1",
    "PYTHONSAFEPATH": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "MPLBACKEND": "Agg",
}

# Exit codes of bwrap for a sandboxed command that a signal stopped.
_SIGNAL_BASE = 128
# Error text that names a limit. rlimits for memory, processes and file
# size make a system call fail; they do not stop the process. So the
# launcher finds them in the error output of a failed run.
_HINTS: tuple[tuple[LimitName, re.Pattern[bytes]], ...] = (
    ("memory", re.compile(rb"MemoryError|Cannot allocate memory|out of memory")),
    (
        "processes",
        re.compile(
            rb"fork: (retry: )?Resource temporarily unavailable|BlockingIOError"
        ),
    ),
    ("file_size", re.compile(rb"File too large|EFBIG")),
)


class SandboxStartError(RuntimeError):
    """The launch chain could not start."""


@dataclass(frozen=True, slots=True)
class Limits:
    """The resource limits of one sandbox run."""

    cpu_seconds: int = 30
    wall_seconds: float = 60.0
    memory_bytes: int = 1024 * MIB
    processes: int = 8
    file_bytes: int = 64 * MIB
    output_bytes: int = 32 * 1024
    open_files: int = OPEN_FILES
    tmp_bytes: int = TMP_BYTES


@dataclass(frozen=True, slots=True)
class Runtime:
    """Where the sandbox parts are, and how the chain drops privileges.

    ``rootfs`` is the read-only root file system. ``host_binds`` are more
    read-only binds (host path, sandbox path). Only tests use them, to
    build a root file system from the host ``/usr``. ``drop_user`` ``None`` drops to the
    outer UID when the app runs as root. Without root, the chain cannot
    change the UID, and RLIMIT_NPROC would count every process of the user,
    so the chain sets no process limit. ``seccomp`` ``False`` exists only
    for tests that prove the other layers. ``new_keyring`` starts the chain
    in a new anonymous session keyring (``keyctl session -``), so that runs
    share no keyring. Tests on a host without keyutils turn it off.
    """

    rootfs: Path = ROOTFS
    host_binds: tuple[tuple[str, str], ...] = ()
    chain_path: str = CHAIN_PATH
    drop_user: bool | None = None
    seccomp: bool = True
    new_keyring: bool = True

    @property
    def as_root(self) -> bool:
        """True if the chain drops from root to the outer UID."""
        if self.drop_user is not None:
            return self.drop_user
        return os.geteuid() == 0


@dataclass(slots=True)
class RunResult:
    """The outcome of one sandbox run.

    ``exit_code`` is the exit status of the code, or 128 plus the signal
    number. ``limit`` names the limit that stopped the run, from a signal
    or from the app itself, or ``None``. ``limit_hint`` names a limit that
    the error text suggests (memory, processes, file size). The code can
    write that text itself, so it is only a hint.
    ``stdout_bytes`` and ``stderr_bytes`` count every byte that the code
    wrote, also the bytes after the limit.
    """

    exit_code: int
    stdout: bytes
    stderr: bytes
    stdout_bytes: int
    stderr_bytes: int
    seconds: float
    limit: LimitName | None = None
    limit_hint: LimitName | None = None
    notes: list[str] = field(default_factory=list)


def command_for(language: Language, interpreter: str | None = None) -> list[str]:
    """The command that runs the code file. It never names a workspace file.

    ``interpreter`` replaces the Python of the sandbox root
    (``/usr/bin/python3``) for a Python run, for example ``SANDBOX_PYTHON``.
    """
    if language == "python":
        return [interpreter or "/usr/bin/python3", "-I", f"{CODE_DIR}/main.py"]
    return ["/usr/bin/bash", "--noprofile", "--norc", f"{CODE_DIR}/main.sh"]


def bwrap_argv(  # noqa: PLR0913 - one argument for each launch part
    runtime: Runtime,
    limits: Limits,
    command: list[str],
    *,
    workspace: Path,
    code_fd: int,
    code_name: str,
    seccomp_fd: int | None,
    ro_binds: tuple[tuple[Path, str], ...] = (),
) -> list[str]:
    """The bwrap part of the launch chain.

    ``ro_binds`` are more read-only binds (host folder, sandbox path), for
    example an agent environment at ``ENV_MOUNT``. The mount point must
    exist in the root file system. Without them, the argv does not change.
    """
    argv = [
        "bwrap",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--unshare-cgroup-try",
        # No --disable-userns: it writes /proc/sys/user/max_user_namespaces,
        # and Docker mounts /proc/sys read-only. The seccomp filter blocks
        # new user namespaces instead.
        "--die-with-parent",
        # No controlling terminal, so no TIOCSTI input injection.
        "--new-session",
        "--cap-drop",
        "ALL",
        "--uid",
        str(INNER_UID),
        "--gid",
        str(INNER_UID),
        "--hostname",
        "sandbox",
        "--ro-bind",
        str(runtime.rootfs),
        "/",
    ]
    for source, dest in runtime.host_binds:
        argv += ["--ro-bind", source, dest]
    for folder, dest in ro_binds:
        argv += ["--ro-bind", str(folder), dest]
    argv += [
        "--dev",
        "/dev",
        "--size",
        str(limits.tmp_bytes),
        "--tmpfs",
        "/tmp",  # noqa: S108 - a private tmpfs inside the sandbox
        "--size",
        str(limits.tmp_bytes),
        "--tmpfs",
        "/dev/shm",  # noqa: S108 - a private tmpfs inside the sandbox
        # The /dev tmpfs of bwrap has no size limit, and its pages are
        # outside RLIMIT_AS. Read-only, it holds only the device nodes
        # (review-36b M1-a). /dev/shm is a separate mount and stays
        # writable with its size limit.
        "--remount-ro",
        "/dev",
        "--dir",
        CODE_DIR,
        "--perms",
        "0444",
        "--file",
        str(code_fd),
        f"{CODE_DIR}/{code_name}",
        # A path, not --bind-fd: after setpriv the chain is not dumpable,
        # so it cannot open /proc/self/fd. The caller checks that the path
        # is a folder and not a symlink (check_workspace).
        "--bind",
        str(workspace),
        WORKSPACE_MOUNT,
        "--chdir",
        WORKSPACE_MOUNT,
        "--clearenv",
    ]
    for name, value in SANDBOX_ENV.items():
        argv += ["--setenv", name, value]
    if seccomp_fd is not None:
        argv += ["--seccomp", str(seccomp_fd)]
    return [*argv, "--", *command]


def launch_argv(  # noqa: PLR0913 - one argument for each launch part
    runtime: Runtime,
    limits: Limits,
    outer_uid: int,
    command: list[str],
    *,
    workspace: Path,
    code_fd: int,
    code_name: str,
    seccomp_fd: int | None,
    ro_binds: tuple[tuple[Path, str], ...] = (),
) -> list[str]:
    """The full launch chain."""
    chain = [
        "choom",
        "-n",
        "1000",
        "--",
        # The lowest CPU priority, so that sandbox code never starves HA.
        "nice",
        "-n",
        "19",
        "--",
        "chrt",
        "--idle",
        "0",
    ]
    if runtime.new_keyring:
        # A new anonymous session keyring: runs share no keys. The seccomp
        # filter also blocks the keyring calls in the sandbox.
        chain += ["keyctl", "session", "-"]
    rlimits = [
        # Hard limit one second above the soft limit: the kernel sends
        # SIGXCPU at the soft limit, so the exit status names the limit.
        f"--cpu={limits.cpu_seconds}:{limits.cpu_seconds + 1}",
        f"--as={limits.memory_bytes}",
        f"--fsize={limits.file_bytes}",
        f"--nofile={limits.open_files}",
        "--core=0",
    ]
    if runtime.as_root:
        if outer_uid <= 0:
            msg = "the sandbox never runs as root"
            raise SandboxStartError(msg)
        chain += [
            "setpriv",
            f"--reuid={outer_uid}",
            f"--regid={outer_uid}",
            "--clear-groups",
            "--inh-caps=-all",
            # No --no-new-privs here: with it, AppArmor refuses the change
            # to the child profile when bwrap starts. bwrap sets
            # no_new_privs itself before it starts the command.
            "--",
        ]
        # RLIMIT_NPROC counts every process of the outer UID. One UID per
        # workspace makes it a limit for that workspace. bwrap itself uses
        # two processes (the outer one and PID 1 of the namespace), so the
        # code gets the full process limit (review-36b M1-b).
        rlimits.append(f"--nproc={limits.processes + BWRAP_PROCESSES}")
    chain += ["prlimit", *rlimits, "--"]
    return chain + bwrap_argv(
        runtime,
        limits,
        command,
        workspace=workspace,
        code_fd=code_fd,
        code_name=code_name,
        seccomp_fd=seccomp_fd,
        ro_binds=ro_binds,
    )


def _data_fd(data: bytes) -> int:
    """A descriptor of an unnamed temporary file with ``data``, at offset 0.

    The uv Python build has no ``os.memfd_create``. ``TemporaryFile`` uses
    ``O_TMPFILE`` where it can, so the file has no name.
    """
    with tempfile.TemporaryFile() as handle:
        handle.write(data)
        handle.flush()
        fd = os.dup(handle.fileno())
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def check_workspace(path: Path) -> None:
    """Raise unless the workspace and its parents are folders, not symlinks."""
    for folder in [path, *path.parents]:
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            msg = f"{folder} is not a folder; the sandbox does not start"
            raise SandboxStartError(msg)


class _Capture:
    """Reads one output stream up to a byte limit and counts the rest."""

    def __init__(self, limit: int, on_full: Callable[[], None]) -> None:
        self.limit = limit
        self.data = bytearray()
        self.total = 0
        self._on_full = on_full

    async def read(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(_CHUNK):
            self.total += len(chunk)
            room = self.limit - len(self.data)
            if room > 0:
                self.data += chunk[:room]
            if self.total > self.limit:
                self._on_full()


def strip_keyring_line(data: bytes) -> bytes:
    """Remove the first stderr line of ``keyctl session -``, if it is there.

    Only that exact line goes. Other keyctl errors stay visible.
    """
    return _KEYRING_LINE.sub(b"", data, count=1)


def _limit_from(code: int) -> LimitName | None:
    """The limit that a signal names. Only the kernel sends these signals."""
    if code == _SIGNAL_BASE + signal.SIGXCPU:
        return "cpu_time"
    if code == _SIGNAL_BASE + signal.SIGXFSZ:
        return "file_size"
    if code == _SIGNAL_BASE + signal.SIGKILL:
        # The CPU hard limit or the kernel OOM killer.
        return "killed"
    return None


def _hint_from(code: int, stderr: bytes) -> LimitName | None:
    """A limit that the error text of a failed run suggests."""
    if code != 0:
        for name, pattern in _HINTS:
            if pattern.search(stderr):
                return name
    return None


async def _feed(pipe: asyncio.StreamWriter, data: bytes) -> None:
    """Write ``data`` to the standard input of the chain, then close it.

    The code can exit before it reads everything: a closed pipe is not an
    error.
    """
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        pipe.write(data)
        await pipe.drain()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
        pipe.close()
        await pipe.wait_closed()


async def run(  # noqa: PLR0912, PLR0913, PLR0915 - one linear launch sequence
    runtime: Runtime,
    limits: Limits,
    *,
    workspace: Path,
    outer_uid: int,
    language: Language,
    code: str,
    watch: Callable[[], Awaitable[LimitName | None]] | None = None,
    watch_seconds: float = 0.5,
    stdin: bytes | None = None,
    ro_binds: tuple[tuple[Path, str], ...] = (),
    interpreter: str | None = None,
) -> RunResult:
    """Run ``code`` in the sandbox and wait for it, at most the wall time.

    ``ro_binds`` and ``interpreter`` are opt-in: see ``bwrap_argv`` and
    ``command_for``. Each bind source must be a folder, and no part of its
    path can be a symlink.

    ``stdin`` goes to the standard input of the code through a pipe. A
    task writes it while the readers run, so a large input cannot block
    the run. The code can exit without reading it.

    ``watch`` runs about every ``watch_seconds`` while the code runs. If it
    returns a limit name, the launcher stops the run with that limit. The
    sandbox service uses it for the workspace quota.
    """
    filter_bytes = seccomp_filter() if runtime.seccomp else None
    command = command_for(language, interpreter)
    code_name = command[-1].rsplit("/", 1)[-1]
    fds: list[int] = []
    try:
        check_workspace(workspace)
        for folder, _ in ro_binds:
            check_workspace(folder)
        code_fd = _data_fd(code.encode())
        fds.append(code_fd)
        seccomp_fd = None
        if filter_bytes is not None:
            seccomp_fd = _data_fd(filter_bytes)
            fds.append(seccomp_fd)
        argv = launch_argv(
            runtime,
            limits,
            outer_uid,
            command,
            workspace=workspace,
            code_fd=code_fd,
            code_name=code_name,
            seccomp_fd=seccomp_fd,
            ro_binds=ro_binds,
        )
        started = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=(
                    asyncio.subprocess.DEVNULL
                    if stdin is None
                    else asyncio.subprocess.PIPE
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={"PATH": runtime.chain_path},
                start_new_session=True,
                pass_fds=tuple(fds),
                limit=_CHUNK,
            )
        except OSError as start_err:
            msg = f"cannot start the sandbox: {start_err}"
            raise SandboxStartError(msg) from start_err
    finally:
        for fd in fds:
            os.close(fd)

    stopped: list[LimitName] = []

    def stop(reason: LimitName) -> None:
        if not stopped:
            stopped.append(reason)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)

    out = _Capture(limits.output_bytes, lambda: stop("output"))
    err = _Capture(limits.output_bytes, lambda: stop("output"))
    assert proc.stdout is not None  # noqa: S101 - PIPE above
    assert proc.stderr is not None  # noqa: S101 - PIPE above
    readers = [
        asyncio.ensure_future(out.read(proc.stdout)),
        asyncio.ensure_future(err.read(proc.stderr)),
    ]
    writer = (
        None
        if stdin is None or proc.stdin is None
        else asyncio.ensure_future(_feed(proc.stdin, stdin))
    )
    deadline = started + limits.wall_seconds
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                stop("wall_time")
                break
            try:
                await asyncio.wait_for(
                    asyncio.shield(proc.wait()), min(left, watch_seconds)
                )
                break
            except TimeoutError:
                pass
            if watch is not None and not stopped:
                reason = await watch()
                if reason is not None:
                    stop(reason)
                    break
        await proc.wait()
        notes: list[str] = []
        _, pending = await asyncio.wait(readers, timeout=_DRAIN_SECONDS)
        if pending:
            notes.append(
                "a sandbox process kept the output open; the launcher closed it"
            )
            for task in pending:
                task.cancel()
    except BaseException:
        stop("killed")
        for task in readers:
            task.cancel()
        if writer is not None:
            writer.cancel()
        # A cancel (for example a backtest time budget) must not leave the
        # chain running while the caller removes the folder. Wait a short
        # time for the killed chain; bwrap --die-with-parent then stops the
        # processes in the sandbox.
        with contextlib.suppress(TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(proc.wait()), _CANCEL_WAIT_SECONDS)
        raise
    finally:
        if writer is not None and not writer.done():
            writer.cancel()
    seconds = time.monotonic() - started
    code_exit = proc.returncode if proc.returncode is not None else -1
    if code_exit < 0:
        # The chain itself died of a signal (the wall time kill).
        code_exit = _SIGNAL_BASE - code_exit
    limit: LimitName | None = stopped[0] if stopped else _limit_from(code_exit)
    stderr = bytes(err.data)
    stderr_total = err.total
    if runtime.new_keyring:
        clean = strip_keyring_line(stderr)
        stderr_total -= len(stderr) - len(clean)
        stderr = clean
    hint = None if limit is not None else _hint_from(code_exit, stderr)
    return RunResult(
        exit_code=code_exit,
        stdout=bytes(out.data),
        stderr=stderr,
        stdout_bytes=out.total,
        stderr_bytes=stderr_total,
        seconds=seconds,
        limit=limit,
        limit_hint=hint,
        notes=notes,
    )
