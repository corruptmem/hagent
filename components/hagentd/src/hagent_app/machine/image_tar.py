"""The inspection of a downloaded machine image (TASK-264.2).

The file is untrusted. This program reads it as a stream and unpacks nothing.
It runs as its own process with a memory limit (``images.py`` starts it), so
that a hostile file cannot take the memory of the app. It imports only the
standard library: ``python -I image_tar.py FILE``.

It writes one JSON object: ``version``, ``size`` (the bytes of the unpacked
files), ``entries`` and ``manifest`` (the bytes of ``MANIFEST_FILE`` in base64, or
null), or ``error`` with the reason of a refusal.

The parser is small on purpose. ``tarfile`` reads an extended header of any
size into memory, so only its parser of one header block is in use here.
"""

from __future__ import annotations

import base64
import json
import lzma
import re
import resource
import sys
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BLOCK = 512
READ_BYTES = 256 * 1024
PIECE_BYTES = 1024 * 1024
# ``xz -9`` needs 65 MiB.
XZ_MEMORY_BYTES = 100 * 1024 * 1024
PROCESS_MEMORY_BYTES = 512 * 1024 * 1024
PROCESS_CPU_SECONDS = 300
MAX_UNPACKED_BYTES = 4 * 1024 * 1024 * 1024
MAX_ENTRIES = 300_000
MAX_NAME_BYTES = 48 * 1024 * 1024
MAX_PATH_BYTES = 4096
MAX_HEADER_BYTES = 64 * 1024
MAX_VERSION_FILE_BYTES = 4096
# The limit of ``manifest.py``. This program imports only the standard library.
MAX_MANIFEST_BYTES = 64 * 1024
MAX_LINK_STEPS = 40
DISK_BLOCK = 4096

VERSION_FILE = "etc/hagent-image"
MANIFEST_FILE = "etc/hagent-manifest.json"
# The files that the check reads, and the limit of each one.
READ_FILES = {
    VERSION_FILE: MAX_VERSION_FILE_BYTES,
    MANIFEST_FILE: MAX_MANIFEST_BYTES,
}
MOUNT_FOLDERS = ("hagent/ipc", "hagent/bin", "hagent/run")
# An Incus image with its own metadata has these at the top.
FOREIGN_METADATA = ("metadata.yaml", "templates")
_VERSION = re.compile(rb"(?m)^IMAGE_VERSION=([0-9]{1,6})$")

DIR, FILE, LINK, OTHER = "dir", "file", "link", "other"


class RefusedError(Exception):
    """The file is no machine image that hagent takes."""


def _refuse(message: str) -> RefusedError:
    return RefusedError(message)


class _Stream:
    """The unpacked bytes of one xz file, with a limit."""

    def __init__(self, path: Path, limit: int) -> None:
        self._pieces = self._unpack(path)
        self._limit = limit
        self._total = 0
        self._rest = b""

    def _unpack(self, path: Path) -> Iterator[bytes]:
        xz = lzma.LZMADecompressor(lzma.FORMAT_XZ, memlimit=XZ_MEMORY_BYTES)
        with path.open("rb") as handle:
            while not xz.eof:
                data = handle.read(READ_BYTES) if xz.needs_input else b""
                if xz.needs_input and not data:
                    msg = "the file ends too early"
                    raise _refuse(msg)
                try:
                    piece = xz.decompress(data, PIECE_BYTES)
                except lzma.LZMAError as err:
                    msg = f"the file is no valid xz file: {err}"
                    raise _refuse(msg) from err
                self._total += len(piece)
                if self._total > self._limit:
                    msg = f"the unpacked file is larger than {self._limit} bytes"
                    raise _refuse(msg)
                if piece:
                    yield piece
            if xz.unused_data or handle.read(1):
                msg = "the file has data after its end"
                raise _refuse(msg)

    def read(self, size: int) -> bytes:
        """Exactly ``size`` bytes, for small sizes only."""
        parts = [self._rest]
        have = len(self._rest)
        while have < size:
            piece = next(self._pieces, None)
            if piece is None:
                msg = "the tar file ends too early"
                raise _refuse(msg)
            parts.append(piece)
            have += len(piece)
        data = b"".join(parts)
        self._rest = data[size:]
        return data[:size]

    def skip(self, size: int) -> None:
        while size > len(self._rest):
            size -= len(self._rest)
            piece = next(self._pieces, None)
            if piece is None:
                msg = "the tar file ends too early"
                raise _refuse(msg)
            self._rest = piece
        self._rest = self._rest[size:]

    def only_zeros_left(self) -> bool:
        good = not self._rest.strip(b"\0")
        for piece in self._pieces:
            good = good and not piece.strip(b"\0")
        return good


def _padded(size: int) -> int:
    return -(-size // BLOCK) * BLOCK


def _text(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def _pax(data: bytes) -> dict[str, str]:
    """The records of an extended header: ``LENGTH KEY=VALUE\\n``."""
    found: dict[str, str] = {}
    while data:
        head, space, _ = data.partition(b" ")
        if not space or not head.isdigit() or len(head) > len(str(MAX_HEADER_BYTES)):
            msg = "the tar file has a damaged extended header"
            raise _refuse(msg)
        length = int(head)
        record = data[len(head) + 1 : length]
        key, equals, value = record.partition(b"=")
        if length > len(data) or not equals or not value.endswith(b"\n"):
            msg = "the tar file has a damaged extended header"
            raise _refuse(msg)
        found[_text(key)] = _text(value[:-1])
        data = data[length:]
    return found


@dataclass(slots=True)
class _Entry:
    info: tarfile.TarInfo
    name: str
    link: str
    size: int


_EXTENDED = frozenset(
    {
        tarfile.GNUTYPE_LONGNAME,
        tarfile.GNUTYPE_LONGLINK,
        tarfile.XHDTYPE,
        tarfile.SOLARIS_XHDTYPE,
        tarfile.XGLTYPE,
    }
)


@dataclass(slots=True)
class _Extended:
    """The extended headers before one entry."""

    name: str | None = None
    link: str | None = None
    pax: dict[str, str] = field(default_factory=dict)

    def read(self, info: tarfile.TarInfo, stream: _Stream) -> None:
        if info.size > MAX_HEADER_BYTES:
            msg = "the tar file has an extended header that is too large"
            raise _refuse(msg)
        data = stream.read(_padded(info.size))[: info.size]
        if info.type == tarfile.GNUTYPE_LONGNAME:
            self.name = _text(data.split(b"\0", 1)[0])
        elif info.type == tarfile.GNUTYPE_LONGLINK:
            self.link = _text(data.split(b"\0", 1)[0])
        elif info.type != tarfile.XGLTYPE:
            self.pax = _pax(data)
        elif {"path", "linkpath", "size"} & _pax(data).keys():
            msg = "the tar file changes each entry with a global header"
            raise _refuse(msg)

    def entry(self, info: tarfile.TarInfo) -> _Entry:
        if any(key.startswith("GNU.sparse") for key in self.pax):
            msg = "the tar file has a sparse file"
            raise _refuse(msg)
        size = self.pax.get("size", str(info.size))
        if not re.fullmatch(r"[0-9]{1,19}", size):
            msg = "the tar file has an entry with a bad size"
            raise _refuse(msg)
        name = info.name if self.name is None else self.name
        link = info.linkname if self.link is None else self.link
        return _Entry(
            info, self.pax.get("path", name), self.pax.get("linkpath", link), int(size)
        )


def _entries(stream: _Stream) -> Iterator[_Entry]:
    """Each entry. The caller reads or skips the data of the entry."""
    extended = _Extended()
    while (block := stream.read(BLOCK)).strip(b"\0"):
        try:
            info = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
        except tarfile.TarError as err:
            msg = f"the file is no valid tar file: {err}"
            raise _refuse(msg) from err
        if info.size < 0:
            msg = "the tar file has an entry with a bad size"
            raise _refuse(msg)
        if info.type in _EXTENDED:
            extended.read(info, stream)
            continue
        yield extended.entry(info)
        extended = _Extended()
    if extended != _Extended() or not stream.only_zeros_left():
        msg = "the tar file has data after its end"
        raise _refuse(msg)


def _shown(name: str) -> str:
    return ascii(name[:200])


def _clean(name: str, what: str) -> str:
    """The path below the root. ``""`` is the root."""
    if (
        not name
        or "\0" in name
        or len(name.encode("utf-8", "surrogateescape")) > MAX_PATH_BYTES
    ):
        msg = f"the tar file has {what} with a bad name"
        raise _refuse(msg)
    parts = name.split("/")
    if name.startswith("/") or ".." in parts:
        msg = f"the tar file has {what} outside its root: {_shown(name)}"
        raise _refuse(msg)
    return "/".join(p for p in parts if p not in {"", "."})


def _climbs_out(path: str, target: str) -> bool:
    """True for a relative link target that goes above the root. An absolute
    target starts at the root of the machine, so it stays inside."""
    depth = 0 if target.startswith("/") else path.count("/")
    for part in target.split("/"):
        if part == "..":
            depth -= 1
            if depth < 0:
                return True
        elif part not in {"", "."}:
            depth += 1
    return False


@dataclass(slots=True)
class _Tree:
    kinds: dict[str, str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    programs: set[str] = field(default_factory=set)
    read: dict[str, bytes] = field(default_factory=dict)
    size: int = 0
    names: int = 0

    def add(self, entry: _Entry, stream: _Stream) -> None:
        path = _clean(entry.name, "an entry")
        info = entry.info
        kind = self._kind(entry, path)
        self.names += len(entry.name) + len(entry.link)
        if len(self.kinds) >= MAX_ENTRIES or self.names > MAX_NAME_BYTES:
            msg = f"the tar file has too many entries (limit {MAX_ENTRIES})"
            raise _refuse(msg)
        if path in self.kinds and not kind == self.kinds[path] == DIR:
            msg = f"the tar file has two entries for {_shown(path)}"
            raise _refuse(msg)
        self.kinds[path] = kind
        if kind == FILE and info.mode & 0o111:
            self.programs.add(path)
        # As GNU tar: only a regular file has data.
        if not info.isreg():
            if entry.size:
                msg = f"the tar file has data for {_shown(path)}, which is no file"
                raise _refuse(msg)
            return
        self.size += -(-entry.size // DISK_BLOCK) * DISK_BLOCK
        if path in READ_FILES:
            if entry.size > READ_FILES[path]:
                msg = f"/{path} is too large"
                raise _refuse(msg)
            self.read[path] = stream.read(_padded(entry.size))[: entry.size]
            return
        stream.skip(_padded(entry.size))

    def _kind(self, entry: _Entry, path: str) -> str:
        info = entry.info
        if path == "" and not info.isdir():
            msg = "the root of the tar file is no folder"
            raise _refuse(msg)
        if info.type in {tarfile.REGTYPE, tarfile.AREGTYPE}:
            return FILE
        if info.isdir():
            return DIR
        if info.issym():
            if (
                not entry.link
                or "\0" in entry.link
                or len(entry.link) > MAX_PATH_BYTES
                or _climbs_out(path, entry.link)
            ):
                msg = f"the tar file has a link that leaves its root: {_shown(path)}"
                raise _refuse(msg)
            self.links[path] = entry.link
            return LINK
        if info.islnk():
            target = _clean(entry.link, "a hard link")
            if self.kinds.get(target) != FILE:
                msg = f"the tar file has a hard link to no file: {_shown(path)}"
                raise _refuse(msg)
            if target in self.programs:
                self.programs.add(path)
            return FILE
        # Incus leaves out /dev, and the machine gets its own.
        if (info.isfifo() or info.isdev()) and path.startswith("dev/"):
            return OTHER
        msg = f"the tar file has an entry of a type that is not allowed: {_shown(path)}"
        raise _refuse(msg)

    def check_parents(self) -> None:
        """No entry goes through a link or a file, in any order."""
        good: set[str] = {""}
        for path in self.kinds:
            parent = path.rpartition("/")[0]
            seen = []
            while parent not in good:
                if self.kinds.get(parent, DIR) != DIR:
                    msg = f"the tar file writes through a link: {_shown(path)}"
                    raise _refuse(msg)
                seen.append(parent)
                parent = parent.rpartition("/")[0]
            good.update(seen)

    def resolve(self, path: str) -> str | None:
        """The path of ``path`` after each link, or ``None``."""
        todo = path.split("/")[::-1]
        at: list[str] = []
        steps = 0
        while todo:
            part = todo.pop()
            if part in {"", "."}:
                continue
            if part == "..":
                del at[-1:]
                continue
            here = "/".join([*at, part])
            target = self.links.get(here)
            if target is None:
                at.append(part)
                continue
            steps += 1
            if steps > MAX_LINK_STEPS:
                return None
            if target.startswith("/"):
                at = []
            todo.extend(target.split("/")[::-1])
        return "/".join(at)


def _manifest(tree: _Tree) -> str | None:
    """The manifest in base64, or ``None`` when the image has none."""
    data = tree.read.get(MANIFEST_FILE)
    if data is None:
        if MANIFEST_FILE in tree.kinds:
            msg = f"/{MANIFEST_FILE} is no regular file"
            raise _refuse(msg)
        return None
    if not data:
        # The app stores empty bytes for an image with no manifest.
        msg = f"/{MANIFEST_FILE} is empty"
        raise _refuse(msg)
    return base64.b64encode(data).decode("ascii")


def inspect(path: Path, *, limit: int = MAX_UNPACKED_BYTES) -> dict[str, Any]:
    """The facts of the image in ``path``. Raise ``RefusedError``."""
    stream = _Stream(path, limit)
    tree = _Tree()
    for entry in _entries(stream):
        tree.add(entry, stream)
    tree.check_parents()
    for name in FOREIGN_METADATA:
        if name in tree.kinds:
            msg = (
                f"the file has its own Incus metadata ({name}). hagent takes only a"
                " root file system"
            )
            raise _refuse(msg)
    init = tree.resolve("sbin/init")
    if init not in tree.programs or init.rpartition("/")[2] != "systemd":
        msg = "the file has no root file system with systemd as /sbin/init"
        raise _refuse(msg)
    for folder in MOUNT_FOLDERS:
        if tree.kinds.get(folder) != DIR or any(
            p.startswith(folder + "/") for p in tree.kinds
        ):
            msg = f"the image has no empty folder /{folder}"
            raise _refuse(msg)
    versions = _VERSION.findall(tree.read.get(VERSION_FILE, b""))
    if len(versions) != 1:
        msg = f"the image has no IMAGE_VERSION in /{VERSION_FILE}"
        raise _refuse(msg)
    return {
        "version": int(versions[0]),
        "size": tree.size,
        "entries": len(tree.kinds),
        "manifest": _manifest(tree),
    }


def main() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (PROCESS_MEMORY_BYTES, PROCESS_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (PROCESS_CPU_SECONDS, PROCESS_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    found: dict[str, object]
    try:
        found = {**inspect(Path(sys.argv[1]))}
    except RefusedError as err:
        found = {"error": str(err)}
    except MemoryError:
        found = {"error": "the check of the file needs too much memory"}
    # A pipe has no file size limit.
    sys.stdout.write(json.dumps(found))


if __name__ == "__main__":
    main()
