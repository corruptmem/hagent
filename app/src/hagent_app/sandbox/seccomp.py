"""The seccomp filter of the code sandbox (design section 19.1).

Terms:

- **seccomp**: a kernel filter that allows or blocks system calls.
- **BPF**: the small program language of a seccomp filter. bwrap loads a
  classic BPF program from a file descriptor (``--seccomp FD``).

The filter has two parts:

1. A prefix (this module). It blocks new user namespaces, which bwrap
   ``--disable-userns`` cannot do in a container (Docker mounts
   ``/proc/sys`` read-only). It also blocks the keyring calls, ``fallocate``
   with a mode, and other calls that data code does not need
   (``userns_prefix``).
2. The network filter of pydantic-ai-harness (``NETWORK_FILTER_BASE64``).
   It blocks sockets other than ``AF_UNIX`` and kills the process on an
   unknown architecture.

The harness filter is in a private module. ``app/pyproject.toml`` pins the
harness version, and ``test_sandbox.py`` checks that the filter loads. The
import is lazy and has no fallback: without the filter, ``seccomp_filter``
raises and no sandbox starts (fail closed).
"""

from __future__ import annotations

import base64
import struct

# The audit architecture values.
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
# System calls that fail with EPERM in the sandbox. Code for data analysis
# does not need them, and each one is kernel attack surface (review-36 N1,
# M3). The keyring calls would share data between runs through the session
# keyring.
DENIED: dict[str, dict[str, int]] = {
    "x86_64": {
        "unshare": 272,
        "keyctl": 250,
        "add_key": 248,
        "request_key": 249,
        "bpf": 321,
        "perf_event_open": 298,
        "userfaultfd": 323,
        "modify_ldt": 154,
        "kexec_load": 246,
        "kexec_file_load": 320,
        "open_by_handle_at": 304,
        "fanotify_init": 300,
        "open_tree": 428,
        "move_mount": 429,
        "fsopen": 430,
        "fsconfig": 431,
        "fsmount": 432,
        "fspick": 433,
        "mount_setattr": 442,
        # Memory files are outside RLIMIT_AS and can be parked in a socket
        # (review-36b M1-a). libffi falls back to other allocators.
        "memfd_create": 319,
        "memfd_secret": 447,
        # SysV IPC: a detached shared memory segment keeps its pages
        # outside RLIMIT_AS until the IPC namespace ends, and a worker
        # namespace lives for hours (review-66.4 B2). Message queues and
        # semaphores are the same class of kernel object.
        "shmget": 29,
        "shmat": 30,
        "shmctl": 31,
        "shmdt": 67,
        "semget": 64,
        "semop": 65,
        "semctl": 66,
        "semtimedop": 220,
        "msgget": 68,
        "msgsnd": 69,
        "msgrcv": 70,
        "msgctl": 71,
    },
    "aarch64": {
        "unshare": 97,
        "keyctl": 219,
        "add_key": 217,
        "request_key": 218,
        "bpf": 280,
        "perf_event_open": 241,
        "userfaultfd": 282,
        "kexec_load": 104,
        "kexec_file_load": 294,
        "open_by_handle_at": 265,
        "fanotify_init": 262,
        "open_tree": 428,
        "move_mount": 429,
        "fsopen": 430,
        "fsconfig": 431,
        "fsmount": 432,
        "fspick": 433,
        "mount_setattr": 442,
        "memfd_create": 279,
        "memfd_secret": 447,
        # SysV IPC (asm-generic/unistd.h).
        "msgget": 186,
        "msgctl": 187,
        "msgrcv": 188,
        "msgsnd": 189,
        "semget": 190,
        "semctl": 191,
        "semtimedop": 192,
        "semop": 193,
        "shmget": 194,
        "shmctl": 195,
        "shmat": 196,
        "shmdt": 197,
    },
}
# The worker-only rule (design-code-first 9.4): a worker is one process
# with threads, so it refuses each call that makes a new process. aarch64
# has no fork and no vfork call: glibc uses clone there.
WORKER_DENIED: dict[str, dict[str, int]] = {
    "x86_64": {"fork": 57, "vfork": 58},
    "aarch64": {},
}
# clone (flags in args[0]), clone3 and fallocate (mode in args[1]).
_SPECIAL = {"x86_64": (56, 435, 285), "aarch64": (220, 435, 47)}
_CLONE_NEWUSER = 0x10000000
_CLONE_THREAD = 0x00010000
_LD_ABS, _JEQ, _JSET, _RET = 0x20, 0x15, 0x45, 0x06
_EPERM, _ENOSYS = 0x00050000 | 1, 0x00050000 | 38
# struct seccomp_data: nr at 0, arch at 4, args[0] at 16, args[1] at 24
# (low 32 bits on a little-endian system).
_OFF_NR, _OFF_ARCH, _OFF_ARG0, _OFF_ARG1 = 0, 4, 16, 24

type _Ins = tuple[int, str | int, str | int, int]


class SeccompUnavailableError(RuntimeError):
    """The harness filter cannot be loaded. No sandbox may start."""


def userns_prefix(*, worker: bool = False) -> bytes:
    """The BPF prefix that runs before the harness filter.

    For each known architecture it:

    - fails each call in ``DENIED`` with ``EPERM``;
    - fails ``clone`` with ``CLONE_NEWUSER`` with ``EPERM``;
    - fails ``clone3`` with ``ENOSYS`` (classic BPF cannot read its flags,
      which are in memory; glibc then falls back to ``clone``);
    - fails ``fallocate`` with a mode other than 0 with ``EPERM``. A mode
      such as ``FALLOC_FL_KEEP_SIZE`` takes disk blocks and leaves the file
      size at 0. Mode 0 changes the size, so the quota sees it.

    With ``worker`` (the worker of a code agent, design-code-first 9.4), it
    also fails ``fork``, ``vfork`` and ``clone`` without ``CLONE_THREAD``
    with ``EPERM``. A thread start still works: glibc tries ``clone3``,
    gets ``ENOSYS``, and falls back to ``clone`` with ``CLONE_THREAD``.

    The label ``next`` is the first instruction of the harness filter.
    """
    prog: list[_Ins | str] = [(_LD_ABS, 0, 0, _OFF_ARCH)]
    prog += [(_JEQ, arch, 0, audit) for arch, audit in _AUDIT_ARCH.items()]
    # An unknown architecture: the harness filter kills the process.
    prog.append((_JEQ, "next", "next", 0))
    for arch in _AUDIT_ARCH:
        clone, clone3, fallocate = _SPECIAL[arch]
        prog += [arch, (_LD_ABS, 0, 0, _OFF_NR)]
        denied = dict(DENIED[arch])
        if worker:
            denied |= WORKER_DENIED[arch]
        prog += [(_JEQ, "eperm", 0, nr) for nr in denied.values()]
        prog += [
            (_JEQ, "enosys", 0, clone3),
            (_JEQ, f"{arch}.clone", 0, clone),
            (_JEQ, f"{arch}.fallocate", "next", fallocate),
            f"{arch}.clone",
            (_LD_ABS, 0, 0, _OFF_ARG0),
        ]
        if worker:
            prog += [
                (_JSET, "eperm", f"{arch}.thread", _CLONE_NEWUSER),
                f"{arch}.thread",
                (_JSET, "next", "eperm", _CLONE_THREAD),
            ]
        else:
            prog.append((_JSET, "eperm", "next", _CLONE_NEWUSER))
        prog += [
            f"{arch}.fallocate",
            (_LD_ABS, 0, 0, _OFF_ARG1),
            (_JEQ, "next", "eperm", 0),
        ]
    prog += ["eperm", (_RET, 0, 0, _EPERM), "enosys", (_RET, 0, 0, _ENOSYS), "next"]
    labels: dict[str, int] = {}
    ins: list[_Ins] = []
    for item in prog:
        if isinstance(item, str):
            labels[item] = len(ins)
        else:
            ins.append(item)

    def off(target: str | int, index: int) -> int:
        value = target if isinstance(target, int) else labels[target] - index - 1
        if not 0 <= value <= 255:  # noqa: PLR2004 - the BPF jump field is 8 bits
            msg = f"a BPF jump of {value} instructions does not fit"
            raise ValueError(msg)
        return value

    return b"".join(
        struct.pack("<HBBI", code, off(jt, i), off(jf, i), k)
        for i, (code, jt, jf, k) in enumerate(ins)
    )


def harness_filter() -> bytes:
    """The network filter of pydantic-ai-harness. Raise if it is missing."""
    try:
        from pydantic_ai_harness.bubblewrap_sandbox._seccomp import (  # noqa: PLC0415 - pinned private module
            NETWORK_FILTER_BASE64,
        )
    except ImportError as err:
        msg = f"the seccomp filter of pydantic-ai-harness is missing: {err}"
        raise SeccompUnavailableError(msg) from err
    data = base64.b64decode(NETWORK_FILTER_BASE64)
    if not data or len(data) % 8:
        msg = "the seccomp filter of pydantic-ai-harness is not a BPF program"
        raise SeccompUnavailableError(msg)
    return data


def seccomp_filter(*, worker: bool = False) -> bytes:
    """The full filter: the user namespace prefix, then the harness filter.

    ``worker`` adds the worker-only rule (``userns_prefix``).
    """
    return userns_prefix(worker=worker) + harness_filter()
