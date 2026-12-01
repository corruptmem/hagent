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

import errno
import json
import os
import socket
import stat
import struct
import threading
import time
from typing import Any

CHANNEL_ENV = "HAGENT_CHANNEL_FD"
LIVE_ENV = "HAGENT_LIVE"
MAX_FRAME = 4 * 1024 * 1024
_HEADER = struct.Struct(">I")
# The error of a stream that the app does not serve now (all places taken).
# The call did not run, so the client tries it again after a short wait,
# for at most ``BUSY_SECONDS`` in all.
BUSY = "channel_busy"
BUSY_SECONDS = 30.0
_BUSY_FIRST_WAIT = 0.05
_BUSY_LAST_WAIT = 1.0
# The errors of a control descriptor that this process did not inherit.
_NOT_INHERITED = {errno.EBADF, errno.ENOTSOCK}
# The errors of a stream that the app closed.
_CLOSED = {errno.EPIPE, errno.ECONNRESET}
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


def _not_inherited(control_fd: int, err: OSError) -> dict[str, Any]:
    return _fail(
        "no_channel",
        f"this process did not inherit the channel: descriptor {control_fd} "
        f"({CHANNEL_ENV}) is not the control socket ({err.strerror}). A "
        f"subprocess needs the descriptor: pass pass_fds=[{control_fd}] or "
        "close_fds=False to subprocess",
    )


def _closed(err: OSError | None) -> dict[str, Any]:
    why = "" if err is None else f" ({err.strerror})"
    return _fail(
        "no_channel",
        f"the app closed the stream of this process before it answered{why}. "
        "The command ended, or the app refused the stream",
    )


def _open(control_fd: int) -> int:
    """A new stream to the app: one end of a new socket pair goes to the
    app over the control socket. Return the descriptor of the other end.

    The control descriptor is checked first: in a process that did not
    inherit it, the new socket pair could take its number."""
    if not stat.S_ISSOCK(os.fstat(control_fd).st_mode):
        raise OSError(errno.ENOTSOCK, os.strerror(errno.ENOTSOCK))
    mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    # The family, the type and the protocol are given, so Python does not
    # ask the kernel for them (getsockopt is refused).
    try:
        control = socket.socket(
            socket.AF_UNIX, socket.SOCK_SEQPACKET, 0, fileno=control_fd
        )
    except BaseException:
        mine.close()
        theirs.close()
        raise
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


def _exchange(  # noqa: PLR0911 - one return for each failure
    control_fd: int, data: bytes
) -> dict[str, Any] | bytes:
    """Send one frame and read the reply body. Return the body, or the
    failure. Hold ``_lock``."""
    if _state["fd"] is None:
        try:
            _state["fd"] = _open(control_fd)
        except OSError as err:
            if err.errno in _NOT_INHERITED:
                return _not_inherited(control_fd, err)
            return _fail("no_channel", f"the channel to the app failed: {err}")
    fd = _state["fd"]
    sent: OSError | None = None
    try:
        _write_all(fd, _HEADER.pack(len(data)) + data)
    except OSError as err:
        if err.errno not in _CLOSED:
            _drop()
            return _fail("no_channel", f"the channel to the app failed: {err}")
        # The app closed the stream. Its reason (channel_busy) can already
        # wait in this socket: read it.
        sent = err
    try:
        head = _read_exact(fd, _HEADER.size)
        if head is None:
            _drop()
            return _closed(sent)
        (size,) = _HEADER.unpack(head)
        if size > MAX_FRAME:
            _drop()
            return _fail("protocol", "the app sent a frame above the limit")
        body = _read_exact(fd, size)
    except OSError as err:
        _drop()
        if err.errno in _CLOSED:
            return _closed(err)
        return _fail("no_channel", f"the channel to the app failed: {err}")
    if body is None:
        _drop()
        return _closed(sent)
    if sent is not None:
        _drop()
    return body


def _busy(reply: dict[str, Any]) -> bool:
    error = reply.get("error")
    return (
        reply.get("type") == "call_result"
        and reply.get("ok") is False
        and isinstance(error, dict)
        and error.get("code") == BUSY
    )


def request(tool: str, args: dict[str, Any], *, live: bool) -> dict[str, Any]:
    """Send one call and return the reply of the app: ``ok`` and ``data``,
    or ``ok`` false and ``error``. Raise ``ValueError`` for arguments that
    are not JSON.

    When the app answers ``channel_busy``, the call did not run: the client
    tries it again on a new stream after a short wait, for at most
    ``BUSY_SECONDS``."""
    control_fd = channel_fd()
    if control_fd is None:
        return _fail("no_channel", "this process has no channel to the app")
    deadline = time.monotonic() + BUSY_SECONDS
    wait = _BUSY_FIRST_WAIT
    while True:
        with _lock:
            reply = _call_once(control_fd, tool, args, live=live)
        if reply is None:
            # channel_busy: the call did not run.
            if time.monotonic() + wait > deadline:
                return _fail(BUSY, "the channel of the command stayed busy")
            time.sleep(wait)
            wait = min(_BUSY_LAST_WAIT, wait * 2)
            continue
        return reply


def _call_once(  # noqa: PLR0911 - one return for each failure
    control_fd: int, tool: str, args: dict[str, Any], *, live: bool
) -> dict[str, Any] | None:
    """One try of one call. Return the reply, or ``None`` for
    ``channel_busy``. Hold ``_lock``."""
    # A child process after fork gets a stream of its own: it never shares
    # the stream of its parent.
    if _state["pid"] != os.getpid():
        _state["fd"] = None
        _state["pid"] = os.getpid()
    _state["seq"] = (_state["seq"] + 1) % 2**53
    seq = _state["seq"]
    frame = {"type": "call", "seq": seq, "tool": tool, "args": args, "live": live}
    data = json.dumps(frame, ensure_ascii=False, allow_nan=False).encode()
    if len(data) > MAX_FRAME:
        return _fail("too_large", f"the call has more than {MAX_FRAME} bytes")
    body = _exchange(control_fd, data)
    if isinstance(body, dict):
        return body
    try:
        reply = json.loads(body)
    except ValueError:
        return _fail("protocol", "the app sent a frame that is not JSON")
    if not isinstance(reply, dict):
        return _fail("protocol", "the app sent a reply that is not an object")
    if _busy(reply):
        # The app closed the stream after this frame.
        _drop()
        return None
    if reply.get("type") != "call_result" or reply.get("seq") != seq:
        return _fail("protocol", "the app sent an unexpected frame")
    return reply
