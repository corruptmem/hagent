"""A small HA WebSocket client on the channel socket (section 5.2).

The runner needs the WebSocket for two things: the state events of its
event triggers (``subscribe_events``) and service calls (``call_service``).
A service call on the WebSocket returns the HA context, so the runner can
mark the state changes that its own calls caused (``own``).

The client uses the standard library only (RFC 6455, text frames). A reader
thread reads each frame. A result goes to the caller that waits for it. An
event goes to ``on_event``.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import socket
import struct
import threading
from collections.abc import Callable
from typing import Any

from hagent_runner.channel import ChannelError, socket_path

_LOG = logging.getLogger(__name__)
PATH = "/ha/api/websocket"
MAX_MESSAGE = 16 * 1024 * 1024
_TEXT, _CLOSE, _PING, _PONG, _CONT = 0x1, 0x8, 0x9, 0xA, 0x0

type EventHandler = Callable[[int, dict[str, Any]], None]


def encode_frame(opcode: int, payload: bytes, mask: bytes | None = None) -> bytes:
    """One final frame. A client frame has a mask (RFC 6455 5.3)."""
    head = bytes([0x80 | opcode])
    size = len(payload)
    bit = 0x80 if mask is not None else 0
    if size < 126:  # noqa: PLR2004
        head += bytes([bit | size])
    elif size < 1 << 16:
        head += bytes([bit | 126]) + struct.pack(">H", size)
    else:
        head += bytes([bit | 127]) + struct.pack(">Q", size)
    if mask is None:
        return head + payload
    body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + body


class _Reader:
    """Reads whole frames from a socket."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buffer = b""

    def exact(self, size: int) -> bytes:
        while len(self.buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                msg = "the channel closed the WebSocket"
                raise ConnectionError(msg)
            self.buffer += chunk
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def frame(self) -> tuple[bool, int, bytes]:
        first, second = self.exact(2)
        size = second & 0x7F
        if size == 126:  # noqa: PLR2004
            (size,) = struct.unpack(">H", self.exact(2))
        elif size == 127:  # noqa: PLR2004
            (size,) = struct.unpack(">Q", self.exact(8))
        if size > MAX_MESSAGE:
            msg = "the channel sent a frame above the limit"
            raise ConnectionError(msg)
        mask = self.exact(4) if second & 0x80 else None
        payload = self.exact(size)
        if mask is not None:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return bool(first & 0x80), first & 0x0F, payload


class HaSocket:
    """One authenticated connection to ``/ha/api/websocket``."""

    def __init__(
        self,
        on_event: EventHandler,
        *,
        path: str | None = None,
        on_close: Callable[[], None] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._on_event = on_event
        self._on_close = on_close
        self._timeout = timeout
        self._lock = threading.Lock()
        self._next = 0
        self._waiters: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        # The IDs of the open subscriptions. The channel ends one with a
        # result ``success: false`` (a slow reader, or HA refused it after
        # its restart, section 5.2).
        self._subscriptions: set[int] = set()
        self.closed = False
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        try:
            self._sock.connect(path or socket_path())
            self._reader = _Reader(self._sock)
            self._handshake()
            self._auth()
        except (OSError, ConnectionError, ValueError) as err:
            self._sock.close()
            raise ChannelError("no_channel", f"the HA WebSocket failed: {err}") from err
        self._sock.settimeout(None)
        self._thread = threading.Thread(
            target=self._read_loop, name="hagent-runner-ws", daemon=True
        )
        self._thread.start()

    def _handshake(self) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {PATH} HTTP/1.1\r\nHost: hagent\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(request.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self._sock.recv(4096)
            if not chunk:
                msg = "the channel closed the upgrade"
                raise ConnectionError(msg)
            head += chunk
            if len(head) > 65536:  # noqa: PLR2004
                msg = "the upgrade answer is too long"
                raise ConnectionError(msg)
        head, _, rest = head.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            msg = f"the channel refused the upgrade: {status!r}"
            raise ConnectionError(msg)
        self._reader.buffer = rest

    def _recv_json(self) -> Any:
        parts: list[bytes] = []
        while True:
            fin, opcode, payload = self._reader.frame()
            if opcode == _PING:
                self._send_frame(_PONG, payload)
                continue
            if opcode == _PONG:
                continue
            if opcode == _CLOSE:
                msg = "the channel closed the WebSocket"
                raise ConnectionError(msg)
            parts.append(payload)
            if fin:
                return json.loads(b"".join(parts))

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        frame = encode_frame(opcode, payload, os.urandom(4))
        with self._lock:
            self._sock.sendall(frame)

    def _send(self, message: dict[str, Any]) -> None:
        self._send_frame(_TEXT, json.dumps(message, ensure_ascii=False).encode())

    def _auth(self) -> None:
        first = self._recv_json()
        if not isinstance(first, dict) or first.get("type") != "auth_required":
            msg = "the channel did not ask for auth"
            raise ConnectionError(msg)
        # The channel ignores the token: the socket is the identity.
        self._send({"type": "auth", "access_token": "hagent"})
        answer = self._recv_json()
        if not isinstance(answer, dict) or answer.get("type") != "auth_ok":
            msg = f"the auth failed: {answer!r}"
            raise ConnectionError(msg)

    def _read_loop(self) -> None:
        try:
            while True:
                data = self._recv_json()
                for message in data if isinstance(data, list) else [data]:
                    if isinstance(message, dict):
                        self._dispatch(message)
        except (OSError, ConnectionError, ValueError) as err:
            _LOG.warning("the HA WebSocket ended: %s", err)
        finally:
            self.close()

    def _dispatch(self, message: dict[str, Any]) -> None:
        ident = message.get("id")
        if not isinstance(ident, int):
            return
        if message.get("type") == "event":
            event = message.get("event")
            if isinstance(event, dict):
                try:
                    self._on_event(ident, event)
                except Exception:
                    _LOG.exception("an event handler failed")
            return
        with self._lock:
            waiter = self._waiters.get(ident)
            ended = waiter is None and ident in self._subscriptions
        if ended and message.get("success") is False:
            # The connection stays open, but the subscription is gone. A
            # close makes the owner connect and subscribe again.
            _LOG.warning("the channel ended subscription %s: %s", ident, message)
            self.close()
            return
        if waiter is not None:
            waiter[1].append(message)
            waiter[0].set()

    def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
        """Send one command and return its ``result``. Raise
        ``ChannelError`` with the code of a refused command."""
        if self.closed:
            raise ChannelError("no_channel", "the HA WebSocket is closed")
        done = threading.Event()
        box: list[dict[str, Any]] = []
        with self._lock:
            self._next += 1
            ident = self._next
            self._waiters[ident] = (done, box)
        try:
            self._send({**message, "id": ident})
            if not done.wait(timeout or self._timeout) or not box:
                raise ChannelError("no_channel", "the HA WebSocket did not answer")
        except OSError as err:
            raise ChannelError("no_channel", f"the HA WebSocket failed: {err}") from err
        finally:
            with self._lock:
                self._waiters.pop(ident, None)
        reply = box[0]
        if reply.get("success") is False:
            error = reply.get("error") or {}
            raise ChannelError(
                str(error.get("code") or "upstream_error"),
                str(error.get("message") or "the command failed"),
            )
        return reply.get("result")

    def subscribe(self, message: dict[str, Any]) -> int:
        """Send a subscribe command. Return its ID: each event of the
        subscription goes to ``on_event`` with this ID."""
        if self.closed:
            raise ChannelError("no_channel", "the HA WebSocket is closed")
        done = threading.Event()
        box: list[dict[str, Any]] = []
        with self._lock:
            self._next += 1
            ident = self._next
            self._waiters[ident] = (done, box)
        try:
            self._send({**message, "id": ident})
            if not done.wait(self._timeout) or not box:
                raise ChannelError("no_channel", "the HA WebSocket did not answer")
        finally:
            with self._lock:
                self._waiters.pop(ident, None)
        if box[0].get("success") is False:
            error = box[0].get("error") or {}
            raise ChannelError(
                str(error.get("code") or "upstream_error"),
                str(error.get("message") or "the subscription failed"),
            )
        with self._lock:
            self._subscriptions.add(ident)
        return ident

    def close(self) -> None:
        """Close the connection. Wake each waiting caller."""
        with self._lock:
            if self.closed:
                return
            self.closed = True
            waiters = list(self._waiters.values())
        for done, _ in waiters:
            done.set()
        # shutdown wakes the reader thread in recv; close alone does not.
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self._sock.close()
        if self._on_close is not None:
            self._on_close()
