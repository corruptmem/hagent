"""A bwrap sandbox launcher for spike task-34.

This is the shape that the app can adopt. It uses only the standard library,
plus the seccomp filter of pydantic-ai-harness (`NETWORK_FILTER_BASE64`) with
a short prefix that blocks new user namespaces.

The launch chain, outermost first:

1. `choom -n 1000`: the kernel OOM killer stops sandbox processes first.
2. `setpriv`: drop from root to the workspace UID, with no groups and no
   inheritable capabilities.
3. `prlimit`: CPU time, address space, process count, file size, open files
   and core size limits.
4. `bwrap`: new user, PID, IPC, UTS, network and cgroup namespaces. The
   separate read-only root file system is `/`. The workspace is the only
   writable bind. There is no `/proc`, because Docker masks paths in the
   container `/proc`, and the kernel then refuses a new procfs mount in a
   user namespace.

The caller enforces the wall time. It kills the process group of the chain.
`--die-with-parent` and the PID namespace then stop every sandbox process.
"""

from __future__ import annotations

import base64
import os
import signal
import struct
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

# A private module of pydantic-ai-harness 0.68. No fallback: without the
# filter the launcher must not start a sandbox (fail closed). The app must
# pin the harness version or copy the filter builder, with a test.
from pydantic_ai_harness.bubblewrap_sandbox._seccomp import NETWORK_FILTER_BASE64

# A classic BPF prefix that runs before the harness filter. It blocks new
# user namespaces, which bwrap --disable-userns cannot do in a container:
# unshare() fails with EPERM, clone() with CLONE_NEWUSER fails with EPERM,
# and clone3() fails with ENOSYS (its flags are in memory, which classic BPF
# cannot read; glibc then falls back to clone()). Every other call goes on
# to the harness filter, which checks the architecture again.
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
_NR = {"x86_64": (272, 56, 435), "aarch64": (97, 220, 435)}  # unshare, clone, clone3
_CLONE_NEWUSER = 0x10000000
_LD_ABS, _JEQ, _JSET, _RET = 0x20, 0x15, 0x45, 0x06
_EPERM, _ENOSYS = 0x00050000 | 1, 0x00050000 | 38


def _userns_prefix() -> bytes:
    """Return the BPF prefix. Labels: 'next' is the start of the harness filter."""
    prog: list[tuple[int, str | int, str | int, int] | str] = [(_LD_ABS, 0, 0, 4)]
    prog += [(_JEQ, arch, 0, audit) for arch, audit in _AUDIT_ARCH.items()]
    prog.append((_JEQ, "next", "next", 0))  # unknown arch: the harness kills it
    for arch, (unshare, clone, clone3) in _NR.items():
        prog += [
            arch,
            (_LD_ABS, 0, 0, 0),
            (_JEQ, "eperm", 0, unshare),
            (_JEQ, "enosys", 0, clone3),
            (_JEQ, 0, "next", clone),
            (_LD_ABS, 0, 0, 16),  # clone flags, low 32 bits of args[0]
            (_JSET, "eperm", "next", _CLONE_NEWUSER),
        ]
    prog += ["eperm", (_RET, 0, 0, _EPERM), "enosys", (_RET, 0, 0, _ENOSYS), "next"]
    labels: dict[str, int] = {}
    ins: list[tuple[int, str | int, str | int, int]] = []
    for item in prog:
        if isinstance(item, str):
            labels[item] = len(ins)
        else:
            ins.append(item)

    def off(target: str | int, index: int) -> int:
        return target if isinstance(target, int) else labels[target] - index - 1

    return b"".join(
        struct.pack("<HBBI", code, off(jt, i), off(jf, i), k)
        for i, (code, jt, jf, k) in enumerate(ins)
    )


def seccomp_filter() -> bytes:
    """Return the full filter: the user namespace prefix, then the harness filter."""
    return _userns_prefix() + base64.b64decode(NETWORK_FILTER_BASE64)


ROOTFS = Path("/opt/sandbox-root")
INNER_UID = 1000
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"


@dataclass(frozen=True)
class Limits:
    """Resource limits for one sandbox run."""

    cpu_seconds: int = 10
    memory_bytes: int = 1024 * 1024 * 1024
    processes: int = 64
    file_bytes: int = 64 * 1024 * 1024
    open_files: int = 256
    tmp_bytes: int = 64 * 1024 * 1024
    wall_seconds: float = 30.0


@dataclass(frozen=True)
class Result:
    """The outcome of one sandbox run."""

    exit_code: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool


def bwrap_argv(
    workspace: Path, command: list[str], limits: Limits, *, seccomp_fd: int | None
) -> list[str]:
    """Return the bwrap part of the launch chain."""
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
        str(ROOTFS),
        "/",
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
        "--bind",
        str(workspace),
        "/workspace",
        "--chdir",
        "/workspace",
        "--clearenv",
        "--setenv",
        "PATH",
        SANDBOX_PATH,
        "--setenv",
        "HOME",
        "/workspace",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "OPENBLAS_NUM_THREADS",
        "1",
        "--setenv",
        "OMP_NUM_THREADS",
        "1",
        "--setenv",
        "MPLBACKEND",
        "Agg",
    ]
    if seccomp_fd is not None:
        argv += ["--seccomp", str(seccomp_fd)]
    return [*argv, "--", *command]


def launch_argv(
    workspace: Path,
    outer_uid: int,
    command: list[str],
    limits: Limits,
    *,
    seccomp_fd: int | None,
) -> list[str]:
    """Return the full launch chain."""
    return [
        "choom",
        "-n",
        "1000",
        "--",
        "setpriv",
        f"--reuid={outer_uid}",
        f"--regid={outer_uid}",
        "--clear-groups",
        "--inh-caps=-all",
        # No --no-new-privs here: with it, AppArmor refuses the change to the
        # child profile when bwrap starts. bwrap sets no_new_privs itself
        # before it starts the command.
        "--",
        "prlimit",
        f"--cpu={limits.cpu_seconds}",
        f"--as={limits.memory_bytes}",
        f"--nproc={limits.processes}",
        f"--fsize={limits.file_bytes}",
        f"--nofile={limits.open_files}",
        "--core=0",
        "--",
        *bwrap_argv(workspace, command, limits, seccomp_fd=seccomp_fd),
    ]


def prepare_workspace(workspace: Path, outer_uid: int) -> None:
    """Create the workspace, owned by the workspace UID, mode 0700."""
    workspace.mkdir(parents=True, exist_ok=True)
    os.chown(workspace, outer_uid, outer_uid)
    workspace.chmod(0o700)


def run(
    workspace: Path,
    outer_uid: int,
    command: list[str],
    limits: Limits | None = None,
    *,
    seccomp: bool = True,
) -> Result:
    """Run `command` in the sandbox and wait for it, at most the wall time."""
    limits = limits or Limits()
    read_fd: int | None = None
    # seccomp=False exists only for the probe, to show the other layers.
    if seccomp:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, seccomp_filter())
        os.close(write_fd)
    argv = launch_argv(workspace, outer_uid, command, limits, seccomp_fd=read_fd)
    started = time.monotonic()
    # An empty environment: the app token never reaches the chain.
    proc = subprocess.Popen(  # noqa: S603
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        start_new_session=True,
        pass_fds=() if read_fd is None else (read_fd,),
    )
    if read_fd is not None:
        os.close(read_fd)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=limits.wall_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
    return Result(
        exit_code=proc.returncode,
        stdout=out.decode(errors="replace"),
        stderr=err.decode(errors="replace"),
        seconds=time.monotonic() - started,
        timed_out=timed_out,
    )
