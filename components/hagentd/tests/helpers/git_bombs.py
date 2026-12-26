"""Hostile git repositories for the limit tests of the git runner (review
B1 of TASK-210.30). Each one is small on the disk and large in memory.

- **Tree bomb**: trees that point to the same subtree many times. The pack
  is a few KiB; ``ls-tree -r`` gives ``width ** depth`` paths.
- **Delta bomb**: a pack with a small base blob and a delta of copy
  instructions that gives a very large blob. The test writes the pack and
  its index itself, so no step of the setup resolves the delta.
- **Busy pack**: many deltas that each give a blob of 16 MiB. No limit of the
  memory or the disk stops it: git only computes.
"""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import zlib
from pathlib import Path

_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def _git(bare: Path, *args: str, data: bytes | None = None) -> str:
    done = subprocess.run(  # noqa: S603 - the test git command
        ["git", "--git-dir", str(bare), *args],  # noqa: S607
        env=_ENV,
        input=data,
        check=True,
        capture_output=True,
    )
    return done.stdout.decode().strip()


def _bare(path: Path) -> Path:
    subprocess.run(  # noqa: S603 - the test git command
        ["git", "init", "-q", "--bare", "-b", "main", str(path)],  # noqa: S607
        env=_ENV,
        check=True,
    )
    return path


def tree_bomb(path: Path, *, width: int = 100, depth: int = 4) -> Path:
    """A bare repository whose ``main`` holds ``width ** depth`` paths."""
    bare = _bare(path)
    blob = _git(bare, "hash-object", "-w", "--stdin", data=b"x\n")
    lines = "".join(f"100644 blob {blob}\tf{n}\n" for n in range(width))
    tree = _git(bare, "mktree", data=lines.encode())
    for _ in range(depth - 1):
        lines = "".join(f"040000 tree {tree}\td{n}\n" for n in range(width))
        tree = _git(bare, "mktree", data=lines.encode())
    commit = _git(bare, "commit-tree", tree, "-m", "bomb")
    _git(bare, "update-ref", "refs/heads/main", commit)
    return bare


def _varint(size: int) -> bytes:
    out = bytearray()
    while True:
        byte = size & 0x7F
        size >>= 7
        out.append(byte | (0x80 if size else 0))
        if not size:
            return bytes(out)


def _header(kind: int, size: int) -> bytes:
    out = bytearray([(kind << 4) | (size & 0x0F)])
    size >>= 4
    while size:
        out[-1] |= 0x80
        out.append(size & 0x7F)
        size >>= 7
    return bytes(out)


def _object_id(kind: str, content: bytes) -> bytes:
    return hashlib.sha1(f"{kind} {len(content)}\0".encode() + content).digest()  # noqa: S324


def delta_bomb(path: Path, *, size: int, chunk: int = 1024 * 1024) -> Path:
    """A bare repository whose ``main`` holds a blob of ``size`` bytes that
    the pack stores as a delta of a few KiB (``size`` a multiple of
    ``chunk``)."""
    bare = _bare(path)
    base = b"a" * chunk
    base_id = _object_id("blob", base)
    # The copy instruction: offset 0, ``chunk`` bytes.
    size_bytes = chunk.to_bytes(3, "little")
    flags = 0x80 | sum(1 << (4 + i) for i, b in enumerate(size_bytes) if b)
    copy = bytes([flags]) + bytes(b for b in size_bytes if b)
    delta = _varint(chunk) + _varint(size) + copy * (size // chunk)
    big = hashlib.sha1(f"blob {size}\0".encode())  # noqa: S324
    for _ in range(size // chunk):
        big.update(base)
    big_id = big.digest()
    tree = b"100644 base.bin\0" + base_id + b"100644 big.bin\0" + big_id
    tree_id = _object_id("tree", tree)
    commit = (
        f"tree {tree_id.hex()}\nauthor T <t@example.invalid> 0 +0000\n"
        "committer T <t@example.invalid> 0 +0000\n\nbomb\n"
    ).encode()
    commit_id = _object_id("commit", commit)
    entries = [
        (base_id, _header(3, len(base)) + zlib.compress(base)),
        (big_id, _header(7, len(delta)) + base_id + zlib.compress(delta)),
        (tree_id, _header(2, len(tree)) + zlib.compress(tree)),
        (commit_id, _header(1, len(commit)) + zlib.compress(commit)),
    ]
    pack = bytearray(b"PACK" + struct.pack(">II", 2, len(entries)))
    offsets: dict[bytes, int] = {}
    crcs: dict[bytes, int] = {}
    for object_id, data in entries:
        offsets[object_id] = len(pack)
        crcs[object_id] = zlib.crc32(data)
        pack += data
    pack_sum = hashlib.sha1(pack).digest()  # noqa: S324
    pack += pack_sum
    ids = sorted(offsets)
    index = bytearray(b"\xfftOc" + struct.pack(">I", 2))
    for first in range(256):
        index += struct.pack(">I", sum(1 for i in ids if i[0] <= first))
    for object_id in ids:
        index += object_id
    for object_id in ids:
        index += struct.pack(">I", crcs[object_id])
    for object_id in ids:
        index += struct.pack(">I", offsets[object_id])
    index += pack_sum
    index += hashlib.sha1(index).digest()  # noqa: S324
    folder = bare / "objects" / "pack"
    (folder / f"pack-{pack_sum.hex()}.pack").write_bytes(bytes(pack))
    (folder / f"pack-{pack_sum.hex()}.idx").write_bytes(bytes(index))
    _git(bare, "update-ref", "refs/heads/main", commit_id.hex())
    return bare


def busy_pack(count: int, *, size: int = 16 * 1024 * 1024) -> bytes:
    """A pack of about 50 bytes for each blob of ``size`` bytes."""
    base = bytes(range(256)) * 256
    base_id = _object_id("blob", base)
    out = bytearray(b"PACK" + struct.pack(">II", 2, count + 1))
    out += _header(3, len(base)) + zlib.compress(base)
    # 0x80 copies 64 KiB from offset 0.
    copies = b"\x80" * (size // len(base))
    for number in range(count):
        start = b"%08d" % number
        delta = _varint(len(base)) + _varint(size + 8) + b"\x08" + start + copies
        out += _header(7, len(delta)) + base_id + zlib.compress(delta)
    return bytes(out) + hashlib.sha1(out).digest()  # noqa: S324
