"""Spike task-66.1: the host side of a warm worker.

It runs in the app container as root, with the app interpreter
(``/opt/venv/bin/python``). It uses the production launcher unchanged:
``launch_argv`` builds the chain (choom, nice, chrt, keyctl, setpriv,
prlimit, bwrap) and ``seccomp_filter`` gives the filter. Only the start
differs: this module passes two pipes at fds 3 and 4 and keeps the chain
running.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import signal
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from hagent_app.sandbox.launcher import (
    CODE_DIR,
    MIB,
    Limits,
    Runtime,
    launch_argv,
)
from hagent_app.sandbox.seccomp import seccomp_filter

HERE = Path(__file__).resolve().parent
TICK_NS = 1_000_000_000 // os.sysconf("SC_CLK_TCK")
_SPAWN = threading.Lock()
STDERR_KEEP = 65536

# Reserve fds 3 and 4 at import, so that no other file takes them. The
# spawn puts the pipe ends there for the time of the fork, then puts
# /dev/null back.
for _want in (3, 4):
    with contextlib.suppress(OSError):
        os.fstat(_want)
        continue
    _fd = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
    if _fd != _want:
        os.dup2(_fd, _want, inheritable=False)
        os.close(_fd)

PY313 = "/usr/bin/python3"
PY314 = "/usr/local/bin/python3.14"


def _data_fd(data: bytes) -> int:
    with tempfile.TemporaryFile() as handle:
        handle.write(data)
        handle.flush()
        fd = os.dup(handle.fileno())
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def _children(pid: int) -> list[int]:
    out: list[int] = []
    with contextlib.suppress(OSError):
        for task in Path(f"/proc/{pid}/task").iterdir():
            with contextlib.suppress(OSError):
                text = (task / "children").read_text()
                out += [int(p) for p in text.split()]
    return out


def descendants(pid: int) -> list[int]:
    seen: list[int] = []
    todo = [pid]
    while todo:
        p = todo.pop()
        kids = _children(p)
        seen += kids
        todo += kids
    return seen


_librt = ctypes.CDLL(None, use_errno=True)


class _Timespec(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]


def clock_cpu_ns(pid: int) -> int | None:
    """The process CPU clock of another process (clock_getcpuclockid)."""
    clk = ctypes.c_int()
    if _librt.clock_getcpuclockid(pid, ctypes.byref(clk)) != 0:
        return None
    ts = _Timespec()
    if _librt.clock_gettime(clk, ctypes.byref(ts)) != 0:
        return None
    return ts.tv_sec * 1_000_000_000 + ts.tv_nsec


@dataclass
class CpuSample:
    """CPU time of the sandbox processes, three ways, in ns."""

    stat_ns: int = 0
    schedstat_ns: int = 0
    clock_ns: int = 0
    errors: list[str] = field(default_factory=list)


def sample_cpu(pids: list[int]) -> CpuSample:
    s = CpuSample()
    for pid in pids:
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            # utime, stime are fields 14, 15 (1-based); index 11, 12 here.
            s.stat_ns += (int(fields[11]) + int(fields[12])) * TICK_NS
        except (OSError, IndexError, ValueError) as err:
            s.errors.append(f"stat {pid}: {err}")
        try:
            for task in Path(f"/proc/{pid}/task").iterdir():
                s.schedstat_ns += int((task / "schedstat").read_text().split()[0])
        except (OSError, ValueError) as err:
            s.errors.append(f"schedstat {pid}: {err}")
        value = clock_cpu_ns(pid)
        if value is None:
            s.errors.append(f"clock {pid}: errno {ctypes.get_errno()}")
        else:
            s.clock_ns += value
    return s


def status_field(pid: int, name: str) -> int | None:
    with contextlib.suppress(OSError):
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith(name + ":"):
                return int(line.split()[1])
    return None


class WorkerError(RuntimeError):
    """The worker did not answer as the protocol says."""


class Worker:
    """One warm worker in the sandbox."""

    def __init__(  # noqa: PLR0913 - spike knobs
        self,
        *,
        python: str = PY314,
        preload: str = "",
        workspace: Path,
        outer_uid: int = 200001,
        limits: Limits | None = None,
        idle_class: bool = True,
        env_dir: str = "/opt/spike-env",
        extra_env: dict[str, str] | None = None,
        nice: int | None = None,
    ) -> None:
        self.nice = nice
        self.extra_env = extra_env or {}
        self.python = python
        self.preload = preload
        self.workspace = workspace
        self.outer_uid = outer_uid
        self.limits = limits or Limits(
            cpu_seconds=86400,
            wall_seconds=86400.0,
            memory_bytes=2048 * MIB,
            processes=8,
        )
        self.idle_class = idle_class
        self.runtime = Runtime(
            host_binds=((str(HERE / "agent"), "/code"), (env_dir, "/env")),
        )
        self.proc: subprocess.Popen[bytes] | None = None
        self.stderr = bytearray()
        self.stdout_bytes = 0
        self.info: dict[str, object] = {}
        self.start_seconds = 0.0
        self._rbuf = b""
        self.calls_answered = 0

    # --- start -----------------------------------------------------------
    def argv(self, code_fd: int, seccomp_fd: int) -> list[str]:
        command = [self.python, "-I", f"{CODE_DIR}/bootstrap.py", self.preload]
        argv = launch_argv(
            self.runtime,
            self.limits,
            self.outer_uid,
            command,
            workspace=self.workspace,
            code_fd=code_fd,
            code_name="bootstrap.py",
            seccomp_fd=seccomp_fd,
        )
        if self.extra_env:
            # More sandbox variables, before the "--" of bwrap.
            cut = len(argv) - 1 - argv[::-1].index("--")
            extra = [x for k, v in self.extra_env.items() for x in ("--setenv", k, v)]
            argv[cut:cut] = extra
        if self.nice is not None:
            # Another nice value in place of the production 19.
            argv[argv.index("nice") + 2] = str(self.nice)
        if not self.idle_class:
            # The "nice 19 only" variant: drop "chrt --idle 0" from the
            # production chain. The launcher stays unchanged.
            i = argv.index("chrt")
            del argv[i : i + 3]
        return argv

    def start(self, timeout: float = 120.0) -> float:
        self.workspace.mkdir(parents=True, exist_ok=True)
        os.chown(self.workspace, self.outer_uid, self.outer_uid)
        self.workspace.chmod(0o700)
        to_app_r, to_app_w = os.pipe()
        to_worker_r, to_worker_w = os.pipe()
        code_fd = _data_fd((HERE / "worker.py").read_bytes())
        seccomp_fd = _data_fd(seccomp_filter())
        argv = self.argv(code_fd, seccomp_fd)
        started = time.monotonic()
        with _SPAWN:
            # Fixed fd numbers: dup2 over the reserved fds 3 and 4.
            os.dup2(to_app_w, 3, inheritable=False)
            os.dup2(to_worker_r, 4, inheritable=False)
            try:
                self.proc = subprocess.Popen(  # noqa: S603 - fixed chain
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env={"PATH": self.runtime.chain_path},
                    start_new_session=True,
                    pass_fds=(3, 4, code_fd, seccomp_fd),
                )
            finally:
                null = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
                os.dup2(null, 3, inheritable=False)
                os.dup2(null, 4, inheritable=False)
                os.close(null)
        for fd in (to_app_w, to_worker_r, code_fd, seccomp_fd):
            os.close(fd)
        self.rfd, self.wfd = to_app_r, to_worker_w
        threading.Thread(target=self._drain_out, daemon=True).start()
        threading.Thread(target=self._drain_err, daemon=True).start()
        msg = self.recv(timeout)
        if msg is None or msg.get("type") != "ready":
            raise WorkerError(f"no ready frame: {msg!r} {self.stderr[-2000:]!r}")  # noqa: TRY003 - spike
        self.start_seconds = time.monotonic() - started
        self.info = msg["info"]
        return self.start_seconds

    def _drain_out(self) -> None:
        assert self.proc and self.proc.stdout  # noqa: S101 - spike
        while chunk := self.proc.stdout.read1(65536):
            self.stdout_bytes += len(chunk)

    def _drain_err(self) -> None:
        assert self.proc and self.proc.stderr  # noqa: S101 - spike
        while chunk := self.proc.stderr.read1(65536):
            if len(self.stderr) < STDERR_KEEP:
                self.stderr += chunk

    # --- frames ----------------------------------------------------------
    def send(self, obj: object) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode()
        data = struct.pack(">I", len(body)) + body
        view = memoryview(data)
        while view:
            view = view[os.write(self.wfd, view) :]

    def _read_exact(self, n: int, deadline: float) -> bytes | None:
        import select  # noqa: PLC0415

        while len(self._rbuf) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            ready, _, _ = select.select([self.rfd], [], [], left)
            if not ready:
                raise TimeoutError
            chunk = os.read(self.rfd, 1 << 20)
            if not chunk:
                return None
            self._rbuf += chunk
        out, self._rbuf = self._rbuf[:n], self._rbuf[n:]
        return out

    def recv(self, timeout: float = 60.0) -> dict | None:
        deadline = time.monotonic() + timeout
        head = self._read_exact(4, deadline)
        if head is None:
            return None
        (size,) = struct.unpack(">I", head)
        body = self._read_exact(size, deadline)
        return None if body is None else json.loads(body)

    def invoke(self, inv: dict, ident: str = "i", timeout: float = 60.0) -> dict:
        self.send({"type": "invoke", "id": ident, "invocation": inv})
        while True:
            msg = self.recv(timeout)
            if msg is None:
                raise WorkerError("worker closed the channel")  # noqa: TRY003 - spike
            if msg["type"] == "call":
                self.calls_answered += 1
                self.send(
                    {"type": "call_result", "seq": msg["seq"], "value": {"state": "1"}}
                )
                continue
            return msg

    # --- processes -------------------------------------------------------
    def sandbox_pids(self) -> list[int]:
        """The chain processes under the Popen PID, outermost first."""
        assert self.proc  # noqa: S101 - spike
        return [self.proc.pid, *descendants(self.proc.pid)]

    def worker_pid(self) -> int:
        """The Python process: the last descendant with the interpreter."""
        for pid in reversed(self.sandbox_pids()):
            with contextlib.suppress(OSError):
                exe = Path(f"/proc/{pid}/cmdline").read_bytes()
                if b"bootstrap.py" in exe:
                    return pid
        raise WorkerError("no worker process")  # noqa: TRY003 - spike

    def python_pids(self) -> list[int]:
        """The worker and its children (what the code runs)."""
        root = self.worker_pid()
        return [root, *descendants(root)]

    def stop(self) -> None:
        if self.proc is None:
            return
        with contextlib.suppress(OSError):
            os.close(self.wfd)
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(5)
        with contextlib.suppress(OSError):
            os.close(self.rfd)

    def kill(self) -> None:
        assert self.proc  # noqa: S101 - spike
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(5)
