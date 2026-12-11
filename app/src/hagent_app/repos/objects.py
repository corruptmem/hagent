"""Reads and writes of git objects that need no git process of their own.

A turn of a code agent runs many small git steps. Each git process costs a
few milliseconds, more than the step itself. This module holds the steps
that the app does itself (TASK-236). Terms:

- **Loose object**: one compressed file in ``objects/`` of the git
  directory. Git writes each new commit as a loose object. A repack moves
  it into a pack.
- **Loose ref**: a file in ``refs/`` that holds one object ID. A packed ref
  is a line of the file ``packed-refs``.

The reads are only a fast path. Each one returns ``None`` when the files do
not have the plain form that git writes, and the caller then asks git. So
git decides about a damaged object, a packed commit and a packed ref. Each
file has a size limit, and only a regular file counts: a read never waits,
as it would for a FIFO.

The reads do not look at the ``config`` file. With a damaged ``config``,
they still give the commit, and each later git step fails.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import struct
import zlib
from collections.abc import Collection
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}\n?", re.ASCII)
_COMMIT = re.compile(rb"commit ([0-9]+)\0tree ([0-9a-f]{40})\n")
# The most bytes of ``HEAD`` and of a ref file.
_REF_BYTES = 4096
# The most bytes of a commit object, as a file and unpacked. A commit of the
# app has less than 10 kB.
_COMMIT_BYTES = 1024 * 1024
# The type number of a blob in a pack.
_PACK_BLOB = 3


def _read(path: Path, limit: int) -> bytes | None:
    """The bytes of the regular file ``path``, or ``None`` when it is not a
    regular file or has more than ``limit`` bytes. A FIFO does not block
    (``O_NONBLOCK``), and a symbolic link fails (``O_NOFOLLOW``)."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            return None
        data = file.read(limit + 1)
    return data if len(data) <= limit else None


def _unpack(data: bytes, limit: int) -> bytes | None:
    """The unpacked ``data`` of a loose object, or ``None`` when it has more
    than ``limit`` bytes, is not complete or has data after its end."""
    stream = zlib.decompressobj()
    raw = stream.decompress(data, limit + 1)
    if len(raw) > limit or not stream.eof or stream.unused_data:
        return None
    return raw


def _names(git_dir: Path, ref: str) -> bool:
    """True when ``HEAD`` names ``ref``."""
    return _read(git_dir / "HEAD", _REF_BYTES) == f"ref: {ref}\n".encode()


def loose_commit(git_dir: Path, ref: str) -> tuple[str, str] | None:
    """The commit that the loose ref ``ref`` names, and its tree, or
    ``None`` when only git can tell. ``HEAD`` must name ``ref``, as in each
    repository of the app."""
    try:
        if not _names(git_dir, ref):
            return None
        text = (_read(git_dir / ref, _REF_BYTES) or b"").decode("ascii")
        if _SHA.fullmatch(text) is None:
            return None
        sha = text.strip()
        path = git_dir / "objects" / sha[:2] / sha[2:]
        raw = _unpack(_read(path, _COMMIT_BYTES) or b"", _COMMIT_BYTES)
    except OSError, ValueError, zlib.error:
        return None
    found = _COMMIT.match(raw or b"")
    if raw is None or found is None or _sha1(raw).hexdigest() != sha:
        return None
    if int(found.group(1)) != len(raw) - raw.index(b"\0") - 1:
        return None
    return sha, found.group(2).decode()


def unborn(git_dir: Path, ref: str) -> bool:
    """True when the files prove that ``ref``, the branch of ``HEAD``, has
    no commit yet. False means: ask git."""
    try:
        return (
            _names(git_dir, ref)
            and (git_dir / "objects").is_dir()
            and not os.path.lexists(git_dir / ref)
            and not os.path.lexists(git_dir / "packed-refs")
        )
    except OSError:
        return False


def only_branch(git_dir: Path, ref: str) -> bool:
    """True when the files prove that no branch other than ``ref`` exists.
    False means: ask git."""
    folder, name = (git_dir / ref).parent, ref.rsplit("/", 1)[-1]
    try:
        if os.path.lexists(git_dir / "packed-refs"):
            return False
        # A folder is the start of other names: ``main/x`` is a branch.
        return all(
            entry.name == name and entry.is_file(follow_symlinks=False)
            for entry in folder.iterdir()
        )
    except OSError:
        return False


def blob_pack(blobs: Collection[bytes]) -> bytes:
    """A pack with ``blobs``, the input of ``git unpack-objects``."""
    parts = [struct.pack(">4sII", b"PACK", 2, len(blobs))]
    for data in blobs:
        size = len(data)
        # The first byte holds the type and 4 bits of the size, each next
        # byte 7 bits. The high bit says that one more byte follows.
        byte, size = (_PACK_BLOB << 4) | (size & 15), size >> 4
        header = bytearray()
        while size:
            header.append(byte | 0x80)
            byte, size = size & 0x7F, size >> 7
        header.append(byte)
        parts += (bytes(header), zlib.compress(data, 1))
    pack = b"".join(parts)
    return pack + _sha1(pack).digest()


def _sha1(data: bytes) -> hashlib._Hash:
    # Git names its objects with SHA-1.
    return hashlib.sha1(data, usedforsecurity=False)
