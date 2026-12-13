"""A read-only client for the files of a running machine (TASK-210.14).

Incus gives the files of an instance as SFTP, the file protocol of SSH, on
``GET /1.0/instances/<name>/sftp`` with an HTTP upgrade. The SFTP server of
Incus runs in the mount namespace of the machine, so each path and each
symbolic link resolves inside the machine, never on the host. The plain file
call of Incus (``/files``) does not fit: it gives no type for a FIFO or a
device, and it opens them.

The client knows only the read calls of SFTP version 3 (the only version that
Incus speaks). It has no call that writes. It sends one call at a time. The
answers come from a process that works on hostile files, so each packet has a
size limit and each field has a length check. The caller sets the time limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import stat
import struct
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

# The longest packet that the client takes. A directory answer holds at most
# 128 entries, which need below 100 KiB.
MAX_PACKET = 512 * 1024
# The longest read of one call. The server can give less.
READ_BYTES = 32 * 1024
# The longest file name of Linux.
MAX_NAME = 255
_MAX_ERROR_BODY = 64 * 1024
# The time limit of the close of a handle. A close runs in a ``finally``,
# also after the time limit of the caller, so it needs a limit of its own.
CLOSE_SECONDS = 5.0

_INIT, _VERSION = 1, 2
_OPEN, _CLOSE, _READ, _LSTAT, _FSTAT = 3, 4, 5, 7, 8
_OPENDIR, _READDIR, _READLINK = 11, 12, 19
_STATUS, _HANDLE, _DATA, _NAME, _ATTRS = 101, 102, 103, 104, 105
_OPEN_READ = 1
_EOF, _NO_FILE, _DENIED = 1, 2, 3


class SftpError(Exception):
    """The server refused a call. ``code`` is the SFTP status. The text of
    the server can hold file names, so nothing logs or shows it."""

    def __init__(self, code: int) -> None:
        super().__init__(f"SFTP status {code}")
        self.code = code

    @property
    def not_found(self) -> bool:
        return self.code == _NO_FILE

    @property
    def denied(self) -> bool:
        return self.code == _DENIED


class SftpProtocolError(Exception):
    """The answer is not SFTP, or it is above a limit."""


class SftpRefusedError(Exception):
    """Incus did not open the connection. ``status`` is the HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True, slots=True)
class Attrs:
    """The facts of a file. ``mode`` has the type bits of ``st_mode``."""

    mode: int
    size: int
    mtime: int

    @property
    def is_dir(self) -> bool:
        return stat.S_ISDIR(self.mode)

    @property
    def is_file(self) -> bool:
        return stat.S_ISREG(self.mode)

    @property
    def is_link(self) -> bool:
        return stat.S_ISLNK(self.mode)


class _Fields:
    """The fields of one packet. A read past the end is a protocol error."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._at = 0

    def take(self, count: int) -> bytes:
        end = self._at + count
        if end > len(self._data):
            msg = "a packet is too short"
            raise SftpProtocolError(msg)
        part = self._data[self._at : end]
        self._at = end
        return part

    def u32(self) -> int:
        return int(struct.unpack(">I", self.take(4))[0])

    def u64(self) -> int:
        return int(struct.unpack(">Q", self.take(8))[0])

    def text(self) -> bytes:
        return self.take(self.u32())

    def attrs(self) -> Attrs:
        flags = self.u32()
        size = self.u64() if flags & 0x1 else 0
        if flags & 0x2:
            self.take(8)
        mode = self.u32() if flags & 0x4 else 0
        mtime = 0
        if flags & 0x8:
            self.take(4)
            mtime = self.u32()
        if flags & 0x80000000:
            for _ in range(self.u32()):
                self.text()
                self.text()
        return Attrs(mode, size, mtime)


def _text(value: bytes) -> bytes:
    return struct.pack(">I", len(value)) + value


class SftpClient:
    """The read calls on one open connection. A path is bytes: a file name
    of Linux has no character set."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._next = 0
        # True while a call waits for its answer. A call that a time limit
        # or a cancel stopped leaves it true: the stream is then out of step,
        # and ``close`` sends nothing more.
        self._pending = False

    def abort(self) -> None:
        """Drop the connection now (TASK-239). A call that waits fails with
        ``EOFError``. Incus then ends its session in the machine, so the
        session does not keep a stop of the machine waiting."""
        self._writer.transport.abort()

    async def _send(self, kind: int, body: bytes) -> None:
        self._writer.write(struct.pack(">IB", len(body) + 1, kind) + body)
        await self._writer.drain()

    async def _receive(self) -> tuple[int, _Fields]:
        length = int.from_bytes(await self._reader.readexactly(4))
        if not 1 <= length <= MAX_PACKET:
            msg = "a packet has a wrong length"
            raise SftpProtocolError(msg)
        data = await self._reader.readexactly(length)
        return data[0], _Fields(data[1:])

    async def hello(self) -> None:
        """Agree on version 3."""
        await self._send(_INIT, struct.pack(">I", 3))
        kind, fields = await self._receive()
        if kind != _VERSION or fields.u32() != 3:  # noqa: PLR2004 - the version
            msg = "the server does not speak SFTP version 3"
            raise SftpProtocolError(msg)

    async def _call(self, kind: int, body: bytes, expected: int) -> _Fields:
        self._next += 1
        self._pending = True
        await self._send(kind, struct.pack(">I", self._next) + body)
        answer, fields = await self._receive()
        self._pending = False
        if fields.u32() != self._next:
            msg = "an answer has a wrong number"
            raise SftpProtocolError(msg)
        if answer == _STATUS:
            code = fields.u32()
            if code or expected != _STATUS:
                raise SftpError(code)
        elif answer != expected:
            msg = "an answer has a wrong type"
            raise SftpProtocolError(msg)
        return fields

    async def lstat(self, path: bytes) -> Attrs:
        """The facts of ``path``. It does not follow a link at its end."""
        return (await self._call(_LSTAT, _text(path), _ATTRS)).attrs()

    async def readlink(self, path: bytes) -> bytes:
        """The target of a symbolic link."""
        fields = await self._call(_READLINK, _text(path), _NAME)
        if fields.u32() != 1:
            msg = "a link has not one target"
            raise SftpProtocolError(msg)
        return fields.text()

    async def entries(self, path: bytes) -> AsyncGenerator[tuple[bytes, Attrs]]:
        """The entries of a directory in the order of the server, without
        ``.`` and ``..``. The server reads the directory in steps, so a
        caller that stops early does not pay for the rest. A name above
        ``MAX_NAME`` is a protocol error: no file system has one."""
        handle = (await self._call(_OPENDIR, _text(path), _HANDLE)).text()
        try:
            while True:
                try:
                    fields = await self._call(_READDIR, _text(handle), _NAME)
                except SftpError as err:
                    if err.code == _EOF:
                        return
                    raise
                count = fields.u32()
                if not count:
                    return
                for _ in range(count):
                    name = fields.text()
                    fields.text()  # the line of "ls -l"
                    attrs = fields.attrs()
                    if len(name) > MAX_NAME:
                        msg = "a file name is too long"
                        raise SftpProtocolError(msg)
                    if name not in {b"", b".", b".."} and b"/" not in name:
                        yield name, attrs
        finally:
            await self.close(handle)

    async def open(self, path: bytes) -> tuple[bytes, Attrs]:
        """Open a file to read. Return the handle and the facts of the open
        file: the path can lead to another file than at the last check."""
        body = _text(path) + struct.pack(">II", _OPEN_READ, 0)
        handle = (await self._call(_OPEN, body, _HANDLE)).text()
        return handle, (await self._call(_FSTAT, _text(handle), _ATTRS)).attrs()

    async def close(self, handle: bytes) -> None:
        """Close a file or directory handle. It never raises: it runs in a
        ``finally``, and the end of the connection closes each handle too.
        After a stopped call it sends nothing (the stream is out of step).
        It waits at most ``CLOSE_SECONDS``."""
        if self._pending:
            return
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_SECONDS):
                await self._call(_CLOSE, _text(handle), _STATUS)

    async def read(self, handle: bytes, offset: int, count: int) -> bytes:
        """At most ``count`` bytes from ``offset``. Empty at the end."""
        count = min(count, READ_BYTES)
        body = _text(handle) + struct.pack(">QI", offset, count)
        try:
            data = (await self._call(_READ, body, _DATA)).text()
        except SftpError as err:
            if err.code == _EOF:
                return b""
            raise
        if len(data) > count:
            msg = "a read gave too many bytes"
            raise SftpProtocolError(msg)
        return data


@asynccontextmanager
async def connect(socket_path: str, target: str) -> AsyncIterator[SftpClient]:
    """Open an SFTP connection with the HTTP request path ``target``. The end
    of the block drops the connection and each file that it opened. The
    caller sets the time limit of the block."""
    reader, writer = await asyncio.open_unix_connection(socket_path)
    try:
        writer.write(
            f"GET {target} HTTP/1.1\r\nHost: incus\r\n"
            "Connection: Upgrade\r\nUpgrade: sftp\r\n\r\n".encode("ascii")
        )
        await writer.drain()
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            status = int(head.split(b" ", 2)[1])
        except (asyncio.LimitOverrunError, IndexError, ValueError) as err:
            msg = "Incus sent no HTTP answer"
            raise SftpProtocolError(msg) from err
        if status != HTTPStatus.SWITCHING_PROTOCOLS:
            raise SftpRefusedError(status, await _reason(reader, head))
        client = SftpClient(reader, writer)
        await client.hello()
        yield client
    finally:
        # No wait: a server that does not answer must not hold the caller.
        writer.transport.abort()


async def _reason(reader: asyncio.StreamReader, head: bytes) -> str:
    """The error text of Incus."""
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            with contextlib.suppress(ValueError):
                length = int(value)
    data: Any = None
    if 0 < length <= _MAX_ERROR_BODY:
        with contextlib.suppress(ValueError, asyncio.IncompleteReadError):
            data = json.loads(await reader.readexactly(length))
    error = data.get("error") if isinstance(data, dict) else None
    return str(error) if error else "Incus gave no reason"
