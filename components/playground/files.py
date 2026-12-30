"""The files of a machine for the stand-in for Incus: an SFTP server that only reads.

The app reads the files and the processes of a machine through Incus, as SFTP version 3
(the file protocol of SSH). This server has the read calls that the app uses, and no
call that writes. It runs in the machine, so each path and each link leads only to what
the machine has. It has the rights of the agent, and the agent can read each of these
files itself.

The files are hostile. The app checks each type, name and size. This server makes sure
that no file stops it: it never waits for the other end of a named pipe, and it reads a
long folder in steps.

Only the standard library: it runs with the Python of the machine.
"""

from __future__ import annotations

import asyncio
import errno
import itertools
import os
import struct
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# The numbers of SFTP version 3.
INIT, OPEN, CLOSE, READ, LSTAT, FSTAT = 1, 3, 4, 5, 7, 8
OPENDIR, READDIR, READLINK = 11, 12, 19
VERSION, STATUS, HANDLE, DATA, NAME, ATTRS = 2, 101, 102, 103, 104, 105
OK, EOF, NO_FILE, DENIED, FAILURE, UNSUPPORTED = 0, 1, 2, 3, 4, 8
READ_ONLY = 1

# A request holds one path, so it is short.
MAX_PACKET = 64 * 1024
MAX_READ = 32 * 1024
# The app reads one file after the other. It does not close the files of ``/proc``, and
# there can be hundreds. So a new file closes the oldest one.
MAX_FILES = 64
MAX_FOLDERS = 256
# The entries of a folder in one answer, as Incus does it.
ENTRIES = 128
LARGEST = 2**32 - 1

# A file can hold a call for a long time. The runner has other threads for its work.
_THREADS = ThreadPoolExecutor(8, "files")


class _RefusedError(Exception):
    """The answer is only this status."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _number(value: int) -> bytes:
    return struct.pack(">I", value)


def _text(value: bytes) -> bytes:
    return _number(len(value)) + value


def _attrs(facts: os.stat_result) -> bytes:
    """The size, the owner, the mode and the times. A file can have a time that the
    protocol does not know."""
    times = [min(max(int(t), 0), LARGEST) for t in (facts.st_atime, facts.st_mtime)]
    head = struct.pack(">IQII", 0xF, facts.st_size, facts.st_uid, facts.st_gid)
    return head + struct.pack(">III", facts.st_mode, *times)


def _status(code: int) -> bytes:
    return _number(code) + _text(b"") + _text(b"")


def _code(err: OSError) -> int:
    if err.errno == errno.ENOENT:
        return NO_FILE
    return DENIED if err.errno in {errno.EACCES, errno.EPERM} else FAILURE


class Files:
    """The server of one connection."""

    def __init__(self) -> None:
        self._count = itertools.count(1)
        self._files: dict[bytes, int] = {}
        # The iterators of ``os.scandir``.
        self._folders: dict[bytes, Any] = {}

    async def serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Answer one call after the other, until the connection ends."""
        loop = asyncio.get_running_loop()
        try:
            while True:
                size = int.from_bytes(await reader.readexactly(4))
                if not 1 <= size <= MAX_PACKET:
                    return
                packet = await reader.readexactly(size)
                answer = await loop.run_in_executor(_THREADS, self.answer, packet)
                writer.write(_text(answer))
                await writer.drain()
        except (EOFError, OSError):
            return
        finally:
            writer.close()
            self._close_all()

    def answer(self, packet: bytes) -> bytes:
        """The answer to one call, with no length before it."""
        kind, number, body = packet[0], packet[1:5], packet[5:]
        if kind == INIT:
            return bytes([VERSION]) + _number(3)
        try:
            answer, data = self._call(kind, body)
        except _RefusedError as err:
            answer, data = STATUS, _status(err.code)
        except OSError as err:
            answer, data = STATUS, _status(_code(err))
        except (ValueError, OverflowError, struct.error):
            # A path with a zero byte, a place behind each file, or a short packet.
            answer, data = STATUS, _status(FAILURE)
        return bytes([answer]) + number + data

    def _call(self, kind: int, body: bytes) -> tuple[int, bytes]:
        """Each call starts with a path or a handle."""
        calls: dict[int, tuple[int, Callable[[bytes, bytes], bytes]]] = {
            LSTAT: (ATTRS, lambda path, _: _attrs(os.lstat(path))),
            READLINK: (NAME, self._link),
            OPEN: (HANDLE, self._open),
            OPENDIR: (HANDLE, self._open_folder),
            FSTAT: (ATTRS, lambda handle, _: _attrs(os.fstat(self._file(handle)))),
            READ: (DATA, self._read),
            READDIR: (NAME, self._entries),
            CLOSE: (STATUS, self._close),
        }
        if kind not in calls:
            raise _RefusedError(UNSUPPORTED)
        answer, call = calls[kind]
        (size,) = struct.unpack_from(">I", body)
        return answer, call(body[4 : 4 + size], body[4 + size :])

    @staticmethod
    def _link(path: bytes, _rest: bytes) -> bytes:
        target = os.readlink(path)  # noqa: PTH115 - a path of bytes
        return _number(1) + _text(target) * 2 + _number(0)

    def _open(self, path: bytes, rest: bytes) -> bytes:
        (flags,) = struct.unpack_from(">I", rest)
        if flags != READ_ONLY:
            raise _RefusedError(DENIED)
        if len(self._files) >= MAX_FILES:
            self._close(next(iter(self._files)))
        # A named pipe with no writer opens at once with O_NONBLOCK.
        how = os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
        file = os.open(path, how)
        handle = b"%d" % next(self._count)
        self._files[handle] = file
        return _text(handle)

    def _open_folder(self, path: bytes, _rest: bytes) -> bytes:
        if len(self._folders) >= MAX_FOLDERS:
            raise _RefusedError(FAILURE)
        handle = b"%d" % next(self._count)
        self._folders[handle] = os.scandir(path)
        return _text(handle)

    def _file(self, handle: bytes) -> int:
        if handle not in self._files:
            raise _RefusedError(FAILURE)
        return self._files[handle]

    def _read(self, handle: bytes, rest: bytes) -> bytes:
        offset, count = struct.unpack_from(">QI", rest)
        data = os.pread(self._file(handle), min(count, MAX_READ), offset)
        if not data:
            raise _RefusedError(EOF)
        return _text(data)

    def _entries(self, handle: bytes, _rest: bytes) -> bytes:
        """The next entries. A file can go away between its name and its facts."""
        if handle not in self._folders:
            raise _RefusedError(FAILURE)
        found: list[bytes] = []
        for entry in self._folders[handle]:
            try:
                facts = _attrs(entry.stat(follow_symlinks=False))
            except OSError:
                continue
            found.append(_text(entry.name) + _text(b"") + facts)
            if len(found) == ENTRIES:
                break
        if not found:
            raise _RefusedError(EOF)
        return _number(len(found)) + b"".join(found)

    def _close(self, handle: bytes, _rest: bytes = b"") -> bytes:
        if handle in self._files:
            os.close(self._files.pop(handle))
        elif handle in self._folders:
            self._folders.pop(handle).close()
        else:
            raise _RefusedError(FAILURE)
        return _status(OK)

    def _close_all(self) -> None:
        for handle in [*self._files, *self._folders]:
            self._close(handle)
