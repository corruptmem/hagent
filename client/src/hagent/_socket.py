"""The channel of a command of a code turn (TASK-84).

A command of the ``run_command`` tool runs in a new sandbox process. Each
process of the command inherits the **control socket** of the command: a
descriptor whose number is in ``HAGENT_CHANNEL_FD``. The sandbox refuses
``connect``, so a process gets its own stream to the app in this way:

1. It makes a stream socket pair (``socketpair``).
2. It sends one end to the app over the control socket (``SCM_RIGHTS``).
3. It sends its calls on the other end and reads the replies there.

Each frame is a 4-byte big-endian length, then UTF-8 JSON with a sequence
number, the tool name, the arguments and the ``live`` flag. The app takes
the agent, the turn and the mode from the control socket, never from the
frame.

The seccomp filter of the sandbox also refuses ``sendto`` and
``getsockopt``. So this module writes and reads with ``os.write`` and
``os.read``, and it names the family, the type and the protocol of the
control socket.

Without ``live`` a write is a dry run: the app records it and does not make
it. A process asks for real writes with ``live`` (``hagent --live``) or with
the variable ``HAGENT_LIVE=1``. A shadow agent stays in shadow mode.
"""

import json
import os
import socket
import struct
import threading
from typing import Any

CHANNEL_ENV = "HAGENT_CHANNEL_FD"
LIVE_ENV = "HAGENT_LIVE"
MAX_FRAME = 4 * 1024 * 1024
_HEADER = struct.Struct(">I")
_lock = threading.Lock()
_state: dict[str, Any] = {"pid": None, "fd": None, "seq": 0}


def channel_fd() -> int | None:
    """The descriptor of the control socket of this command, or ``None``."""
    value = os.environ.get(CHANNEL_ENV, "").strip()
    if not value.isdigit():
        return None
    return int(value)


def live_from_env() -> bool:
    """True when the process asks for real writes (``HAGENT_LIVE=1``)."""
    return os.environ.get(LIVE_ENV, "").strip().lower() in {"1", "true", "yes"}


def _fail(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _open(control_fd: int) -> int:
    """A new stream to the app: one end of a new socket pair goes to the
    app over the control socket. Return the descriptor of the other end."""
    mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    # The family, the type and the protocol are given, so Python does not
    # ask the kernel for them (getsockopt is refused).
    control = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET, 0, fileno=control_fd)
    try:
        socket.send_fds(control, [b"c"], [theirs.fileno()])
    except BaseException:
        mine.close()
        raise
    finally:
        # The control socket stays open for the other calls and processes.
        control.detach()
        theirs.close()
    return mine.detach()


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _read_exact(fd: int, size: int) -> bytes | None:
    data = b""
    while len(data) < size:
        chunk = os.read(fd, size - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def _drop() -> None:
    fd = _state["fd"]
    _state["fd"] = None
    if fd is not None:
        os.close(fd)


def request(  # noqa: PLR0911 - one return for each failure
    tool: str, args: dict[str, Any], *, live: bool
) -> dict[str, Any]:
    """Send one call and return the reply of the app: ``ok`` and ``data``,
    or ``ok`` false and ``error``. Raise ``ValueError`` for arguments that
    are not JSON."""
    control_fd = channel_fd()
    if control_fd is None:
        return _fail("no_channel", "this process has no channel to the app")
    with _lock:
        # A child process after fork gets a stream of its own: it never
        # shares the stream of its parent.
        if _state["pid"] != os.getpid():
            _state["fd"] = None
            _state["pid"] = os.getpid()
        _state["seq"] = (_state["seq"] + 1) % 2**53
        seq = _state["seq"]
        frame = {"type": "call", "seq": seq, "tool": tool, "args": args, "live": live}
        data = json.dumps(frame, ensure_ascii=False, allow_nan=False).encode()
        if len(data) > MAX_FRAME:
            return _fail("too_large", f"the call has more than {MAX_FRAME} bytes")
        try:
            if _state["fd"] is None:
                _state["fd"] = _open(control_fd)
            fd = _state["fd"]
            _write_all(fd, _HEADER.pack(len(data)) + data)
            head = _read_exact(fd, _HEADER.size)
            if head is None:
                _drop()
                return _fail("no_channel", "the app closed the channel")
            (size,) = _HEADER.unpack(head)
            if size > MAX_FRAME:
                _drop()
                return _fail("protocol", "the app sent a frame above the limit")
            body = _read_exact(fd, size)
        except OSError as err:
            _drop()
            return _fail("no_channel", f"the channel to the app failed: {err}")
        if body is None:
            _drop()
            return _fail("no_channel", "the app closed the channel")
    try:
        reply = json.loads(body)
    except ValueError:
        return _fail("protocol", "the app sent a frame that is not JSON")
    if not isinstance(reply, dict):
        return _fail("protocol", "the app sent a reply that is not an object")
    if reply.get("type") != "call_result" or reply.get("seq") != seq:
        return _fail("protocol", "the app sent an unexpected frame")
    return reply
