"""The files of a machine for the operator (TASK-210.14): of the machine that
runs now, or of one of its versions (TASK-293.18, ``snapshot_files.py``).

The machine is hostile: root in it makes each file, name and link. So:

- The app reads the machine only through the Incus API of the instance
  (``sftp.py``), never through a path of the host. A version is a read-only
  folder of the host: ``SnapshotReader`` follows no link there.
- The app follows the symbolic links itself, one part of the path at a time
  and at most ``links`` of them. Then it opens a path with no link. If the
  machine changes a part between the check and the open, the new path still
  resolves inside the machine.
- The app opens only a regular file. It checks the type before the open (a
  FIFO blocks the open) and again on the open file.
- It does not read below ``/proc`` and ``/sys``. A file there is a call to
  the kernel: it can have no end, and it gives no size. SFTP gives no type of
  a file system, so the app does not know a kernel file system that root in
  the machine mounted at another place. The limits stop such a read.
- Each request has a limit for bytes, entries, lines, time and parallel
  requests. Views and downloads have their own places, so a long download
  stops no view. No request takes the lock of the agent or of the machine.
- A machine that does not run gives its state. The app does not start it. A
  version needs no machine that runs.
- A stop or a restart of the machine ends its open reads first, and refuses
  new ones until the stop is done (``stopping``, TASK-239). An open SFTP
  session keeps the machine busy: Incus then kills it only after 30 s.

A **path token** is a path as text: each byte that is not UTF-8 is ``%XX``,
and ``%`` is ``%25``. A file name of Linux has no character set, and JSON has
no bytes.

A file can hold a key. No log, no table and no message of an error gets the
content or the name of a file.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import stat
import unicodedata
from collections import Counter
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, unquote_to_bytes

from aiohttp import ClientError

from hagent_app.machine.sftp import Attrs, SftpClient, SftpError, SftpProtocolError
from hagent_app.machine.snapshot_files import SnapshotReader
from hagent_app.machine.versions import VersionError

if TYPE_CHECKING:
    from hagent_app.machine.incus import IncusClient
    from hagent_app.machine.lifecycle import Machines

# The first directory, if the machine has it: the code of the default agent.
HOME = b"/srv/agent"
KERNEL = (b"proc", b"sys")
MAX_PATH = 4096
KIB = 1024
# Time kept before the view deadline so link resolution does not turn a
# finished directory listing into a 504 timeout.
LINK_DEADLINE_MARGIN = 0.25


@dataclass(frozen=True, slots=True)
class Limits:
    """The limits of one request. ``seconds`` covers a whole view request,
    and each single read of a download."""

    view_bytes: int = 512 * KIB
    entries: int = 2000
    # The bytes of all names of a list.
    list_bytes: int = 256 * KIB
    lines: int = 5000
    line_chars: int = 2000
    seconds: float = 10.0
    download_bytes: int = 256 * KIB * KIB
    download_seconds: float = 600.0
    # A download ends after this time in which the browser takes no byte.
    stall_seconds: float = 30.0
    links: int = 40
    # The parts of a path with the parts of each link on the way.
    parts: int = 256
    # The link entries of one directory listing that the app resolves, and the
    # time budget for all of them.
    list_links: int = 100
    list_link_seconds: float = 2.0
    # The parallel views, and the parallel downloads, of one agent and of all.
    agent_requests: int = 3
    all_requests: int = 8


class BrowseError(Exception):
    """A request that the app refuses. ``details`` goes to the UI."""

    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def parse_path(token: str) -> bytes:
    """The path of a path token, with no empty part and no ``.``."""
    try:
        raw = unquote_to_bytes(token)
    except UnicodeEncodeError as err:
        raise BrowseError("bad_request", "path is not a path token") from err
    if not raw.startswith(b"/") or b"\0" in raw or len(raw) > MAX_PATH:
        raise BrowseError("bad_request", "path must be an absolute path")
    parts = [p for p in raw.split(b"/") if p not in {b"", b"."}]
    if b".." in parts:
        raise BrowseError("bad_request", "path must not have a part '..'")
    return b"/" + b"/".join(parts)


def path_token(path: bytes) -> str:
    """``path`` as text. ``parse_path`` gives the same bytes back."""
    text = path.decode("utf-8", "surrogateescape").replace("%", "%25")
    return "".join(
        f"%{ord(c) - 0xDC00:02X}" if "\udc80" <= c <= "\udcff" else c for c in text
    )


def shown(name: bytes) -> str:
    """A name as text. A byte that is not UTF-8 becomes U+FFFD. The UI marks
    the control characters."""
    return name.decode("utf-8", "replace")


def download_name(path: bytes) -> str:
    """A file name for the browser: no control character, no character that
    hides or turns text, no separator, no dot at the end, at most 200
    characters."""
    name = shown(path.rsplit(b"/", 1)[-1])
    safe = "".join(
        "_" if (unicodedata.category(c)[0] in "CZ" and c != " ") or c in '/\\:"' else c
        for c in name
    )
    return safe[-200:].lstrip(" ").rstrip(" .") or "file"


def content_disposition(path: bytes) -> str:
    name = download_name(path)
    plain = "".join(
        c if c.isascii() and (c.isalnum() or c in "._-") else "_" for c in name
    )
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"


_TYPES = (
    (b"SQLite format 3\0", "SQLite database"),
    (b"\x7fELF", "Program (ELF)"),
    (b"\x89PNG\r\n\x1a\n", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF8", "GIF image"),
    (b"%PDF-", "PDF document"),
    (b"PK\x03\x04", "ZIP archive"),
    (b"\x1f\x8b", "gzip archive"),
    (b"\x28\xb5\x2f\xfd", "zstd archive"),
    (b"\xfd7zXZ\0", "xz archive"),
)


def _binary_type(head: bytes) -> str:
    return next((t for magic, t in _TYPES if head.startswith(magic)), "Binary file")


def _as_text(data: bytes, *, whole: bool) -> str | None:
    """``data`` as text, or ``None`` for a binary file. With ``whole`` false,
    a character that the end cuts is no fault."""
    if b"\0" in data or data.startswith(b"%PDF-"):
        return None
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(data, final=whole)
    except UnicodeDecodeError:
        return None


def _entry_type(attrs: Attrs) -> str:
    if attrs.is_dir:
        return "directory"
    if attrs.is_file:
        return "file"
    return "link" if attrs.is_link else "special"


def _special_type(attrs: Attrs) -> str:
    if stat.S_ISFIFO(attrs.mode):
        return "Named pipe"
    if stat.S_ISSOCK(attrs.mode):
        return "Socket"
    if stat.S_ISCHR(attrs.mode) or stat.S_ISBLK(attrs.mode):
        return "Device"
    return "Special file"


def _time(attrs: Attrs) -> str:
    return datetime.fromtimestamp(attrs.mtime, UTC).isoformat()


@dataclass(frozen=True, slots=True)
class Download:
    """An open file. ``chunks`` gives exactly ``size`` bytes, or it fails."""

    path: bytes
    size: int
    chunks: AsyncIterator[bytes]


class MachineFiles:
    """The read requests. ``starting`` tells that a step of the outer shell
    runs for an agent that is on. ``version_root`` gives the folder of a
    version on the host, or ``None`` when the app cannot see it
    (``MachineVersions.folder``)."""

    def __init__(
        self,
        incus: IncusClient,
        machines: Machines,
        starting: Callable[[str], Awaitable[bool]],
        limits: Limits | None = None,
        *,
        version_root: Callable[[str, str], Awaitable[Path | None]] | None = None,
    ) -> None:
        self._incus = incus
        self._machines = machines
        self._starting = starting
        self._limits = limits or Limits()
        self._version_root = version_root
        self._views: Counter[str] = Counter()
        self._downloads: Counter[str] = Counter()
        # The reads of the repository mirror (TASK-241.7): their own places,
        # so a long sync stops no view of the operator.
        self._mirrors: Counter[str] = Counter()
        # The open SFTP connections of each agent, and the agents whose
        # machine stops now (TASK-239).
        self._open: dict[str, set[SftpClient]] = {}
        self._stopping: Counter[str] = Counter()
        # The number of stops of each agent that began. A read that began
        # before a stop and opens after it compares this number (review I1).
        self._stop_count: Counter[str] = Counter()
        # The open connections that a stop ended.
        self._ended: set[SftpClient] = set()

    @property
    def stall_seconds(self) -> float:
        return self._limits.stall_seconds

    # --------------------------------------------------------- requests

    async def view(
        self, agent_id: str, token: str | None, version: str | None = None
    ) -> dict[str, Any]:
        """A directory with its entries, or a file with its text. With no
        path: ``HOME``, else ``/``. With no ``version``: of the machine now."""
        path = HOME if token is None else parse_path(token)
        limits = self._limits
        with self._slot(self._views, agent_id), _errors():
            deadline = asyncio.get_running_loop().time() + limits.seconds
            async with (
                asyncio.timeout_at(deadline),
                self._files(agent_id, version) as sftp,
            ):
                try:
                    found, attrs = await self._walk(sftp, path)
                    if token is None and not attrs.is_dir:
                        found, attrs = await self._walk(sftp, b"/")
                except BrowseError, SftpError:
                    if token is not None:
                        raise
                    found, attrs = await self._walk(sftp, b"/")
                if attrs.is_dir:
                    return await self._directory(sftp, found, attrs, deadline)
                return await self._file(sftp, found, attrs)

    @asynccontextmanager
    async def download(
        self, agent_id: str, token: str, version: str | None = None
    ) -> AsyncIterator[Download]:
        """Open a file for a download."""
        path = parse_path(token)
        limits = self._limits
        with self._slot(self._downloads, agent_id), _errors():
            async with (
                asyncio.timeout(limits.download_seconds),
                _connected(self._files(agent_id, version), limits.seconds) as sftp,
            ):
                async with asyncio.timeout(limits.seconds):
                    found, attrs = await self._walk(sftp, path)
                    if not attrs.is_file:
                        raise BrowseError("not_a_file", "this is not a file")
                    handle, attrs = await sftp.open(found)
                if not attrs.is_file:
                    raise BrowseError("not_a_file", "this is not a file")
                if attrs.size > limits.download_bytes:
                    raise BrowseError(
                        "too_large",
                        "the file is above the limit of a download "
                        f"({limits.download_bytes // KIB**2} MiB)",
                    )
                if not attrs.size and await self._has_bytes(sftp, handle):
                    raise BrowseError(
                        "no_size",
                        "the machine gives no size for this file, so a download"
                        " cannot show that it is complete",
                    )
                yield Download(
                    found, attrs.size, self._chunks(sftp, handle, attrs.size)
                )

    @asynccontextmanager
    async def reader(self, agent_id: str) -> AsyncIterator[SftpClient]:
        """An open connection for the mirror of a machine repository
        (``mirror.py``, TASK-241.7). The caller sets the time limit. A stop
        of the machine ends it, as it ends a view. Each fault is a
        ``BrowseError`` with a fixed text."""
        with self._slot(self._mirrors, agent_id), _errors():
            async with self._connect(agent_id) as sftp:
                yield sftp

    @contextlib.contextmanager
    def stopping(self, agent_id: str) -> Iterator[None]:
        """Hold it around a stop of the machine of the agent
        (``Machines.stopping``). It ends each open read of the machine, and
        refuses new reads until the block ends."""
        self._stopping[agent_id] += 1
        self._stop_count[agent_id] += 1
        try:
            for sftp in list(self._open.get(agent_id, ())):
                self._ended.add(sftp)
                sftp.abort()
            yield
        finally:
            self._stopping[agent_id] -= 1
            if not self._stopping[agent_id]:
                del self._stopping[agent_id]

    # ------------------------------------------------------------ steps

    def places(self) -> int:
        """The number of the requests that run now."""
        return self._views.total() + self._downloads.total() + self._mirrors.total()

    @contextlib.contextmanager
    def _slot(self, places: Counter[str], agent_id: str) -> Iterator[None]:
        """One of the parallel ``places``. A hostile file can hold a request
        until its time limit, so a request never waits for another one."""
        if (
            places[agent_id] >= self._limits.agent_requests
            or places.total() >= self._limits.all_requests
        ):
            raise BrowseError("busy", "too many file requests run now; try again")
        places[agent_id] += 1
        try:
            yield
        finally:
            places[agent_id] -= 1
            if not places[agent_id]:
                del places[agent_id]

    def _files(
        self, agent_id: str, version: str | None
    ) -> contextlib.AbstractAsyncContextManager[Reader]:
        return (
            self._connect(agent_id)
            if version is None
            else self._snapshot(agent_id, version)
        )

    @asynccontextmanager
    async def _snapshot(self, agent_id: str, version: str) -> AsyncIterator[Reader]:
        """The files of a version. A stop of the machine does not end it."""
        root = None
        if self._version_root is not None:
            try:
                root = await self._version_root(agent_id, version)
            except VersionError as err:
                raise BrowseError(err.code, err.message) from err
        if root is None:
            raise BrowseError(
                "version_unavailable",
                "the app cannot read the snapshots of the pool; "
                "see deploy/machine/README.md",
            )
        # One entry more than the limit shows that there are more.
        yield SnapshotReader(root, self._limits.entries + 1)

    async def _has_bytes(self, sftp: Reader, handle: bytes) -> bool:
        async with asyncio.timeout(self._limits.seconds):
            return bool(await sftp.read(handle, 0, 1))

    @asynccontextmanager
    async def _connect(self, agent_id: str) -> AsyncIterator[SftpClient]:
        """Connect to the machine of the agent if it runs."""
        if self._stopping[agent_id]:
            raise _stops()
        # A stop that begins from here on ends this read: also a stop that
        # begins and ends while the open waits (review I1).
        began = self._stop_count[agent_id]
        machine = await self._machines.find(agent_id)
        state: str = (
            "missing" if machine is None else await self._machines.state(agent_id)
        )
        if machine is None or state != "running":
            if state in {"missing", "stopped"} and await self._starting(agent_id):
                state = "starting"
            raise BrowseError(
                "machine_not_running", "the machine does not run", {"state": state}
            )
        async with self._incus.files(machine.name, machine.paths) as sftp:
            if self._stop_count[agent_id] != began:
                raise _stops()
            clients = self._open.setdefault(agent_id, set())
            clients.add(sftp)
            try:
                yield sftp
            except (SftpProtocolError, EOFError, OSError, ClientError) as err:
                # A stop ended the connection: say so, not "no connection".
                # Each stop ends each registered connection, so only an ended
                # one can fail for a stop.
                if sftp in self._ended:
                    raise _stops() from err
                raise
            finally:
                self._ended.discard(sftp)
                clients.discard(sftp)
                if not clients:
                    del self._open[agent_id]

    async def _walk(self, sftp: Reader, path: bytes) -> tuple[bytes, Attrs]:
        return await walk(
            sftp, path, links=self._limits.links, parts=self._limits.parts
        )

    async def _directory(
        self, sftp: Reader, path: bytes, dir_attrs: Attrs, deadline: float
    ) -> dict[str, Any]:
        """The entries. The client makes the path of an entry: the path of
        the directory, ``/`` and the token of the name. ``token`` stands only
        where it differs from the name. So a long path is not in each entry.

        A symbolic link gets ``target_type`` (``directory``, ``file`` or
        ``special``) when its target resolves inside the machine within the
        listing limits."""
        found: list[tuple[bytes, Attrs]] = []
        more, size = False, 0
        async with contextlib.aclosing(sftp.entries(path)) as entries:
            async for entry in entries:
                size += len(entry[0])
                if len(found) >= self._limits.entries or size > self._limits.list_bytes:
                    more = True
                    break
                found.append(entry)
        found.sort(key=lambda e: (not e[1].is_dir, e[0]))
        targets = await self._resolve_links(sftp, (path, dir_attrs), found, deadline)
        rows = [(name, attrs, targets.get(i)) for i, (name, attrs) in enumerate(found)]
        rows.sort(key=lambda r: (not (r[1].is_dir or r[2] == "directory"), r[0]))
        return {
            "type": "directory",
            **_place(path),
            "entries": [
                {
                    **_names(name),
                    "type": _entry_type(attrs),
                    **({"target_type": target} if target is not None else {}),
                    "size": attrs.size if attrs.is_file else None,
                }
                for name, attrs, target in rows
            ],
            "more": more,
        }

    async def _resolve_links(
        self,
        sftp: Reader,
        directory: tuple[bytes, Attrs],
        found: list[tuple[bytes, Attrs]],
        deadline: float,
    ) -> dict[int, str]:
        """Resolve up to ``list_links`` symbolic links within
        ``list_link_seconds`` and the time left before ``deadline``. A link
        that fails to resolve is omitted."""
        limits = self._limits
        targets: dict[int, str] = {}
        now = asyncio.get_running_loop().time()
        margin = min(LINK_DEADLINE_MARGIN, limits.seconds / 4)
        link_deadline = min(now + limits.list_link_seconds, deadline - margin)
        if link_deadline <= now:
            return targets
        path, dir_attrs = directory
        base = [p for p in path.split(b"/") if p]
        tried = 0
        budget = asyncio.timeout_at(link_deadline)
        try:
            async with budget:
                for i, (name, attrs) in enumerate(found):
                    if not attrs.is_link:
                        continue
                    if tried >= limits.list_links:
                        break
                    tried += 1
                    target = await _resolve_link(sftp, base, name, dir_attrs, limits)
                    if target is not None:
                        targets[i] = target
        except TimeoutError:
            if not budget.expired():
                raise
        return targets

    async def _file(self, sftp: Reader, path: bytes, attrs: Attrs) -> dict[str, Any]:
        """The text of a small text file. Else only the size and the type."""
        limits = self._limits
        data = b""
        if attrs.is_file:
            handle, attrs = await sftp.open(path)
        large = attrs.size > limits.view_bytes
        answer = {
            "type": "file",
            **_place(path),
            "size": attrs.size,
            "modified_at": _time(attrs),
            "download": attrs.is_file and attrs.size <= limits.download_bytes,
        }
        if not attrs.is_file:
            return {**answer, "kind": "special", "label": _special_type(attrs)}
        # The size can be wrong (the file grows), so the read has its own
        # limit: one byte more shows that the file is too large.
        want = READ_HEAD if large else limits.view_bytes + 1
        while len(data) < want:
            part = await sftp.read(handle, len(data), want - len(data))
            if not part:
                break
            data += part
        large = large or len(data) > limits.view_bytes
        if data and not attrs.size:
            # A file of the kernel: a download cannot know its end.
            answer["download"] = False
        text = _as_text(data, whole=not large)
        if text is None:
            return {**answer, "kind": "binary", "label": _binary_type(data)}
        if large:
            return {**answer, "kind": "large", "label": "Text file"}
        lines = text.removesuffix("\n").split("\n") if text else []
        first = [x.removesuffix("\r") for x in lines[: limits.lines]]
        cut = [
            f"{line[: limits.line_chars]}…" if len(line) > limits.line_chars else line
            for line in first
        ]
        return {
            **answer,
            "size": len(data),
            "kind": "text",
            "label": "Text file",
            "text": "\n".join(cut),
            "lines": len(lines),
            "shown_lines": len(cut),
            "cut_lines": sum(len(line) > limits.line_chars for line in first),
        }

    async def _chunks(
        self, sftp: Reader, handle: bytes, size: int
    ) -> AsyncIterator[bytes]:
        """The bytes of the file up to its size at the open. A file that
        became shorter fails, so no short file looks complete."""
        at = 0
        while at < size:
            async with asyncio.timeout(self._limits.seconds):
                part = await sftp.read(handle, at, size - at)
            if not part:
                raise BrowseError("changed", "the file changed during the download")
            at += len(part)
            yield part


class Reader(Protocol):
    """The read calls of ``SftpClient`` that a view, a walk and a copy use.
    ``SnapshotReader`` has them for a version. The mirror of machine
    repositories (``mirror.py``) reads through it; tests give a local
    folder."""

    async def lstat(self, path: bytes) -> Attrs: ...

    async def readlink(self, path: bytes) -> bytes: ...

    def entries(self, path: bytes) -> AsyncGenerator[tuple[bytes, Attrs]]: ...

    async def open(self, path: bytes) -> tuple[bytes, Attrs]: ...

    async def read(self, handle: bytes, offset: int, count: int) -> bytes: ...

    async def close(self, handle: bytes) -> None: ...


async def walk(
    sftp: Reader, path: bytes, *, links: int, parts: int
) -> tuple[bytes, Attrs]:
    """Follow each link of ``path``, at most ``links`` links and ``parts``
    parts. Return the path with no link, and the facts of its end."""
    return await _walk_from(sftp, path, None, links=links, parts=parts)


async def _walk_from(
    sftp: Reader,
    path: bytes,
    start: tuple[list[bytes], Attrs] | None,
    *,
    links: int,
    parts: int,
) -> tuple[bytes, Attrs]:
    if start is None:
        done: list[bytes] = []
        attrs = await sftp.lstat(b"/")
    else:
        done, attrs = list(start[0]), start[1]
    todo = [p for p in path.split(b"/") if p][::-1]
    found_links = found_parts = 0
    while todo:
        found_parts += 1
        if found_parts > parts:
            raise BrowseError("not_found", "the path has too many parts")
        part = todo.pop()
        if part == b".":
            continue
        if part == b"..":
            # The walk resolved each earlier part, so this is its parent.
            del done[-1:]
            attrs = await sftp.lstat(b"/" + b"/".join(done))
            continue
        here = b"/" + b"/".join([*done, part])
        attrs = await sftp.lstat(here)
        if attrs.is_link:
            found_links += 1
            if found_links > links:
                raise BrowseError("not_found", "the path has too many links")
            target = await sftp.readlink(here)
            if target.startswith(b"/"):
                done = []
                attrs = await sftp.lstat(b"/")
            todo.extend([p for p in target.split(b"/") if p][::-1])
            continue
        done.append(part)
        if done[0] in KERNEL:
            raise BrowseError(
                "kernel_files", "the app does not read the files of the kernel"
            )
        if todo and not attrs.is_dir:
            raise BrowseError("not_found", "no file at this path")
    return b"/" + b"/".join(done), attrs


async def _resolve_link(
    sftp: Reader,
    base: list[bytes],
    name: bytes,
    dir_attrs: Attrs,
    limits: Limits,
) -> str | None:
    """The kind of the target of the link ``name`` in the resolved directory
    ``base``, or ``None`` when it is broken, loops, enters kernel files or
    passes a limit."""
    if limits.links < 1:
        return None
    here = b"/" + b"/".join([*base, name])
    try:
        target = await sftp.readlink(here)
        if not target:
            return None
        start = None if target.startswith(b"/") else (base, dir_attrs)
        _, end = await _walk_from(
            sftp, target, start, links=limits.links - 1, parts=limits.parts
        )
    except BrowseError, SftpError:
        return None
    return None if end.is_link else _entry_type(end)


def _stops() -> BrowseError:
    """The error of a read of a machine that stops now."""
    return BrowseError(
        "machine_not_running", "the machine stops now", {"state": "stopping"}
    )


# The bytes of a large file that show its type.
READ_HEAD = 4 * KIB


def _names(name: bytes) -> dict[str, str]:
    """The name of an entry, and its token if that is another text."""
    text, token = shown(name), path_token(name)
    return {"name": text} if token == text else {"name": text, "token": token}


def _place(path: bytes) -> dict[str, Any]:
    """The name, the path token and the directories above, the root first."""
    parts = [p for p in path.split(b"/") if p]
    return {
        "name": shown(parts[-1]) if parts else "/",
        "path": path_token(path),
        "parents": [
            {
                "name": shown(parts[n - 1]) if n else "/",
                "path": path_token(b"/" + b"/".join(parts[:n])),
            }
            for n in range(len(parts))
        ],
    }


@asynccontextmanager
async def _connected(
    connection: contextlib.AbstractAsyncContextManager[Reader], seconds: float
) -> AsyncIterator[Reader]:
    """Open ``connection`` with a time limit for the open only."""
    async with asyncio.timeout(seconds):
        sftp = await connection.__aenter__()
    try:
        yield sftp
    except BaseException as err:
        # The connection sees the error, as in an ``async with`` block.
        if not await connection.__aexit__(type(err), err, err.__traceback__):
            raise
    else:
        await connection.__aexit__(None, None, None)


@contextlib.contextmanager
def _errors() -> Iterator[None]:
    """Each fault of the machine as a ``BrowseError`` with a fixed text: the
    text of the server can hold a file name."""
    try:
        yield
    except TimeoutError as err:
        raise BrowseError("timeout", "the machine did not answer in time") from err
    except SftpError as err:
        if err.not_found:
            raise BrowseError("not_found", "no file at this path") from err
        if err.denied:
            raise BrowseError("no_access", "the machine refused the read") from err
        raise BrowseError("read_failed", "the machine could not read it") from err
    except (SftpProtocolError, EOFError, OSError, ClientError) as err:
        raise BrowseError(
            "read_failed", "the app has no connection to the machine"
        ) from err
