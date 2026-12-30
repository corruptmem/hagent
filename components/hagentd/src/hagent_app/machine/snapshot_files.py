"""The read calls of the file browser on a version of a machine (TASK-293.18).

A version is a snapshot of the root file system, and the app has a read-only
mount of the snapshots (``deploy/machine/README.md``). So this reader works
also when the machine does not run. ``MachineFiles`` (``browse.py``) uses it in
the place of the SFTP connection, with the same limits.

Root in the machine made each file, name and link of the snapshot. So:

- The reader follows no symbolic link. ``browse.walk`` reads each link as text
  and resolves it inside the machine.
- It opens a path one part at a time, from the folder of the snapshot, with
  ``O_NOFOLLOW``. A link in the path is an error, so no path leaves the
  snapshot.
- ``O_PATH`` gives a handle for the facts of a file and does not open it. The
  reader opens only a regular file or a folder, through that handle, so the
  file of the check is the file of the read.
- Each call opens and closes its own handles in one thread. A cancelled request
  leaves no open handle.
- A file system holds 64 bits for a time. SFTP gives 32 bits without a sign, and
  the reader gives the same range.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import itertools
import os
from collections.abc import AsyncGenerator, Callable, Iterator
from pathlib import Path

from hagent_app.machine.sftp import Attrs, SftpError

# The codes of SFTP: ``MachineFiles`` knows them.
_NO_FILE = 2
_DENIED = 3
_FAILURE = 4
_CODES = {
    errno.ENOENT: _NO_FILE,
    errno.ENOTDIR: _NO_FILE,
    errno.ELOOP: _NO_FILE,
    errno.ENAMETOOLONG: _NO_FILE,
    errno.EACCES: _DENIED,
    errno.EPERM: _DENIED,
}
# The bytes of one read.
READ_BYTES = 256 * 1024
_MAX_TIME = 2**32 - 1


def _attrs(found: os.stat_result) -> Attrs:
    seconds = found.st_mtime_ns // 10**9
    return Attrs(found.st_mode, found.st_size, max(0, min(seconds, _MAX_TIME)))


class SnapshotReader:
    """The files below ``root``. A path starts at ``root``, as in the machine.
    ``entries`` is the most entries of a folder that one call reads."""

    def __init__(self, root: Path, entries: int) -> None:
        self._root = root
        self._entries = entries

    async def lstat(self, path: bytes) -> Attrs:
        return await self._call(self._lstat, path)

    async def readlink(self, path: bytes) -> bytes:
        return await self._call(self._readlink, path)

    async def entries(self, path: bytes) -> AsyncGenerator[tuple[bytes, Attrs]]:
        for entry in await self._call(self._list, path):
            yield entry

    async def open(self, path: bytes) -> tuple[bytes, Attrs]:
        """The path is the handle: a version does not change."""
        attrs = await self.lstat(path)
        if not attrs.is_file:
            raise SftpError(_FAILURE)
        return path, attrs

    async def read(self, handle: bytes, offset: int, count: int) -> bytes:
        size = min(count, READ_BYTES)
        return await self._call(lambda path: self._read(path, offset, size), handle)

    async def close(self, handle: bytes) -> None:
        """Nothing is open between two calls."""

    # ------------------------------------------------------------ calls

    @staticmethod
    async def _call[T](work: Callable[[bytes], T], path: bytes) -> T:
        def run() -> T:
            try:
                return work(path)
            except OSError as err:
                raise SftpError(_CODES.get(err.errno or 0, _FAILURE)) from None

        return await asyncio.to_thread(run)

    @contextlib.contextmanager
    def _at(self, path: bytes) -> Iterator[int]:
        """An ``O_PATH`` handle of ``path``. The last part can be a link: the
        handle is then the link."""
        flags = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
        here = os.open(self._root, flags | os.O_DIRECTORY)
        try:
            for part in path.split(b"/"):
                if not part:
                    continue
                if part in {b".", b".."}:
                    raise OSError(errno.ENOENT, "a path of a version has no dots")
                below = os.open(part, flags, dir_fd=here)
                os.close(here)
                here = below
            yield here
        finally:
            os.close(here)

    def _lstat(self, path: bytes) -> Attrs:
        with self._at(path) as handle:
            return _attrs(os.fstat(handle))

    def _readlink(self, path: bytes) -> bytes:
        with self._at(path) as handle:
            # An empty path reads the link of the handle itself.
            return os.readlink(b"", dir_fd=handle)

    def _list(self, path: bytes) -> list[tuple[bytes, Attrs]]:
        with self._at(path) as handle:
            folder = os.open(
                ".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=handle
            )
        try:
            with os.scandir(folder) as found:
                return [
                    (os.fsencode(e.name), _attrs(e.stat(follow_symlinks=False)))
                    for e in itertools.islice(found, self._entries)
                ]
        finally:
            os.close(folder)

    def _read(self, path: bytes, offset: int, size: int) -> bytes:
        with self._at(path) as handle:
            if not _attrs(os.fstat(handle)).is_file:
                raise OSError(errno.EINVAL, "not a regular file")
            # The handle, not the path: no other file can take its place.
            file = os.open(f"/proc/self/fd/{handle}", os.O_RDONLY | os.O_CLOEXEC)
        try:
            return os.pread(file, size, offset)
        finally:
            os.close(file)
