"""The seccomp filter of the code sandbox (design section 19.1).

Terms:

- **seccomp**: a kernel filter that allows or blocks system calls.
- **BPF**: the small program language of a seccomp filter. bwrap loads a
  classic BPF program from a file descriptor (``--seccomp FD``).

The filter has two parts:

1. A prefix (this module) that blocks new user namespaces. bwrap
   ``--disable-userns`` cannot do this in a container, because Docker
   mounts ``/proc/sys`` read-only. ``unshare()`` fails with ``EPERM``,
   ``clone()`` with ``CLONE_NEWUSER`` fails with ``EPERM``, and
   ``clone3()`` fails with ``ENOSYS`` (classic BPF cannot read its flags,
   which are in memory; glibc then falls back to ``clone()``).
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

# The audit architecture values and the system call numbers of unshare,
# clone and clone3.
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
_NR = {"x86_64": (272, 56, 435), "aarch64": (97, 220, 435)}
_CLONE_NEWUSER = 0x10000000
_LD_ABS, _JEQ, _JSET, _RET = 0x20, 0x15, 0x45, 0x06
_EPERM, _ENOSYS = 0x00050000 | 1, 0x00050000 | 38
# struct seccomp_data: nr at 0, arch at 4, args[0] (low 32 bits) at 16.
_OFF_NR, _OFF_ARCH, _OFF_ARG0 = 0, 4, 16

type _Ins = tuple[int, str | int, str | int, int]


class SeccompUnavailableError(RuntimeError):
    """The harness filter cannot be loaded. No sandbox may start."""


def userns_prefix() -> bytes:
    """The BPF prefix that blocks new user namespaces.

    The label ``next`` is the first instruction of the harness filter.
    """
    prog: list[_Ins | str] = [(_LD_ABS, 0, 0, _OFF_ARCH)]
    prog += [(_JEQ, arch, 0, audit) for arch, audit in _AUDIT_ARCH.items()]
    # An unknown architecture: the harness filter kills the process.
    prog.append((_JEQ, "next", "next", 0))
    for arch, (unshare, clone, clone3) in _NR.items():
        prog += [
            arch,
            (_LD_ABS, 0, 0, _OFF_NR),
            (_JEQ, "eperm", 0, unshare),
            (_JEQ, "enosys", 0, clone3),
            (_JEQ, 0, "next", clone),
            (_LD_ABS, 0, 0, _OFF_ARG0),
            (_JSET, "eperm", "next", _CLONE_NEWUSER),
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
        return target if isinstance(target, int) else labels[target] - index - 1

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


def seccomp_filter() -> bytes:
    """The full filter: the user namespace prefix, then the harness filter."""
    return userns_prefix() + harness_filter()
