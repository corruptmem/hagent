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
git decides about a damaged repository, a packed commit and a packed ref.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import zlib
from collections.abc import Collection
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}\n?", re.ASCII)
_COMMIT = re.compile(rb"commit [0-9]+\0tree ([0-9a-f]{40})\n")
# The type number of a blob in a pack.
_PACK_BLOB = 3


def loose_commit(git_dir: Path, ref: str) -> tuple[str, str] | None:
    """The commit that the loose ref ``ref`` names, and its tree, or
    ``None`` when only git can tell. ``HEAD`` must name ``ref``, as in each
    repository of the app."""
    try:
        if (git_dir / "HEAD").read_bytes() != f"ref: {ref}\n".encode():
            return None
        text = (git_dir / ref).read_text(encoding="ascii")
        if _SHA.fullmatch(text) is None:
            return None
        sha = text.strip()
        raw = zlib.decompress(
            (git_dir / "objects" / sha[:2] / sha[2:]).read_bytes(),
        )
    except OSError, ValueError, zlib.error:
        return None
    found = _COMMIT.match(raw)
    if found is None or _sha1(raw).hexdigest() != sha:
        return None
    return sha, found.group(1).decode()


def unborn(git_dir: Path, ref: str) -> bool:
    """True when the files prove that ``ref``, the branch of ``HEAD``, has
    no commit yet. False means: ask git."""
    try:
        return (
            (git_dir / "HEAD").read_bytes() == f"ref: {ref}\n".encode()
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
        return {entry.name for entry in folder.iterdir()} <= {name}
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
