"""The warm worker of a code agent (design-code-first 9.2 and 9.4).

A worker is one Python process in the code sandbox. It imports the entry
function once and runs one invocation at a time. This module starts it,
talks to it on the channel, and keeps its limits for its whole life.

Terms:

- **Chain process**: the child process of the app: the outer bwrap. The
  launch chain (``choom``, ``nice``, ``prlimit``, ...) replaces itself
  with each next program, so the chain is one process.
- **Worker process**: the Python process in the sandbox, a grandchild of
  the chain process (bwrap is PID 1 of the namespace). The guard finds its
  host PID while the worker starts.
- **Process CPU clock**: the CPU clock of the worker process. It counts
  the CPU time of all its threads, in nanoseconds. The worker cannot start
  a child process (the worker-only seccomp rule), so this clock counts
  all CPU time of the worker. ``/proc/PID/stat`` counts in 10 ms ticks
  and is not used (spike task-66.1).
- **Guard**: a loop that runs every 0.1 s for the whole life of the
  worker: from the spawn, during the import of the entry function, during
  each invocation and between invocations. Each tick it checks the free
  disk space and the CPU time. Every fifth tick (0.5 s) it walks the working
  tree for the quota, and lowers RLIMIT_FSIZE of the worker to the lower of
  the file size limit and the free quota (``_set_fsize``: as root the limit
  only falls). As root a helper process sets the limit. The helper runs
  in its own task, at most one at a time, so a slow helper never delays a
  tick of the guard.

A limit stops the worker: the app kills the process group of the chain.
The next invocation then starts a new worker. The limit names:

- ``timeout``: the wall time of one invocation.
- ``cpu_limit``: the CPU time of one invocation.
- ``idle_cpu``: the CPU time of one idle period.
- ``start_cpu``: the CPU time of the start (the import), with the CPU
  limit of one invocation.
- ``disk_space``, ``workspace_quota``, ``workspace_entries``: the guard.
  The start also walks the tree before the spawn: a tree over its quota
  stops the start with ``workspace_quota`` or ``workspace_entries``.
- ``file_size``, ``memory_limit``, ``processes``: the worker died, and its
  exit status or error text names the limit.
- ``processes`` also: the guard saw more than ``worker.processes`` threads
  in the worker (TASK-187). The kernel limit of the worker also holds the
  room of one command (``command_room``), so the guard keeps the worker in
  its own allowance.
- ``host_memory``: the host memory guard stopped a one-off worker
  (TASK-189, ``sandbox/host_guard.py``). It never stops a live worker.
- ``frame_size``, ``frame_invalid``, ``protocol``, ``reply_buffer``: the
  channel.

**Calls** (TASK-66.5). The client library sends one ``call`` frame at a
time and waits for its ``call_result``. The frame reader puts a call of the
active invocation in its slot. ``Worker.invoke`` runs the call handler of
the invocation in the task of the invocation, so the guard and the
invocation ID of the router apply to the call. A call frame between
invocations is a ``protocol`` stop: the library checks its flag first and
never sends one. A second call frame before the reply of the first one is a
``protocol`` stop as well. The worker controls whether it reads its pipe, so
the app caps the replies that wait in its write buffer: above
``WRITE_BUFFER_CAP`` bytes the worker stops (``reply_buffer``).
- ``worker_exit``: the worker died for another reason.
- ``cancelled``, ``stopped``, ``idle``, ``replaced``: the app stopped it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import resource
import secrets
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from hagent_app.code.bootstrap import BOOTSTRAP_CODE, FILE_NAME, MAX_FRAME
from hagent_app.code.channel import (
    CallFrame,
    ErrorFrame,
    FrameError,
    ImportErrorFrame,
    ReadyFrame,
    ResultFrame,
    WorkerFrame,
    call_result,
    encode,
    read_frame,
)
from hagent_app.code.runtree import RunTree
from hagent_app.sandbox.host_guard import GuardedRun, HostMemoryGuard
from hagent_app.sandbox.launcher import (
    BWRAP_PROCESSES,
    CHAIN_PATH,
    CODE_DIR,
    CODE_MOUNT,
    ENV_MOUNT,
    MIB,
    REPO_MOUNT,
    SANDBOX_PYTHON,
    WORKER_ENV,
    Limits,
    Runtime,
    check_workspace,
    data_fd,
    hint_in,
    launch_argv,
    strip_keyring_line,
    thread_count,
)
from hagent_app.sandbox.seccomp import seccomp_filter
from hagent_app.sandbox.service import free_disk, usage

_LOG = logging.getLogger(__name__)

# The CPU rlimit of a worker: one day. The app meters each invocation with
# the process CPU clock instead (design-code-first 9.4).
WORKER_CPU_SECONDS = 86_400
# The largest file that the worker can write, also with free quota.
FILE_LIMIT = 64 * MIB
GUARD_SECONDS = 0.1
WALK_EVERY = 5
START_SECONDS = 120.0
# How long the app waits for the output that a frame counts.
_OUTPUT_WAIT_SECONDS = 0.5
_EXIT_WAIT_SECONDS = 2.0
_CHUNK = 65536
_SIGNAL_BASE = 128
# Linux: MAKE_PROCESS_CPUCLOCK(pid, CPUCLOCK_SCHED). glibc computes the
# clock ID of clock_getcpuclockid(3) in the same way; Python has no wrapper.
_CPUCLOCK_SCHED = 2
_START_OUTPUT_BYTES = 16 * 1024
# The RLIMIT_NPROC slot of the helper that lowers RLIMIT_FSIZE.
FSIZE_HELPER_PROCESSES = 1
# The longest wait for the helper that lowers RLIMIT_FSIZE.
_HELPER_SECONDS = 2.0

type StopReason = str
# The handler of the calls of one invocation: the call frame to the JSON
# form of a tool result (``ToolResult.to_data``).
type CallHandler = Callable[[CallFrame], Awaitable[dict[str, Any]]]
NO_INVOCATION = "no_invocation"
# The most bytes of replies that wait in the write buffer of the channel. A
# worker that does not read its replies stops above it.
WRITE_BUFFER_CAP = 2 * MAX_FRAME
REPLY_BUFFER = "reply_buffer"


class WorkerStartError(RuntimeError):
    """The worker did not start. ``kind`` is ``import`` or ``start``.

    ``limit`` names the limit that stopped the start, if a limit did.
    """

    def __init__(
        self,
        kind: Literal["import", "start"],
        message: str,
        *,
        frame: ImportErrorFrame | None = None,
        stderr: bytes = b"",
        limit: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.frame = frame
        self.stderr = stderr
        self.limit = limit


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    """Everything that one worker start needs.

    ``tree`` is the working tree (``/repo``), ``run_tree`` the run folder
    (``/code`` and the protected files), ``build`` the environment build in
    force (``/env``, a real folder: ``EnvBuilder.current``).
    """

    agent_id: str
    uid: int
    tree: Path
    run_tree: RunTree
    build: Path
    wall_seconds: float
    cpu_seconds: float
    memory_mb: int
    processes: int
    idle_cpu_seconds: float
    output_bytes: int
    quota_bytes: int
    max_entries: int
    min_free_disk_bytes: int
    idle_seconds: float
    life_seconds: float
    life_invocations: int
    interpreter: str = SANDBOX_PYTHON
    entry: str = "agent:handle"
    # The argument of the entry function: ``dict`` or ``typed`` (agent.toml).
    invocation: str = "dict"
    start_seconds: float = START_SECONDS
    # The folders of the working tree that only the app writes (the brain
    # folder, TASK-66.18). Each one gets a read-only bind of itself over
    # ``/repo``: a mount point, so the worker cannot change, remove or
    # rename it. The folder must exist. A one-off worker runs on a copy of
    # the tree without them, so it has none.
    app_folders: tuple[str, ...] = ()
    # A one-off worker of ``code.test_invoke``
    # (``code/oneoff.py``): it runs one invocation, with the priority of a
    # one-off run (nice 19 and SCHED_IDLE, design-code-first 9.2). It keeps
    # the worker seccomp rule (no child process), so the process CPU clock
    # still counts all its CPU time.
    one_off: bool = False
    # The tasks of a command of a turn on the same outer UID (TASK-187):
    # ``sandbox.processes`` plus 2 for bwrap. RLIMIT_NPROC counts every task
    # of the UID, so the process limit of the worker holds this room too.
    # Without it, a command with many threads would starve the worker. The
    # guard stops a worker with more than ``processes`` threads, so the
    # worker cannot use this room itself.
    command_room: int = 0
    # The host memory guard (TASK-189, ``sandbox/host_guard.py``). Only a
    # one-off worker gets it: the guard never stops a live worker.
    memory_guard: HostMemoryGuard | None = None


def worker_tasks(processes: int) -> int:
    """The process limit of a worker with ``worker.processes`` threads,
    as the launcher sets it: one slot for the RLIMIT_FSIZE helper and two
    for bwrap. A command of a turn reserves this room (TASK-187)."""
    return processes + FSIZE_HELPER_PROCESSES + BWRAP_PROCESSES


@dataclass(slots=True)
class _Capture:
    """The output of one stream during one invocation."""

    limit: int
    data: bytearray = field(default_factory=bytearray)
    total: int = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.limit - len(self.data)
        if room > 0:
            self.data += chunk[:room]

    @property
    def cut(self) -> bool:
        return self.total > len(self.data)


@dataclass(slots=True)
class InvokeOutcome:
    """What one invocation produced on the worker side.

    ``frame`` is the ``result`` or ``error`` frame, or ``None`` when the
    worker stopped first: ``limit`` then names the stop reason.
    """

    frame: ResultFrame | ErrorFrame | None
    limit: str | None
    stdout: bytes
    stderr: bytes
    stdout_bytes: int
    stderr_bytes: int
    output_cut: bool
    wall_ms: float
    cpu_ms: float | None
    started_at: str
    ended_at: str


@dataclass(slots=True)
class _Active:
    invocation_id: str
    cpu0: int | None
    started: float
    started_at: str
    out: _Capture
    err: _Capture
    future: asyncio.Future[ResultFrame | ErrorFrame | None]
    # The call that waits for the invocation task, and its signal.
    call: CallFrame | None = None
    call_ready: asyncio.Event = field(default_factory=asyncio.Event)
    # True from the call frame until the app wrote its reply.
    in_call: bool = False


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _no_invocation() -> dict[str, Any]:
    message = "no invocation runs: a call must come from a running invocation"
    return {"ok": False, "error": {"code": NO_INVOCATION, "message": message}}


def cpu_ns(pid: int) -> int | None:
    """The process CPU clock of ``pid`` in nanoseconds, or ``None``."""
    clock = ((~pid) << 3) | _CPUCLOCK_SCHED
    try:
        return time.clock_gettime_ns(clock)
    except OSError:
        return None


def parent_pid(stat: str) -> int | None:
    """The parent PID (field 4) in the text of ``/proc/PID/stat``.

    Field 2 (comm) is in parentheses and can hold spaces and parentheses,
    so the fields after it start after the last ``)``.
    """
    _, close, rest = stat.rpartition(")")
    fields = rest.split()
    if not close or len(fields) < 2:  # noqa: PLR2004 - state and ppid
        return None
    try:
        return int(fields[1])
    except ValueError:
        return None


def _read_stat(pid: str) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None


def _child_map() -> dict[int, list[int]]:
    """The children of each process, from one scan of ``/proc``.

    The scan reads the parent PID in ``/proc/PID/stat`` of each process.
    It does not read ``/proc/PID/task/TID/children``: that file exists only
    with CONFIG_PROC_CHILDREN, and the HA OS kernel does not have it. One
    code path on all kernels keeps the tests true for HA OS.
    """
    found: dict[int, list[int]] = {}
    try:
        names = os.listdir("/proc")  # noqa: PTH208 - names only
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        text = _read_stat(name)
        ppid = None if text is None else parent_pid(text)
        if ppid is not None:
            found.setdefault(ppid, []).append(int(name))
    return found


def find_worker_pid(chain_pid: int) -> int | None:
    """The host PID of the worker process: the only grandchild of the chain
    process (outer bwrap, then bwrap as PID 1 of the namespace).

    The guard calls it each tick until it finds the PID. One call scans
    ``/proc`` once: a few hundred small reads in the app container.
    """
    tree = _child_map()
    inits = tree.get(chain_pid, [])
    if len(inits) != 1:
        return None
    workers = tree.get(inits[0], [])
    return workers[0] if len(workers) == 1 else None


def _exit_limit(code: int | None, stderr: bytes) -> str:
    """The limit that the exit of a dead worker names."""
    if code is not None and code < 0:
        code = _SIGNAL_BASE - code
    if code == _SIGNAL_BASE + signal.SIGXFSZ:
        return "file_size"
    if code == _SIGNAL_BASE + signal.SIGXCPU:
        return "cpu_limit"
    hint = hint_in(stderr)
    if hint == "memory":
        return "memory_limit"
    if hint in {"processes", "file_size"}:
        return hint
    return "worker_exit"


class Worker:
    """One worker process and its guard."""

    def __init__(
        self,
        runtime: Runtime,
        config: WorkerConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.runtime = runtime
        self.config = config
        self.id = secrets.token_hex(6)
        self.pid: int | None = None
        self.invocations = 0
        # ``clock`` gives the life and idle times (tests replace it). The
        # limits of one invocation use the monotonic clock.
        self._clock = clock
        self.started = clock()
        self.last_used = self.started
        self.stop_reason: StopReason | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._write: asyncio.WriteTransport | None = None
        self._reader: asyncio.StreamReader | None = None
        self._read_transport: asyncio.BaseTransport | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._active: _Active | None = None
        self._idle_cpu0: int | None = None
        self._ready: asyncio.Future[WorkerFrame | None] | None = None
        self._out_read = 0
        self._err_read = 0
        self._start_err = bytearray()
        self._gone = asyncio.Event()
        # The entry of the worker in the host memory guard (TASK-189).
        self._guarded: GuardedRun | None = None
        # Set after each chunk of output that the app reads.
        self._output = asyncio.Event()
        self._fsize: int | None = None
        # The hard RLIMIT_FSIZE of the worker as the app last set it. The
        # argv sets the first value.
        self._fsize_hard: int | None = min(FILE_LIMIT, max(config.quota_bytes, 0))
        self._fsize_warned = False
        # The task of the RLIMIT_FSIZE helper (as root). At most one runs.
        self._fsize_task: asyncio.Task[None] | None = None
        # True after the ``ready`` frame.
        self._is_ready = False

    # ------------------------------------------------------------ state

    @property
    def alive(self) -> bool:
        """True while the worker runs and no stop began."""
        return self.stop_reason is None and self._proc is not None

    @property
    def chain_pid(self) -> int | None:
        """The PID of the chain process (the outer bwrap) while it runs. The
        worker process and its children are below it (TASK-180)."""
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return None
        return proc.pid

    @property
    def busy(self) -> bool:
        """True while an invocation runs."""
        return self._active is not None

    @property
    def build(self) -> Path:
        """The environment build that the worker uses."""
        return self.config.build

    def due(self, now: float) -> bool:
        """True when the worker life is over (time or count)."""
        return (
            now - self.started >= self.config.life_seconds
            or self.invocations >= self.config.life_invocations
        )

    # ------------------------------------------------------------ start

    def argv(self, code_fd: int, seccomp_fd: int | None, channel: str) -> list[str]:
        """The launch chain of the worker."""
        cfg = self.config
        command = [
            cfg.interpreter,
            "-I",
            f"{CODE_DIR}/{FILE_NAME}",
            "--channel",
            channel,
            "--entry",
            cfg.entry,
            "--invocation",
            cfg.invocation,
        ]
        limits = Limits(
            cpu_seconds=WORKER_CPU_SECONDS,
            wall_seconds=cfg.wall_seconds,
            # One process: the address space limit bounds the whole worker.
            memory_bytes=cfg.memory_mb * MIB,
            # One more slot for the RLIMIT_FSIZE helper: it runs as the
            # outer UID of the worker, so RLIMIT_NPROC counts it too. The
            # launcher adds 2 for bwrap: processes + 3 in total, plus the
            # room of one command of a turn (``command_room``).
            processes=cfg.processes + FSIZE_HELPER_PROCESSES + cfg.command_room,
            file_bytes=min(FILE_LIMIT, max(cfg.quota_bytes, 0)),
            output_bytes=cfg.output_bytes,
        )
        binds = [(cfg.tree / name, f"{REPO_MOUNT}/{name}") for name in cfg.app_folders]
        return launch_argv(
            self.runtime,
            limits,
            cfg.uid,
            command,
            workspace=cfg.tree,
            code_fd=code_fd,
            code_name=FILE_NAME,
            seccomp_fd=seccomp_fd,
            ro_binds=((cfg.run_tree.code, CODE_MOUNT), (cfg.build, ENV_MOUNT)),
            priority="idle" if cfg.one_off else "worker",
            workspace_mount=REPO_MOUNT,
            file_binds=tuple(binds),
            extra_env=WORKER_ENV,
        )

    async def start(self) -> None:
        """Start the worker and wait for ``ready``.

        Raise ``WorkerStartError``: ``import`` when the entry function does
        not import, else ``start``.
        """
        cfg = self.config
        # A tree over its quota stops each new worker at the first walk of
        # the guard. Check it before the spawn, so that no invocation runs
        # and the worker does not start and stop on each event (TASK-87).
        total, count = await asyncio.to_thread(
            usage, cfg.tree, cfg.max_entries, cfg.app_folders
        )
        reason = self._tree_limit(total, count)
        if reason is not None:
            await self.stop(reason)
            msg = (
                f"the worker stopped before it was ready ({reason}): the "
                "working tree is over its quota; remove files to start again"
            )
            raise WorkerStartError("start", msg, limit=reason)
        await self._spawn()
        try:
            async with asyncio.timeout(cfg.start_seconds):
                first = await self._ready_frame()
        except TimeoutError:
            await self.stop("start_timeout")
            msg = f"the worker sent no ready frame in {cfg.start_seconds:.0f} s"
            raise WorkerStartError(
                "start", msg, stderr=self._start_stderr(), limit="start_timeout"
            ) from None
        if isinstance(first, ImportErrorFrame):
            await self.stop("import_error")
            msg = f"the entry function does not import: {first.exc_type}"
            raise WorkerStartError(
                "import", msg, frame=first, stderr=self._start_stderr()
            )
        if not isinstance(first, ReadyFrame):
            reason = self.stop_reason or "worker_exit"
            await self.stop(reason)
            text = self._start_stderr().decode("utf-8", "replace")
            msg = f"the worker stopped before it was ready ({reason}): {text[-2000:]}"
            raise WorkerStartError(
                "start", msg, stderr=self._start_stderr(), limit=reason
            )
        assert self._proc is not None  # noqa: S101 - set by _spawn
        if self.pid is None:
            self._find_pid()
        cpu = cpu_ns(self.pid) if self.pid is not None else None
        if cpu is None:
            await self.stop("no_cpu_clock")
            msg = "cannot find the worker process to meter its CPU time"
            raise WorkerStartError("start", msg)
        # The start CPU check runs here once more: the import can end
        # between two guard ticks.
        if cpu > cfg.cpu_seconds * 1e9:
            await self.stop("start_cpu")
            msg = "the worker stopped before it was ready (start_cpu)"
            raise WorkerStartError(
                "start", msg, stderr=self._start_stderr(), limit="start_cpu"
            )
        self._idle_cpu0 = cpu
        self._is_ready = True
        self.started = self._clock()
        self.last_used = self.started

    async def _ready_frame(self) -> WorkerFrame | None:
        assert self._ready is not None  # noqa: S101 - set by _spawn
        return await self._ready

    async def _spawn(self) -> None:
        """Start the launch chain with the channel, and the reader tasks."""
        cfg = self.config
        for folder in (cfg.tree, cfg.run_tree.code, cfg.build):
            check_workspace(folder)
        loop = asyncio.get_running_loop()
        filter_bytes = seccomp_filter(worker=True) if self.runtime.seccomp else None
        worker_read, app_write = os.pipe()
        app_read, worker_write = os.pipe()
        fds = [worker_read, worker_write]
        try:
            code_fd = data_fd(BOOTSTRAP_CODE.encode())
            fds.append(code_fd)
            seccomp_fd = None
            if filter_bytes is not None:
                seccomp_fd = data_fd(filter_bytes)
                fds.append(seccomp_fd)
            argv = self.argv(code_fd, seccomp_fd, f"{worker_write},{worker_read}")
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={"PATH": self.runtime.chain_path or CHAIN_PATH},
                    start_new_session=True,
                    pass_fds=tuple(fds),
                    limit=_CHUNK,
                )
            except OSError as err:
                os.close(app_read)
                os.close(app_write)
                msg = f"cannot start the worker: {err}"
                raise WorkerStartError("start", msg) from err
        finally:
            for fd in fds:
                os.close(fd)
        guard = self.config.memory_guard
        proc = self._proc
        if guard is not None and self.config.one_off and proc is not None:
            self._guarded = guard.add(proc.pid, lambda: proc.returncode is None)
        self._reader = asyncio.StreamReader(limit=_CHUNK)
        self._read_transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(self._reader),  # type: ignore[arg-type]
            os.fdopen(app_read, "rb", buffering=0),
        )
        write_transport, _ = await loop.connect_write_pipe(
            asyncio.Protocol, os.fdopen(app_write, "wb", buffering=0)
        )
        self._write = write_transport
        self._ready = loop.create_future()
        self._tasks = [
            loop.create_task(self._read_frames()),
            loop.create_task(self._drain(self._proc.stdout, number=1)),
            loop.create_task(self._drain(self._proc.stderr, number=2)),
            loop.create_task(self._watch_exit()),
            # The guard runs from the spawn on, so the import of the entry
            # function has the same limits as an invocation (review-66.4 B1).
            loop.create_task(self._guard()),
        ]

    def _start_stderr(self) -> bytes:
        return strip_keyring_line(bytes(self._start_err))

    # ------------------------------------------------------------ invoke

    async def invoke(
        self,
        invocation_id: str,
        data: dict[str, Any],
        calls: CallHandler | None = None,
    ) -> InvokeOutcome:
        """Run one invocation and wait for its frame, at most the wall time.

        ``calls`` handles each call frame of the invocation, in this task.
        Without it, each call gets ``no_invocation``. A limit stops the
        worker; the outcome then has no frame and names the limit. A cancel
        stops the worker too, and the cancel goes on.
        """
        if not self.alive or self._active is not None or self._write is None:
            msg = "the worker is not ready for an invocation"
            raise RuntimeError(msg)
        cfg = self.config
        loop = asyncio.get_running_loop()
        frame_bytes = encode(
            {"type": "invoke", "id": invocation_id, "invocation": data}
        )
        active = _Active(
            invocation_id,
            cpu_ns(self.pid) if self.pid else None,
            time.monotonic(),
            _now(),
            _Capture(cfg.output_bytes),
            _Capture(cfg.output_bytes),
            loop.create_future(),
        )
        self._active = active
        self.invocations += 1
        frame: ResultFrame | ErrorFrame | None = None
        try:
            self._write.write(frame_bytes)
            try:
                async with asyncio.timeout(cfg.wall_seconds):
                    frame = await self._serve(active, calls)
            except TimeoutError:
                await self.stop("timeout")
                frame = None
            if frame is not None:
                await self._wait_output(frame)
        except asyncio.CancelledError:
            await asyncio.shield(self.stop("cancelled"))
            raise
        finally:
            ended = time.monotonic()
            cpu1 = cpu_ns(self.pid) if self.pid else None
            self._active = None
            self._idle_cpu0 = cpu1 if cpu1 is not None else self._idle_cpu0
            self.last_used = self._clock()
        cpu_ms = None
        if active.cpu0 is not None and cpu1 is not None:
            cpu_ms = (cpu1 - active.cpu0) / 1e6
        return InvokeOutcome(
            frame=frame,
            limit=None if frame is not None else (self.stop_reason or "stopped"),
            stdout=bytes(active.out.data),
            stderr=bytes(active.err.data),
            stdout_bytes=active.out.total,
            stderr_bytes=active.err.total,
            output_cut=active.out.cut or active.err.cut,
            wall_ms=(ended - active.started) * 1000,
            cpu_ms=cpu_ms,
            started_at=active.started_at,
            ended_at=_now(),
        )

    async def _serve(
        self, active: _Active, calls: CallHandler | None
    ) -> ResultFrame | ErrorFrame | None:
        """Wait for the frame of the invocation, and run each call on the way.

        The call runs in this task. When the worker stops during a call, the
        call is cancelled: the executor records the end of its audit row.
        """
        while True:
            signal_task = asyncio.ensure_future(active.call_ready.wait())
            waiters: set[asyncio.Future[Any]] = {active.future, signal_task}
            try:
                await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            finally:
                signal_task.cancel()
            if active.future.done():
                return active.future.result()
            active.call_ready.clear()
            call, active.call = active.call, None
            if call is None:
                continue
            if calls is None:
                reply = _no_invocation()
            else:
                handler = asyncio.ensure_future(calls(call))
                both: set[asyncio.Future[Any]] = {active.future, handler}
                try:
                    await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    if not handler.done():
                        handler.cancel()
                        # Wait for the end of the cancel. ``asyncio.wait``
                        # does not raise the cancel of the handler, but it
                        # passes on a cancel of this task.
                        await asyncio.wait({handler})
                if not handler.done() or handler.cancelled():
                    return active.future.result()
                reply = self._handler_reply(handler)
            self._reply(call.seq, reply)
            active.in_call = False

    def _handler_reply(self, handler: asyncio.Future[dict[str, Any]]) -> dict[str, Any]:
        """The reply of a finished call handler. A failure of the app side
        becomes the error ``call_failed``; the invocation goes on."""
        error = handler.exception()
        if error is None:
            return handler.result()
        _LOG.error(
            "code agent %s: worker %s: a call failed in the app",
            self.config.agent_id,
            self.id,
            exc_info=error,
        )
        message = "the call failed in the app"
        return {"ok": False, "error": {"code": "call_failed", "message": message}}

    def _reply(self, seq: int, reply: dict[str, Any]) -> None:
        """Write one reply. Stop the worker when its replies pile up."""
        write = self._write
        if write is None or not self.alive:
            return
        write.write(call_result(seq, reply))
        size = write.get_write_buffer_size()
        if size > WRITE_BUFFER_CAP:
            _LOG.warning(
                "code agent %s: worker %s: %d bytes of replies wait; the cap is %d",
                self.config.agent_id,
                self.id,
                size,
                WRITE_BUFFER_CAP,
            )
            self._stop_soon(REPLY_BUFFER)

    async def _wait_output(self, frame: ResultFrame | ErrorFrame) -> None:
        """Wait until the app read the output that the frame counts."""

        def done() -> bool:
            return (
                self._out_read >= frame.stdout_bytes
                and self._err_read >= frame.stderr_bytes
            )

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_OUTPUT_WAIT_SECONDS):
                while not done():
                    self._output.clear()
                    await self._output.wait()

    # ------------------------------------------------------------ stop

    async def stop(self, reason: StopReason) -> None:
        """Stop the worker. The first reason stays. Idempotent."""
        if self.stop_reason is None:
            self.stop_reason = reason
            if reason not in {"idle", "replaced", "stopped", "cancelled"}:
                _LOG.info(
                    "code agent %s: worker %s stops (%s)",
                    self.config.agent_id,
                    self.id,
                    reason,
                )
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
        active = self._active
        if active is not None and not active.future.done():
            active.future.set_result(None)
        if self._ready is not None and not self._ready.done():
            self._ready.set_result(None)
        if proc is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(proc.wait()), _EXIT_WAIT_SECONDS)
        current = asyncio.current_task()
        if self._fsize_task is not None and not self._fsize_task.done():
            self._fsize_task.cancel()
        for task in self._tasks:
            if task is not current and not task.done():
                task.cancel()
        for transport in (self._write, self._read_transport):
            if transport is not None:
                transport.close()
        if self._guarded is not None and self.config.memory_guard is not None:
            self.config.memory_guard.remove(self._guarded)
        self._gone.set()

    def _exit_reason(self, code: int | None, stderr: bytes) -> StopReason:
        """The stop reason of a dead worker: ``host_memory`` when the host
        memory guard stopped it (TASK-189), else ``_exit_limit``."""
        if self._guarded is not None and self._guarded.stopped:
            return "host_memory"
        return _exit_limit(code, stderr)

    def _stop_soon(self, reason: StopReason) -> None:
        """Start a stop from a callback or a task of the worker itself."""
        if self.stop_reason is None:
            self.stop_reason = reason
            _LOG.info(
                "code agent %s: worker %s stops (%s)",
                self.config.agent_id,
                self.id,
                reason,
            )
        task = asyncio.get_running_loop().create_task(self.stop(reason))
        self._tasks.append(task)

    # ------------------------------------------------------------ tasks

    async def _read_frames(self) -> None:
        assert self._reader is not None  # noqa: S101 - set before the task
        while True:
            try:
                frame = await read_frame(self._reader)
            except FrameError as err:
                _LOG.warning(
                    "code agent %s: worker %s: %s", self.config.agent_id, self.id, err
                )
                self._stop_soon(err.limit)
                return
            if frame is None:
                await self._on_eof()
                return
            if self._ready is not None and not self._ready.done():
                self._ready.set_result(frame)
                continue
            active = self._active
            if isinstance(frame, CallFrame):
                if not self._on_call(frame, active):
                    self._stop_soon("protocol")
                    return
                continue
            if (
                isinstance(frame, ResultFrame | ErrorFrame)
                and active is not None
                and frame.id == active.invocation_id
                and not active.future.done()
            ):
                active.future.set_result(frame)
                continue
            self._stop_soon("protocol")
            return

    def _on_call(self, frame: CallFrame, active: _Active | None) -> bool:
        """Take one call frame. Return False on a protocol error."""
        if active is None or active.future.done():
            # No invocation runs. The library checks its flag first under
            # its lock, so only a raw frame gets here.
            return False
        if active.in_call:
            return False
        active.in_call = True
        active.call = frame
        active.call_ready.set()
        return True

    async def _on_eof(self) -> None:
        """The worker closed the channel: it died."""
        if self.stop_reason is not None:
            return
        proc = self._proc
        code = None
        if proc is not None:
            with contextlib.suppress(TimeoutError):
                code = await asyncio.wait_for(
                    asyncio.shield(proc.wait()), _EXIT_WAIT_SECONDS
                )
        stderr = bytes(self._active.err.data) if self._active else b""
        self._stop_soon(self._exit_reason(code, stderr + bytes(self._start_err)))

    async def _watch_exit(self) -> None:
        assert self._proc is not None  # noqa: S101 - set before the task
        await self._proc.wait()
        # Let the frame reader see the end of the channel first.
        await asyncio.sleep(0.05)
        if self.stop_reason is None:
            self._stop_soon(self._exit_reason(self._proc.returncode, b""))

    async def _drain(self, reader: asyncio.StreamReader | None, *, number: int) -> None:
        """Read one output stream for the whole life of the worker.

        A full pipe would block the worker, so the app always reads. Output
        during an invocation goes to its record, up to the limit. Output
        before ``ready`` goes to the start error text. Other output is
        dropped.
        """
        if reader is None:
            return
        first = number == 2  # noqa: PLR2004 - stderr
        while chunk := await reader.read(_CHUNK):
            if first:
                # The line of "keyctl session -" is not output of the code.
                chunk = strip_keyring_line(chunk)
                first = False
            if number == 1:
                self._out_read += len(chunk)
            else:
                self._err_read += len(chunk)
            self._output.set()
            active = self._active
            if active is not None:
                (active.out if number == 1 else active.err).add(chunk)
            elif not self._is_ready and number == 2:  # noqa: PLR2004 - stderr
                room = _START_OUTPUT_BYTES - len(self._start_err)
                if room > 0:
                    self._start_err += chunk[:room]

    async def _guard(self) -> None:
        cfg = self.config
        ticks = 0
        cpu_limit = cfg.cpu_seconds * 1e9
        idle_limit = cfg.idle_cpu_seconds * 1e9
        while self.alive:
            await asyncio.sleep(GUARD_SECONDS)
            ticks += 1
            if await asyncio.to_thread(free_disk, cfg.tree) < cfg.min_free_disk_bytes:
                self._stop_soon("disk_space")
                return
            pid = self.pid if self.pid is not None else self._find_pid()
            now = cpu_ns(pid) if pid else None
            active = self._active
            if now is not None:
                if not self._is_ready:
                    # The CPU clock counts from the process start: all of it
                    # is CPU time of the start.
                    if now > cpu_limit:
                        self._stop_soon("start_cpu")
                        return
                elif active is not None:
                    if active.cpu0 is not None and now - active.cpu0 > cpu_limit:
                        self._stop_soon("cpu_limit")
                        return
                elif self._idle_cpu0 is not None and now - self._idle_cpu0 > idle_limit:
                    self._stop_soon("idle_cpu")
                    return
            threads = thread_count(pid) if pid else None
            if threads is not None and threads > cfg.processes:
                # The kernel limit also holds the room of a command
                # (``command_room``): the worker must not take it.
                self._stop_soon("processes")
                return
            if ticks % WALK_EVERY:
                continue
            total, count = await asyncio.to_thread(
                usage, cfg.tree, cfg.max_entries, cfg.app_folders
            )
            reason = self._tree_limit(total, count)
            if reason is not None:
                self._stop_soon(reason)
                return
            self._set_fsize(min(FILE_LIMIT, cfg.quota_bytes - total))

    def _tree_limit(self, total: int, count: int) -> StopReason | None:
        """The limit of the tree that ``total`` bytes and ``count``
        entries pass, or ``None``."""
        cfg = self.config
        if count > cfg.max_entries:
            return "workspace_entries"
        if total > cfg.quota_bytes:
            return "workspace_quota"
        return None

    def _find_pid(self) -> int | None:
        """Find the host PID of the worker process and set ``pid``.

        The guard calls it each tick until it finds the PID. Before that,
        the argv limits (RLIMIT_FSIZE at the whole quota) and the disk and
        quota checks of the guard still apply.
        """
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return None
        pid = find_worker_pid(proc.pid)
        if pid is None or cpu_ns(pid) is None:
            return None
        self.pid = pid
        return pid

    def _set_fsize(self, value: int) -> None:
        """Set RLIMIT_FSIZE of the worker to ``value`` (soft and hard).

        The app has no CAP_SYS_RESOURCE (Docker drops it), so as root its own
        ``prlimit(2)`` on a worker of another UID fails. A helper on the
        outer UID of the worker (``setpriv`` and ``prlimit``, as in the launch
        chain) may change the limits of a process of the same UID, but the
        kernel refuses a higher hard limit. So the limit only falls: after
        the quota frees, it stays down until the next worker start
        (review-66.4). The quota walk and the disk guard still apply.

        The helper runs in its own task (``_lower_fsize``), and the guard
        does not wait for it. At most one helper runs at a time. While one
        runs, a new value is dropped: the next quota walk sends the value
        again, or a lower one (re-review-66.4 S1).

        Without root (development only) the app and the worker share the
        UID: the app lowers both limits, and only the soft limit can rise.
        """
        pid = self.pid
        value = max(value, 0)
        if pid is None or value == self._fsize or not self.alive:
            return
        if self.runtime.as_root and self._fsize_hard is not None:
            if value >= self._fsize_hard:
                return
            if self._fsize_task is None or self._fsize_task.done():
                self._fsize_task = asyncio.get_running_loop().create_task(
                    self._lower_fsize(pid, value)
                )
            return
        try:
            resource.prlimit(pid, resource.RLIMIT_FSIZE, (value, value))
        except PermissionError:
            try:
                _, hard = resource.prlimit(pid, resource.RLIMIT_FSIZE)
                soft = value if hard == resource.RLIM_INFINITY else min(value, hard)
                resource.prlimit(pid, resource.RLIMIT_FSIZE, (soft, hard))
            except OSError:
                return
        except ProcessLookupError, OSError:
            return
        self._fsize = value

    async def _lower_fsize(self, pid: int, value: int) -> None:
        """The task of one helper: lower the limit and record the value."""
        if await self._helper_fsize(pid, value):
            self._fsize = self._fsize_hard = value

    async def _helper_fsize(self, pid: int, value: int) -> bool:
        """Lower RLIMIT_FSIZE of ``pid`` with a helper on the worker UID."""
        uid = self.config.uid
        argv = [
            "setpriv",
            f"--reuid={uid}",
            f"--regid={uid}",
            "--clear-groups",
            "--inh-caps=-all",
            "--",
            "prlimit",
            f"--pid={pid}",
            f"--fsize={value}:{value}",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env={"PATH": self.runtime.chain_path or CHAIN_PATH},
            )
        except OSError as exc:
            err, ok = str(exc).encode(), False
        else:
            try:
                # A hung helper must not hold the one helper slot.
                async with asyncio.timeout(_HELPER_SECONDS):
                    _, err = await proc.communicate()
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
                err, ok = b"the helper did not end in time", False
            except asyncio.CancelledError:
                # The worker stops: the helper must not outlive it.
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                raise
            else:
                ok = proc.returncode == 0
        if not ok and not self._fsize_warned:
            # Once per worker. The worker keeps running: the argv limit, the
            # quota walk and the disk guard stay in force.
            self._fsize_warned = True
            _LOG.warning(
                "code agent %s: worker %s: cannot lower the file size limit: %s",
                self.config.agent_id,
                self.id,
                err.decode("utf-8", "replace").strip()[:300],
            )
        return ok

    async def wait_gone(self) -> None:
        """Wait until the worker stopped. For tests."""
        await self._gone.wait()
