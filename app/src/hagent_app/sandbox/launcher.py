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
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from hagent_app.sandbox.seccomp import seccomp_filter

if TYPE_CHECKING:
    from hagent_app.sandbox.host_guard import HostMemoryGuard

type Language = Literal["bash", "python"]
# The CPU priority of a launch. ``idle`` is the chain of a one-off run:
# nice 19 and SCHED_IDLE. ``worker`` is the warm worker of a code agent:
# nice 10 and no SCHED_IDLE (design-code-first 9.2, spike task-66.1).
type Priority = Literal["idle", "worker"]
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
    # The host memory guard stopped the run (TASK-189, ``host_guard.py``).
    "host_memory",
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
# The mount points of the worker of a code agent (design-code-first 9.2):
# the run tree (read-only) and the working tree (read-write).
CODE_MOUNT = "/code"
REPO_MOUNT = "/repo"
# The nice value of a worker (design-code-first 9.2).
WORKER_NICE = 10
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
# How often the sampler thread of a run samples its process tree
# (``tree_use``, TASK-187). One scan of /proc in the app container costs a
# few milliseconds.
SAMPLE_SECONDS = 0.1
# How long the launcher waits for the sampler thread to end.
_SAMPLER_JOIN_SECONDS = 1.0

# The environment of the sandboxed code. HOME is the private /tmp, not the
# workspace, so that Python finds no user site folder and no start-up file
# in the workspace. PYTHONSAFEPATH keeps the current folder out of
# sys.path for every Python that the code starts.
# The thread pools of common libraries (TASK-187). Without these variables
# a library starts one thread for each CPU of the host, and RLIMIT_NPROC
# counts each thread. The code can set other values: a variable of the
# caller (``extra_env``) or of the command itself wins.
THREAD_ENV: dict[str, str] = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "NUMEXPR_MAX_THREADS": "1",
    "RAYON_NUM_THREADS": "2",
    "POLARS_MAX_THREADS": "2",
    "TOKIO_WORKER_THREADS": "2",
}
SANDBOX_ENV: dict[str, str] = {
    "PATH": SANDBOX_PATH,
    "HOME": "/tmp",  # noqa: S108 - a private tmpfs inside the sandbox
    "TMPDIR": "/tmp",  # noqa: S108 - a private tmpfs inside the sandbox
    "LANG": "C.UTF-8",
    "PYTHONNOUSERSITE": "1",
    "PYTHONSAFEPATH": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "MPLBACKEND": "Agg",
    **THREAD_ENV,
}
# The allocator variables of the worker and of test runs (design-code-first
# 10.2, spike task-66.1). They keep the address space of numpy, pandas,
# polars and pyarrow small. ``THREAD_ENV`` caps their threads.
WORKER_ENV: dict[str, str] = {
    "MALLOC_ARENA_MAX": "2",
    "ARROW_DEFAULT_MEMORY_POOL": "system",
}

# Exit codes of bwrap for a sandboxed command that a signal stopped.
_SIGNAL_BASE = 128
# Error text that names a limit. rlimits for memory, processes and file
# size make a system call fail; they do not stop the process. So the
# launcher finds them in the error output of a failed run.
# The texts of a failed fork or thread start. Only a spawn writes them
# (spike task-66.1: the tokio pool of polars; TASK-187: bash, the Rust panic
# of rg, the thread pool of OpenBLAS and the threading module of Python).
_SPAWN_TEXT = re.compile(
    rb"fork: (retry: )?Resource temporarily unavailable"
    rb"|can't spawn .* thread|failed to spawn thread"
    rb"|can't start new thread|pthread_create failed"
)
# The texts of EAGAIN. A failed spawn writes them, but non-blocking I/O
# writes them too (an asyncio warning, a Rust ``WouldBlock``). So they count
# only for a failed run.
_PROCESS_TEXT = re.compile(
    _SPAWN_TEXT.pattern + rb"|BlockingIOError"
    rb"|Resource temporarily unavailable \(os error 11\)"
    rb"|code: 11, kind: WouldBlock"
)
_HINTS: tuple[tuple[LimitName, re.Pattern[bytes]], ...] = (
    ("memory", re.compile(rb"MemoryError|Cannot allocate memory|out of memory")),
    ("processes", _PROCESS_TEXT),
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
    processes: int = 48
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
    # The peak use of the process tree of the run, from samples about every
    # ``SAMPLE_SECONDS``; ``None`` when no sample ran (a short run). The
    # tasks include the two processes of bwrap. The memory is the private
    # memory in RAM and in swap (RssAnon + VmSwap).
    peak_tasks: int | None = None
    peak_rss_bytes: int | None = None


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
    workspace_mount: str = WORKSPACE_MOUNT,
    file_binds: tuple[tuple[Path, str], ...] = (),
    extra_env: Mapping[str, str] | None = None,
) -> list[str]:
    """The bwrap part of the launch chain.

    ``ro_binds`` are more read-only binds (host folder, sandbox path), for
    example an agent environment at ``ENV_MOUNT``. The mount point must
    exist in the root file system. Without them, the argv does not change.

    The worker of a code agent uses three more options. The defaults keep
    the argv of a one-off run unchanged:

    - ``workspace_mount``: the sandbox path of the writable bind, for
      example ``REPO_MOUNT``. It is also the working folder.
    - ``file_binds``: read-only binds of single files or folders (host
      path, sandbox path) over the writable bind, for example the protected
      files over ``/repo``. They come after the writable bind, so they win.
    - ``extra_env``: more variables, for example ``WORKER_ENV``.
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
        workspace_mount,
    ]
    for file, target in file_binds:
        argv += ["--ro-bind", str(file), target]
    argv += [
        "--chdir",
        workspace_mount,
        "--clearenv",
    ]
    for name, value in (SANDBOX_ENV | dict(extra_env or {})).items():
        argv += ["--setenv", name, value]
    if seccomp_fd is not None:
        argv += ["--seccomp", str(seccomp_fd)]
    return [*argv, "--", *command]


def priority_argv(priority: Priority) -> list[str]:
    """The CPU priority part of the launch chain.

    A one-off run gets nice 19 and SCHED_IDLE. A worker gets nice 10 and no
    SCHED_IDLE: with SCHED_IDLE a worker stops when the app keeps all CPUs
    busy, and the app waits for its result (spike task-66.1). nice and
    SCHED_IDLE do not raise the share of the app container against HA Core:
    the cgroup weights of the containers set it.
    """
    if priority == "worker":
        return ["nice", "-n", str(WORKER_NICE), "--"]
    return ["nice", "-n", "19", "--", "chrt", "--idle", "0"]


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
    priority: Priority = "idle",
    workspace_mount: str = WORKSPACE_MOUNT,
    file_binds: tuple[tuple[Path, str], ...] = (),
    extra_env: Mapping[str, str] | None = None,
) -> list[str]:
    """The full launch chain.

    ``priority``, ``workspace_mount``, ``file_binds`` and ``extra_env`` are
    for the worker of a code agent (``priority_argv``, ``bwrap_argv``).
    """
    chain = ["choom", "-n", "1000", "--", *priority_argv(priority)]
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
        workspace_mount=workspace_mount,
        file_binds=file_binds,
        extra_env=extra_env,
    )


def data_fd(data: bytes) -> int:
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


def hint_in(stderr: bytes) -> LimitName | None:
    """A limit that an error text suggests, or ``None``."""
    for name, pattern in _HINTS:
        if pattern.search(stderr):
            return name
    return None


def _hint_from(code: int, stderr: bytes) -> LimitName | None:
    """A limit that the error text of a run suggests.

    The texts count for a failed run. A shell or a test runner often goes
    on after a failed fork, so the texts of a spawn (``_SPAWN_TEXT``) count
    also for a run with exit code 0 (TASK-187). The general EAGAIN texts do
    not: non-blocking I/O writes them in a run that works.
    """
    if code != 0:
        return hint_in(stderr)
    return "processes" if _SPAWN_TEXT.search(stderr) else None


def _result_hint(limit: LimitName | None, code: int, stderr: bytes) -> LimitName | None:
    """The ``limit_hint`` of a run that ``limit`` stopped, or of a run that
    no limit stopped (``limit`` ``None``).

    A limit that stopped the run names the cause, so the hint goes. The
    quota watch (``workspace_quota``) is the exception (TASK-217): it counts
    disk blocks, and RLIMIT_FSIZE counts bytes. A write can fail at the file
    size limit first, and a metadata block can then push the blocks over the
    quota before the code exits. The hint keeps the file size cause.
    """
    if limit is not None and limit != "workspace_quota":
        return None
    return _hint_from(code, stderr)


@dataclass(slots=True)
class TreeUse:
    """The peak use of the process tree of one run (``tree_use``)."""

    tasks: int = 0
    rss_bytes: int = 0
    samples: int = 0

    def add(self, tasks: int, rss_bytes: int) -> None:
        """Count one sample."""
        self.tasks = max(self.tasks, tasks)
        self.rss_bytes = max(self.rss_bytes, rss_bytes)
        self.samples += 1


def parse_status(text: bytes) -> tuple[int, int, int]:
    """The parent PID, the thread count and the private memory (bytes) in
    the text of ``/proc/<pid>/status``.

    The private memory is RssAnon plus VmSwap: the anonymous pages in RAM
    and in swap. When the kernel swaps a run out, its RssAnon goes down,
    but its VmSwap goes up by the same amount, so the sum stays (TASK-187).
    """
    ppid = threads = memory = 0
    for line in text.splitlines():
        if line.startswith(b"PPid:"):
            ppid = int(line.split()[1])
        elif line.startswith(b"Threads:"):
            threads = int(line.split()[1])
        elif line.startswith((b"RssAnon:", b"VmSwap:")):
            memory += int(line.split()[1]) * 1024
    return ppid, threads, memory


def _status_of(name: str) -> tuple[int, int, int] | None:
    """``parse_status`` of the process ``name``, or ``None`` when it is gone."""
    try:
        with Path(f"/proc/{name}/status").open("rb") as handle:
            text = handle.read(4096)
    except OSError:
        return None
    return parse_status(text)


def thread_count(pid: int) -> int | None:
    """The thread count of the process ``pid``, or ``None`` when it is gone."""
    found = _status_of(str(pid))
    return None if found is None else found[1]


def _process_table() -> tuple[dict[int, tuple[int, int, int]], dict[int, list[int]]]:
    """One scan of ``/proc``: ``parse_status`` of each process, and the
    children of each parent PID. Without ``/proc`` both are empty."""
    try:
        names = [n for n in os.listdir("/proc") if n.isdigit()]  # noqa: PTH208 - names only
    except OSError:
        return {}, {}
    info: dict[int, tuple[int, int, int]] = {}
    children: dict[int, list[int]] = {}
    for name in names:
        found = _status_of(name)
        if found is None:
            continue
        pid = int(name)
        info[pid] = found
        children.setdefault(found[0], []).append(pid)
    return info, children


def _use_below(
    root_pid: int,
    info: Mapping[int, tuple[int, int, int]],
    children: Mapping[int, list[int]],
) -> tuple[int, int]:
    tasks = rss = 0
    pending = [root_pid]
    seen: set[int] = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if pid in info:
            tasks += max(info[pid][1], 1)
            rss += info[pid][2]
        pending.extend(children.get(pid, ()))
    return tasks, rss


def tree_use(root_pid: int) -> tuple[int, int]:
    """The tasks (processes and threads) and the private memory (RssAnon +
    VmSwap, in bytes) of ``root_pid`` and of each process below it.

    One scan of ``/proc``. RssAnon leaves out the shared pages of programs
    and libraries, so sixteen Python processes do not count their shared
    pages sixteen times. A process that ends during the scan does not
    count. Without ``/proc`` it returns (0, 0).
    """
    info, children = _process_table()
    return _use_below(root_pid, info, children)


def trees_memory(root_pids: Iterable[int]) -> dict[int, int]:
    """The private memory (bytes, as ``tree_use``) of each tree in
    ``root_pids``, from one scan of ``/proc`` (the host memory guard,
    TASK-189)."""
    info, children = _process_table()
    return {pid: _use_below(pid, info, children)[1] for pid in root_pids}


class _Sampler:
    """The sampler thread of one run (TASK-187).

    The thread samples the process tree of the run every ``SAMPLE_SECONDS``
    and keeps the peaks. Above ``limit_bytes`` of private memory it kills
    the process group of the chain itself and sets ``over``. It does not
    need the event loop of the app: when the app is in swap and its loop
    stalls, the thread still samples and stops the run.
    """

    def __init__(
        self, pid: int, limit_bytes: int | None, alive: Callable[[], bool]
    ) -> None:
        self.use = TreeUse()
        self.over = False
        self._pid = pid
        self._limit = limit_bytes
        self._alive = alive
        self._done = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"hagent-sampler-{pid}", daemon=True
        )

    def start(self) -> None:
        """Start the thread."""
        self._thread.start()

    def _loop(self) -> None:
        while not self._done.wait(SAMPLE_SECONDS):
            tasks, memory = tree_use(self._pid)
            if self._done.is_set():
                return
            self.use.add(tasks, memory)
            if self._limit is not None and memory > self._limit:
                self.over = True
                # Only while the chain lives: the PID of an ended chain can
                # belong to another process group later.
                if self._alive():
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(self._pid, signal.SIGKILL)
                return

    def close(self) -> None:
        """Stop the thread and wait for it (at most one scan)."""
        self._done.set()
        self._thread.join(_SAMPLER_JOIN_SECONDS)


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
    workspace_mount: str = WORKSPACE_MOUNT,
    extra_env: Mapping[str, str] | None = None,
    inherit_fds: tuple[int, ...] = (),
    file_binds: tuple[tuple[Path, str], ...] = (),
    run_memory_bytes: int | None = None,
    guard: HostMemoryGuard | None = None,
) -> RunResult:
    """Run ``code`` in the sandbox and wait for it, at most the wall time.

    ``inherit_fds`` are more descriptors that the code inherits with the
    same numbers, for example the control socket of a command of a code
    turn (``code/cli_channel.py``). The caller keeps and closes them.

    ``ro_binds``, ``interpreter``, ``workspace_mount`` and ``extra_env`` are
    opt-in: see ``bwrap_argv`` and ``command_for``. Each bind source must be
    a folder, and no part of its path can be a symlink. A test run of a code
    agent mounts its copy of the tree at ``REPO_MOUNT`` (design-code-first
    9.5).

    ``file_binds`` are read-only binds over the workspace (``bwrap_argv``).
    A command of a code agent binds the brain folder read-only over its
    tree (TASK-87).

    ``stdin`` goes to the standard input of the code through a pipe. A
    task writes it while the readers run, so a large input cannot block
    the run. The code can exit without reading it.

    ``watch`` runs about every ``watch_seconds`` while the code runs. If it
    returns a limit name, the launcher stops the run with that limit. The
    sandbox service uses it for the workspace quota.

    A sampler thread samples the process tree of the run every
    ``SAMPLE_SECONDS`` (``tree_use``, ``_Sampler``). The result holds the
    peaks. With ``run_memory_bytes``, a sample above it stops the run with
    the limit ``memory`` (TASK-187). The thread does not wait for the event
    loop. A fast allocation between two samples can pass the bound by a
    few hundred MiB: the OOM score of the chain (``choom``) is the last
    guard.

    With ``guard``, the host memory guard (``host_guard.py``, TASK-189)
    can stop the run when the host is short of memory: the run then stops
    with the limit ``host_memory``.
    """
    filter_bytes = seccomp_filter() if runtime.seccomp else None
    command = command_for(language, interpreter)
    code_name = command[-1].rsplit("/", 1)[-1]
    fds: list[int] = []
    try:
        check_workspace(workspace)
        for folder, _ in ro_binds:
            check_workspace(folder)
        code_fd = data_fd(code.encode())
        fds.append(code_fd)
        seccomp_fd = None
        if filter_bytes is not None:
            seccomp_fd = data_fd(filter_bytes)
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
            workspace_mount=workspace_mount,
            file_binds=file_binds,
            extra_env=extra_env,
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
                pass_fds=(*fds, *inherit_fds),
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
    sampler = _Sampler(proc.pid, run_memory_bytes, lambda: proc.returncode is None)
    sampler.start()
    guarded = (
        None if guard is None else guard.add(proc.pid, lambda: proc.returncode is None)
    )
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
            if sampler.over or (guarded is not None and guarded.stopped):
                break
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
        sampler.close()
        if guarded is not None and guard is not None:
            guard.remove(guarded)
        if writer is not None and not writer.done():
            writer.cancel()
    if sampler.over and not stopped:
        # The sampler thread killed the chain: the run stopped at the memory
        # bound, not at a SIGKILL of the kernel.
        stopped.append("memory")
    if guarded is not None and guarded.stopped and not stopped:
        # The host memory guard killed the chain (TASK-189).
        stopped.append("host_memory")
    use = sampler.use
    if guarded is not None and guarded.memory_bytes is not None:
        use.rss_bytes = max(use.rss_bytes, guarded.memory_bytes)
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
    hint = _result_hint(limit, code_exit, stderr)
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
        peak_tasks=use.tasks if use.samples else None,
        peak_rss_bytes=use.rss_bytes if use.samples else None,
    )
