"""TASK-210.14: the operator reads the files of a running machine.

A fake SFTP server on the socket of the fake Incus stands for the machine.
Its files are data of the test: no test reads a real path. The server does
what the SFTP server of Incus 6.0 does with a hostile file: it follows a link
on an open, and the open of a FIFO never ends. It records each call.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
import struct
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from aiohttp import (
    ClientError,
    ClientSession,
    ClientTimeout,
)
from hagent_app.http.server import HttpServer
from hagent_app.machine import browse
from hagent_app.machine.browse import (
    BrowseError,
    Limits,
    MachineFiles,
    path_token,
)
from hagent_app.machine.browse_api import BrowseApi
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import Machines, machine_name
from hagent_app.machine.sftp import SftpClient
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.wait import wait_until

if TYPE_CHECKING:
    from hagent_app.app import AppContext

AGENT = "a1"
MTIME = 1_765_000_000


@dataclass
class Node:
    """A file of the fake machine. ``read`` gives bytes from an offset."""

    mode: int
    size: int = 0
    read: Callable[[int, int], bytes] = lambda _at, _n: b""
    target: bytes = b""
    names: Callable[[], Iterable[tuple[bytes, Node]]] = lambda: ()


def text(data: bytes | str) -> Node:
    raw = data.encode() if isinstance(data, str) else data
    return Node(stat.S_IFREG | 0o600, len(raw), lambda at, n: raw[at : at + n])


def sparse(size: int) -> Node:
    return Node(
        stat.S_IFREG | 0o644, size, lambda at, n: bytes(max(0, min(n, size - at)))
    )


def link(target: bytes) -> Node:
    return Node(stat.S_IFLNK | 0o777, len(target), target=target)


def folder() -> Node:
    return Node(stat.S_IFDIR | 0o755)


FIFO = Node(stat.S_IFIFO | 0o644)
ZERO = Node(stat.S_IFCHR | 0o666, 0, lambda _at, n: bytes(n))
SOCKET = Node(stat.S_IFSOCK | 0o755)


class RefusedError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _s(value: bytes) -> bytes:
    return struct.pack(">I", len(value)) + value


def _attrs(node: Node) -> bytes:
    return struct.pack(">IQIIIII", 0xF, node.size, 0, 0, node.mode, MTIME, MTIME)


@dataclass
class Disk:
    """The files of the fake machine by path, and the SFTP server."""

    nodes: dict[bytes, Node] = field(default_factory=lambda: {b"/": folder()})
    calls: list[tuple[int, bytes]] = field(default_factory=list)
    heads: list[bytes] = field(default_factory=list)
    # Runs before each call: a test changes the disk between two calls.
    before: Callable[[int, bytes], None] = lambda _kind, _path: None
    # Runs before sending an answer: a test holds a real in-flight request.
    hold: Callable[[int, bytes], Awaitable[None]] | None = None
    # The server sends this in place of the answer with this number.
    garbage: tuple[int, Callable[[bytes], bytes]] | None = None
    connections: int = 0
    # The connections that are open now.
    live: int = 0
    # The directory handles that are open now (an OPENDIR without a CLOSE).
    open_dirs: int = 0
    handle_count: int = 0

    def add(self, path: bytes, node: Node) -> None:
        parts = path.split(b"/")[1:]
        for n in range(1, len(parts)):
            self.nodes.setdefault(b"/" + b"/".join(parts[:n]), folder())
        self.nodes[path] = node

    def opened(self) -> list[bytes]:
        return [path for kind, path in self.calls if kind == 3]

    def get(self, path: bytes, *, follow: bool) -> Node:
        """The node of a path. It follows links as the kernel does."""
        for _ in range(50):
            found = self.nodes.get(path)
            if found is None:
                raise RefusedError(2)
            if not found.target or not follow:
                return found
            path = found.target
        raise RefusedError(4)

    def _children(self, path: bytes) -> Iterable[tuple[bytes, Node]]:
        base = path.rstrip(b"/") + b"/"
        for name, node in self.nodes.items():
            rest = name[len(base) :]
            if name.startswith(base) and rest and b"/" not in rest:
                yield rest, node
        yield from self.nodes[path].names()

    async def serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        handles: dict[bytes, Any] = {}

        async def send(kind: int, body: bytes) -> None:
            writer.write(struct.pack(">IB", len(body) + 1, kind) + body)
            await writer.drain()

        answers = 0
        while True:
            size = int.from_bytes(await reader.readexactly(4))
            data = await reader.readexactly(size)
            kind, body = data[0], data[5:]
            answers += 1
            if self.garbage is not None and self.garbage[0] == answers:
                writer.write(self.garbage[1](data[1:5]))
                continue
            if kind == 1:
                await send(2, struct.pack(">I", 3))
                continue
            number = data[1:5]
            length = int.from_bytes(body[:4])
            path, rest = body[4 : 4 + length], body[4 + length :]
            if kind not in {4, 5, 8, 12}:
                self.calls.append((kind, path))
                self.before(kind, path)
            try:
                answer = await self._answer(kind, path, rest, handles)
            except RefusedError as err:
                answer = (
                    101,
                    struct.pack(">I", err.code) + _s(b"open SECRET") + _s(b""),
                )
            if self.hold is not None:
                await self.hold(kind, path)
            await send(answer[0], number + answer[1])

    async def _answer(  # noqa: PLR0911, PLR0912 - one return for each call
        self, kind: int, path: bytes, rest: bytes, handles: dict[bytes, Any]
    ) -> tuple[int, bytes]:
        self.handle_count += 1
        handle = str(self.handle_count).encode()
        match kind:
            case 4:
                closed = handles.pop(path, None)
                if closed is None:
                    raise RefusedError(4)
                if not isinstance(closed, Node):
                    self.open_dirs -= 1
                return 101, struct.pack(">I", 0) + _s(b"") + _s(b"")
            case 7:
                return 105, _attrs(self.get(path, follow=False))
            case 19:
                target = self.get(path, follow=False).target
                return 104, struct.pack(">I", 1) + _s(target) * 2 + struct.pack(">I", 0)
            case 11:
                self.get(path, follow=True)  # OPENDIR fails for a missing directory.
                self.open_dirs += 1
                handles[handle] = iter(self._children(path))
                return 102, _s(handle)
            case 12:
                batch = [e for _, e in zip(range(128), handles[path], strict=False)]
                if not batch:
                    raise RefusedError(1)
                return 104, struct.pack(">I", len(batch)) + b"".join(
                    _s(name) + _s(b"-rw-r--r-- " + name) + _attrs(node)
                    for name, node in batch
                )
            case 3:
                node = self.get(path, follow=True)
                if stat.S_ISFIFO(node.mode):
                    await asyncio.Event().wait()
                handles[handle] = node
                return 102, _s(handle)
            case 8:
                return 105, _attrs(handles[path])
            case 5:
                offset, count = struct.unpack(">QI", rest)
                data = handles[path].read(offset, count)
                if not data:
                    raise RefusedError(1)
                return 103, _s(data)
        raise RefusedError(8)


async def _serve_until_closed(
    disk: Disk, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """The SFTP server of one connection. A closed connection ends it, also
    while a call hangs."""

    # A stream has no event for its end. A poll would hold the jump clock.
    closed = asyncio.Event()

    def watch(name: str) -> None:
        real = getattr(reader, name)

        def call(*args: Any) -> None:
            real(*args)
            closed.set()

        setattr(reader, name, call)

    watch("feed_eof")
    watch("set_exception")
    if reader.at_eof():
        closed.set()
    work = asyncio.ensure_future(disk.serve(reader, writer))
    gone = asyncio.ensure_future(closed.wait())
    try:
        await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (work, gone):
            task.cancel()
        await asyncio.gather(work, gone, return_exceptions=True)


@asynccontextmanager
async def _front(socket: str, behind: str, disk: Disk) -> AsyncIterator[None]:
    """The Incus socket: the SFTP upgrade goes to ``disk``, each other
    request to the fake Incus."""
    tasks: set[asyncio.Task[Any]] = set()

    async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()

    async def one(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        tasks.add(task)
        other: asyncio.StreamWriter | None = None
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            if b"/sftp?" in head.split(b"\r\n", 1)[0]:
                disk.heads.append(head)
                disk.connections += 1
                writer.write(
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: sftp\r\nConnection: Upgrade\r\n\r\n"
                )
                disk.live += 1
                try:
                    await _serve_until_closed(disk, reader, writer)
                finally:
                    disk.live -= 1
                return
            back, other = await asyncio.open_unix_connection(behind)
            other.write(head)
            await asyncio.gather(pipe(reader, other), pipe(back, writer))
        except EOFError, ConnectionError, asyncio.CancelledError:
            pass
        finally:
            if other is not None:
                other.close()
            writer.close()
            tasks.discard(task)

    server = await asyncio.start_unix_server(one, socket)
    try:
        yield
    finally:
        server.close()
        for task in list(tasks):
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class _Reader:
    """The agent reader of the routes."""

    def __init__(self) -> None:
        self.kind = "machine"

    async def get(self, agent_id: str) -> Any:
        if agent_id != AGENT:
            return None
        return SimpleNamespace(id=agent_id, definition=SimpleNamespace(kind=self.kind))


@dataclass
class Env:
    disk: Disk
    fake: FakeIncus
    files: MachineFiles
    api: ClientSession
    machines: Machines
    starting: list[bool]
    reader: _Reader

    async def view(self, path: bytes | None = None) -> tuple[int, Any]:
        params = {} if path is None else {"path": path_token(path)}
        async with self.api.get(
            f"/api/agents/{AGENT}/machine/fs", params=params
        ) as got:
            return got.status, await got.json()

    async def download(self, path: bytes) -> tuple[int, bytes, Any]:
        async with self.api.get(
            f"/api/agents/{AGENT}/machine/fs/download",
            params={"path": path_token(path)},
        ) as got:
            return got.status, await got.read(), got.headers


# No request of a slow host reaches these limits. A test of a limit uses the
# jump clock or ``SHORT``.
LIMITS = Limits(seconds=600, download_seconds=36_000, stall_seconds=600)
# For a request that can only end at the limit.
SHORT = replace(LIMITS, seconds=0.3)


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    disk = Disk()
    disk.add(b"/srv/agent/main.py", text("print('hello')\n"))
    async with short_dir() as base, fake_incus(base) as fake:
        socket = str(base / "front.sock")
        config = MachineConfig(incus_socket=socket, root_dir=str(base / "m"))
        incus = IncusClient(config)
        machines = Machines(config, incus)
        starting = [False]

        async def is_starting(_agent_id: str) -> bool:
            return starting[0]

        async with _front(socket, fake.socket, disk):
            await machines.provision(AGENT)
            await machines.start(AGENT)
            files = MachineFiles(incus, machines, is_starting, LIMITS)
            reader = _Reader()
            http = HttpServer(host="127.0.0.1", port=0)
            http.add_routes(BrowseApi(lambda: (reader, files)).routes())  # type: ignore[arg-type,return-value]
            # The real server of the app: unlike the test server of aiohttp, it
            # does not cancel a request when the browser goes away.
            await http.start(cast("AppContext", None))
            try:
                async with ClientSession(
                    f"http://127.0.0.1:{http.port}", timeout=ClientTimeout(total=None)
                ) as api:
                    fake.requests.clear()
                    yield Env(disk, fake, files, api, machines, starting, reader)
            finally:
                await http.stop()
                await incus.close()


# ------------------------------------------------------------- the normal case


async def test_the_operator_lists_a_directory_and_reads_a_file(env: Env) -> None:
    env.disk.add(b"/srv/agent/skills/notes/SKILL.md", text("x"))
    status, body = await env.view()
    assert status == 200
    assert (body["type"], body["path"], body["more"]) == (
        "directory",
        "/srv/agent",
        False,
    )
    assert [p["path"] for p in body["parents"]] == ["/", "/srv"]
    # The directories come first.
    assert [(e["name"], e["type"], e["size"]) for e in body["entries"]] == [
        ("skills", "directory", None),
        ("main.py", "file", 15),
    ]
    status, body = await env.view(b"/srv/agent/main.py")
    assert status == 200
    assert (body["kind"], body["text"], body["lines"]) == (
        "text",
        "print('hello')",
        1,
    )
    # The request goes to the machine of the agent in the Incus project.
    name = machine_name(env.machines.config, AGENT).encode()
    assert env.disk.heads[0].startswith(
        b"GET /1.0/instances/" + name + b"/sftp?project=default HTTP/1.1\r\n"
    )
    # The app only reads: no write call of SFTP and no change in Incus.
    assert {kind for kind, _ in env.disk.calls} <= {3, 7, 11, 19}
    # Each directory handle is closed (TASK-241.7, M2).
    assert env.disk.open_dirs == 0
    assert {method for method, _, _ in env.fake.requests} == {"GET"}


async def test_a_download_gives_the_bytes_with_safe_headers(env: Env) -> None:
    data = b"<script>alert(1)</script>" * 4000
    env.disk.add('/srv/a "b"\r\n\u202elmth.html'.encode(), text(data))
    status, body, headers = await env.download('/srv/a "b"\r\n\u202elmth.html'.encode())
    assert (status, body) == (200, data)
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Security-Policy"] == "sandbox; frame-ancestors 'self'"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert headers["Content-Disposition"] == (
        'attachment; filename="a__b____lmth.html"; '
        "filename*=UTF-8''a%20_b____lmth.html"
    )


# ------------------------------------------------------------------- the path


@pytest.mark.parametrize(
    "token",
    ["", "etc", "../etc", "/srv/../../etc", "/srv/%2e%2e", "/a%00b", "/" * 5000],
)
async def test_a_bad_path_never_reaches_the_machine(env: Env, token: str) -> None:
    for route in ("fs", "fs/download"):
        async with env.api.get(
            f"/api/agents/{AGENT}/machine/{route}", params={"path": token}
        ) as got:
            assert got.status == 400
    assert env.disk.connections == 0
    assert env.fake.requests == []


# ------------------------------------------------------------------ the links


async def test_a_link_resolves_inside_the_machine(env: Env) -> None:
    env.disk.add(b"/etc/hostname", text("machine\n"))
    env.disk.add(b"/srv/root", link(b"/"))
    env.disk.add(b"/srv/up", link(b"../../../../etc/hostname"))
    _, body = await env.view(b"/srv/root")
    # The place is the real one, so the path on the screen is true.
    assert (body["path"], body["type"]) == ("/", "directory")
    _, body = await env.view(b"/srv/up")
    assert (body["path"], body["text"]) == ("/etc/hostname", "machine")
    _, body = await env.view(b"/srv/root/srv/root/etc")
    assert body["path"] == "/etc"
    # The app gives the server no path with a link in it.
    assert env.disk.opened() == [b"/etc/hostname"]


async def test_link_target_never_resolves_on_the_host(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_file = tmp_path / "host-only-file"
    host_file.write_text("host")
    host_dir = tmp_path / "host-only-dir"
    host_dir.mkdir()
    host_prefix = str(tmp_path)

    for fn_name in ("stat", "lstat", "readlink"):
        real = getattr(os, fn_name)

        def guard(
            path: Any, *args: Any, _real: Any = real, _fn: str = fn_name, **kwargs: Any
        ) -> Any:
            if host_prefix in os.fsdecode(path):
                msg = f"host os.{_fn} called on {path!r}"
                raise AssertionError(msg)
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, fn_name, guard)

    # Exists only on host: must stay unresolved.
    env.disk.add(b"/srv/agent/to-host-file", link(os.fsencode(host_file)))
    env.disk.add(b"/srv/agent/to-host-dir", link(os.fsencode(host_dir)))
    # File on host, directory inside the machine: must report the machine type.
    env.disk.add(os.fsencode(host_file), folder())
    env.disk.add(b"/srv/agent/shadowed", link(os.fsencode(host_file)))

    status, body = await env.view(b"/srv/agent")
    assert status == 200
    by_name = {e["name"]: e for e in body["entries"]}
    assert "target_type" not in by_name["to-host-dir"]
    assert by_name["shadowed"]["target_type"] == "directory"
    assert by_name["to-host-file"]["target_type"] == "directory"

    # Remove the path from the machine; the host file still exists, so unresolved.
    del env.disk.nodes[os.fsencode(host_file)]
    status, body = await env.view(b"/srv/agent")
    assert status == 200
    by_name = {e["name"]: e for e in body["entries"]}
    assert "target_type" not in by_name["to-host-file"]
    assert "target_type" not in by_name["to-host-dir"]


# ------------------------------------------------------- files that are no file


@pytest.mark.parametrize(
    ("node", "label"),
    [(FIFO, "Named pipe"), (ZERO, "Device"), (SOCKET, "Socket")],
)
async def test_a_special_file_shows_its_type_and_is_never_opened(
    env: Env, node: Node, label: str
) -> None:
    env.disk.add(b"/srv/x", node)
    env.disk.add(b"/srv/to-x", link(b"x"))
    _, listing = await env.view(b"/srv")
    assert {e["name"]: e["type"] for e in listing["entries"]}["x"] == "special"
    for path in (b"/srv/x", b"/srv/to-x"):
        status, body = await env.view(path)
        assert status == 200
        assert (body["kind"], body["label"], body["download"]) == (
            "special",
            label,
            False,
        )
        assert "text" not in body
        assert (await env.download(path))[0] == 409
    assert env.disk.opened() == []


async def test_a_file_that_becomes_a_device_before_the_open_is_not_read(
    env: Env,
) -> None:
    reads: list[int] = []

    def read(at: int, count: int) -> bytes:
        reads.append(at)
        return bytes(count)

    def swap(kind: int, path: bytes) -> None:
        if kind == 3 and path == b"/srv/agent/main.py":
            env.disk.nodes[path] = Node(stat.S_IFCHR | 0o666, 0, read)

    env.disk.before = swap
    status, body = await env.view(b"/srv/agent/main.py")
    assert (status, body["kind"]) == (200, "special")
    env.disk.add(b"/srv/agent/main.py", text("x"))
    assert (await env.download(b"/srv/agent/main.py"))[0] == 409
    assert reads == []


async def test_a_link_that_changes_after_the_list_gives_the_new_place(
    env: Env,
) -> None:
    """The list shows a link to a file. Before the read it leads to a device,
    and then to a directory above."""
    env.disk.add(b"/srv/l", link(b"agent/main.py"))
    _, listing = await env.view(b"/srv")
    assert {e["name"]: e["type"] for e in listing["entries"]}["l"] == "link"
    env.disk.add(b"/dev/zero", ZERO)
    env.disk.add(b"/srv/l", link(b"/dev/zero"))
    assert (await env.view(b"/srv/l"))[1]["kind"] == "special"
    env.disk.add(b"/srv/l", link(b"/"))
    assert (await env.view(b"/srv/l"))[1]["path"] == "/"


# ----------------------------------------------------------------- the limits


async def test_a_file_that_lies_about_its_size_stops_at_the_limit(env: Env) -> None:
    read = [0]

    def endless(_at: int, count: int) -> bytes:
        read[0] += count
        return b"a" * count

    env.disk.add(b"/srv/endless", Node(stat.S_IFREG, 0, endless))
    _, body = await env.view(b"/srv/endless")
    assert body["kind"] == "large"
    assert read[0] <= LIMITS.view_bytes + 1


@asynccontextmanager
async def _paused(env: Env, path: bytes) -> AsyncIterator[asyncio.StreamReader]:
    """A browser that asks for a download and does not read it."""
    port = env.api._base_url.port  # type: ignore[union-attr]
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=1024)
    route = f"/api/agents/{AGENT}/machine/fs/download?path={path.decode()}"
    writer.write(f"GET {route} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    try:
        yield reader
    finally:
        writer.transport.abort()


@pytest.mark.parametrize("route", ["fs", "fs/download"])
async def test_a_browser_that_goes_away_gives_its_place_back(
    env: Env, route: str
) -> None:
    env.disk.add(b"/srv/x", text("x"))

    def hang(kind: int, path: bytes) -> None:
        if kind == 3:
            env.disk.nodes[path] = FIFO

    env.disk.before = hang
    asked = asyncio.create_task(
        env.api.get(f"/api/agents/{AGENT}/machine/{route}", params={"path": "/srv/x"})
    )
    await wait_until(lambda: env.disk.opened() == [b"/srv/x"])
    asked.cancel()
    await wait_until(lambda: env.files.places() == 0 and env.disk.live == 0)


# ---------------------------------------------------------------- the machine


async def test_an_instance_of_another_owner_is_never_read(env: Env) -> None:
    name = machine_name(env.machines.config, AGENT)
    env.fake.instances[name]["config"]["user.hagent.agent_id"] = "a2"
    status, body = await env.view(b"/srv")
    assert (status, body["error"]["code"]) == (502, "incus_error")
    assert env.disk.connections == 0


async def test_no_log_and_no_error_holds_a_name_or_a_content(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(0)
    env.disk.add(b"/srv/SECRETNAME", text("SECRETTEXT"))
    assert (await env.view(b"/srv/SECRETNAME"))[0] == 200
    assert (await env.download(b"/srv/SECRETNAME"))[0] == 200
    _, body = await env.view(b"/srv/SECRETNAME/x")
    assert "SECRET" not in str(body)
    _, body = await env.view(b"/srv/none")
    assert "SECRET" not in str(body)
    # A download that fails before and after its head.
    assert b"SECRET" not in (await env.download(b"/srv/SECRETNAME/x"))[1]
    env.disk.add(b"/srv/SECRETSHORT", Node(stat.S_IFREG, 9, lambda _a, _n: b""))
    with pytest.raises(ClientError):
        await env.download(b"/srv/SECRETSHORT")
    # The client of the test logs nothing, so each record is of the app, of its
    # server or of a library that it uses.
    assert len(env.disk.opened()) == 3
    assert "SECRET" not in caplog.text


async def test_the_places_are_free_after_each_fault(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.disk.add(b"/srv/short", Node(stat.S_IFREG, 9, lambda _a, _n: b""))
    env.disk.add(b"/srv/fifo", text("x"))
    env.disk.add(b"/proc", folder())

    def hang(kind: int, path: bytes) -> None:
        if (kind, path) == (3, b"/srv/fifo"):
            env.disk.nodes[path] = FIFO

    env.disk.before = hang

    async def download(token: str) -> None:
        async with env.files.download(AGENT, token) as found:
            async for _ in found.chunks:
                pass

    codes = []
    for token in ("/none", "/proc", "/srv/short", "/srv/fifo"):
        if token == "/srv/fifo":
            monkeypatch.setattr(env.files, "_limits", SHORT)
        for read in (download(token), env.files.view(AGENT, token)):
            env.disk.add(b"/srv/fifo", text("x"))
            try:
                await read
            except BrowseError as err:
                codes.append(err.code)
            assert env.files.places() == 0
    assert codes == [
        *["not_found"] * 2,
        *["kernel_files"] * 2,
        "changed",
        *["timeout"] * 2,
    ]
    monkeypatch.setattr(env.files, "_limits", LIMITS)
    for read in (download("/srv/fifo"), env.files.view(AGENT, "/srv/fifo")):
        env.disk.add(b"/srv/fifo", text("x"))
        task = asyncio.ensure_future(read)
        await wait_until(lambda: env.files.places() == 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert env.files.places() == 0
    await wait_until(lambda: env.disk.live == 0)


def test_the_channel_of_the_agent_has_no_file_route() -> None:
    """Only the management API reads the disk: no module of the channel names
    the browser or its SFTP client."""
    root = Path(browse.__file__).parent
    users = {
        p.name
        for p in root.glob("*.py")
        if "machine.browse" in p.read_text() or "machine.sftp" in p.read_text()
    }
    assert users == {
        "browse.py",
        "browse_api.py",
        "component.py",
        "incus.py",
        "journal.py",
        "monitor.py",
        "status_api.py",
        # The terminal of the operator (TASK-258): it takes only BrowseError,
        # the error of a machine that does not run.
        "terminal_api.py",
        # The management route of the subscriptions (TASK-210.28): it takes
        # only the HEADERS of browse_api, and the channel does not serve it.
        "subscriptions_api.py",
        # The management routes of the messages between agents (TASK-268.1): the
        # same, only the HEADERS, and the channel does not serve them.
        "traffic_api.py",
        # The management routes of the versions (TASK-292.28): only ``watched``,
        # the end of a download when the browser goes away. The channel routes
        # of the versions are in ``version_routes.py``.
        "version_api.py",
        # The mirror of a registered git repository (TASK-241.7). It reads
        # only the git files of the folder that the machine registered and
        # gives the machine back only commit IDs and error codes: no content
        # and no file name.
        "mirror.py",
        "repos.py",
        # The reader of a version (TASK-293.18). Only browse.py uses it.
        "snapshot_files.py",
    }


# ------------------------------------------------------------ stop and restart


@pytest.mark.parametrize("how", ["stop", "filter restart"])
async def test_a_stop_ends_the_reads_of_the_machine_first(
    env: Env, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """TASK-239: an open SFTP session keeps the machine busy, and Incus kills
    it only after 30 s. So each stop ends the reads first, and a read in the
    stop gets the state ``stopping``. The restart of a start that loads the
    seccomp filter does the same."""
    env.machines.stopping = env.files.stopping

    env.disk.add(b"/srv/big", sparse(64 * 1024**2))
    env.disk.add(b"/srv/x", text("x"))

    def hang(kind: int, path: bytes) -> None:
        if kind == 3 and path == b"/srv/x":
            env.disk.nodes[path] = FIFO

    env.disk.before = hang
    events: list[str] = []
    abort = SftpClient.abort

    def aborted(client: SftpClient) -> None:
        events.append("abort")
        abort(client)

    monkeypatch.setattr(SftpClient, "abort", aborted)
    refused: list[BrowseError] = []
    stop = env.machines._stop_locked

    async def stopped(paths: Any, *, force: bool) -> None:
        events.append("stop")
        with pytest.raises(BrowseError) as caught:
            await env.files.view(AGENT, "/srv")
        refused.append(caught.value)
        await stop(paths, force=force)

    monkeypatch.setattr(env.machines, "_stop_locked", stopped)
    view = asyncio.create_task(env.view(b"/srv/x"))
    async with _paused(env, b"/srv/big") as reader:
        # The view waits at its open, and the head of the download is out.
        await wait_until(lambda: sorted(env.disk.opened()) == [b"/srv/big", b"/srv/x"])
        assert b" 200 " in await reader.readuntil(b"\r\n\r\n")
        if how == "stop":
            await env.machines.stop(AGENT)
        else:
            name = machine_name(env.machines.config, AGENT)
            env.fake.instances[name]["config"].pop("raw.seccomp")
            assert (await env.machines.start(AGENT)).started
        assert events == ["abort", "abort", "stop"]
        status, body = await view
        assert (status, body["error"]["details"]) == (409, {"state": "stopping"})
        # The browser sees a failed download, not a short file.
        got = 0
        with contextlib.suppress(ConnectionError):
            while data := await reader.read(1 << 20):
                got += len(data)
        assert got < 64 * 1024**2
    assert [(e.code, e.details) for e in refused] == [
        ("machine_not_running", {"state": "stopping"})
    ]
    await wait_until(lambda: env.files.places() == 0 and env.disk.live == 0)
    assert not env.files._open
    assert not env.files._stopping
    if how == "filter restart":
        # After the restart, the browser reads again.
        env.disk.before = lambda _k, _p: None
        assert (await env.view(b"/srv"))[0] == 200
