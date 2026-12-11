"""TASK-210.14: the operator reads the files of a running machine.

A fake SFTP server on the socket of the fake Incus stands for the machine.
Its files are data of the test: no test reads a real path. The server does
what the SFTP server of Incus 6.0 does with a hostile file: it follows a link
on an open, and the open of a FIFO never ends. It records each call.
"""

from __future__ import annotations

import asyncio
import contextlib
import stat
import struct
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.http.server import HttpServer
from hagent_app.machine import browse
from hagent_app.machine.browse import (
    BrowseError,
    Limits,
    MachineFiles,
    content_disposition,
    parse_path,
    path_token,
)
from hagent_app.machine.browse_api import BrowseApi
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import Machines, machine_name
from helpers.fake_incus import FakeIncus, fake_incus, short_dir

AGENT = "a1"
TIB = 1024**4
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
    # The server sends this in place of each answer.
    garbage: bytes | None = None
    connections: int = 0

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

        while True:
            size = int.from_bytes(await reader.readexactly(4))
            data = await reader.readexactly(size)
            kind, body = data[0], data[5:]
            if self.garbage is not None:
                writer.write(self.garbage)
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
            await send(answer[0], number + answer[1])

    async def _answer(  # noqa: PLR0911 - one return for each call
        self, kind: int, path: bytes, rest: bytes, handles: dict[bytes, Any]
    ) -> tuple[int, bytes]:
        handle = str(len(handles)).encode()
        match kind:
            case 7:
                return 105, _attrs(self.get(path, follow=False))
            case 19:
                target = self.get(path, follow=False).target
                return 104, struct.pack(">I", 1) + _s(target) * 2 + struct.pack(">I", 0)
            case 11:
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
                await disk.serve(reader, writer)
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
    api: TestClient[web.Request, web.Application]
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

    def set_status(self, status: str) -> None:
        self.fake.instances[machine_name(self.machines.config, AGENT)]["status"] = (
            status
        )


LIMITS = Limits(seconds=0.3, download_seconds=2)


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
            async with TestClient(TestServer(http.make_app())) as api:
                fake.requests.clear()
                yield Env(disk, fake, files, api, machines, starting, reader)
            await incus.close()


def _names(body: Any) -> list[str]:
    return [e["name"] for e in body["entries"]]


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
    assert {method for method, _, _ in env.fake.requests} == {"GET"}


async def test_the_first_directory_is_the_root_without_a_home(env: Env) -> None:
    env.disk.nodes = {b"/": folder(), b"/etc": folder()}
    _, body = await env.view()
    assert (body["path"], body["name"], body["parents"]) == ("/", "/", [])
    assert _names(body) == ["etc"]


async def test_a_download_gives_the_bytes_with_safe_headers(env: Env) -> None:
    data = b"<script>alert(1)</script>" * 4000
    env.disk.add('/srv/a "b"\r\n\u202elmth.html'.encode(), text(data))
    status, body, headers = await env.download('/srv/a "b"\r\n\u202elmth.html'.encode())
    assert (status, body) == (200, data)
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Security-Policy"] == "sandbox"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert headers["Content-Disposition"] == (
        'attachment; filename="a__b____lmth.html"; '
        "filename*=UTF-8''a%20_b____lmth.html"
    )


def test_a_download_name_is_never_empty_or_hidden() -> None:
    assert 'filename="file"' in content_disposition(b"/...")
    assert content_disposition(b"/" + b"x" * 4000).count("x") == 400
    assert "filename*=UTF-8''%EF%BF%BD" in content_disposition(b"/\xff")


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


def test_a_path_token_keeps_each_byte() -> None:
    path = b"/" + bytes(b for b in range(1, 256) if b != 0x2F) + b"/%2F"
    assert parse_path(path_token(path)) == path
    assert parse_path("//srv/./agent/") == b"/srv/agent"


async def test_names_with_control_characters_and_wrong_bytes_open(env: Env) -> None:
    names = [b"a\nb", b"\x1b[31mred", b"\xff\xfe", "\u202etxt.exe".encode()]
    for name in names:
        env.disk.add(b"/odd/" + name, text(name.hex()))
    _, body = await env.view(b"/odd")
    assert sorted(_names(body)) == sorted(n.decode("utf-8", "replace") for n in names)
    for entry in body["entries"]:
        async with env.api.get(
            f"/api/agents/{AGENT}/machine/fs", params={"path": entry["path"]}
        ) as got:
            found = await got.json()
        assert bytes.fromhex(found["text"]) in names
        assert found["path"] == entry["path"]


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


async def test_links_without_an_end_stop(env: Env) -> None:
    env.disk.add(b"/l/a", link(b"b"))
    env.disk.add(b"/l/b", link(b"a"))
    env.disk.add(b"/l/self", link(b"self/" * 300))
    for name in (b"a", b"self"):
        status, body = await env.view(b"/l/" + name)
        assert (status, body["error"]["code"]) == (404, "not_found")
    assert len(env.disk.calls) < 1000


@pytest.mark.parametrize("target", [b"/proc", b"/proc/self/root/etc/shadow", b"/sys/x"])
async def test_a_link_to_the_kernel_files_is_refused(env: Env, target: bytes) -> None:
    env.disk.add(b"/proc/self/root/etc/shadow", text("SECRET"))
    env.disk.add(b"/sys/x", text("SECRET"))
    env.disk.add(b"/srv/k", link(target))
    for path in (b"/srv/k", target):
        status, body = await env.view(path)
        assert (status, body["error"]["code"]) == (403, "kernel_files")
        assert (await env.download(path))[0] == 403
    assert env.disk.opened() == []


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


async def test_a_file_that_becomes_a_fifo_before_the_open_ends_in_time(
    env: Env,
) -> None:
    def swap(kind: int, path: bytes) -> None:
        if kind == 3:
            env.disk.nodes[path] = FIFO

    env.disk.before = swap
    loop = asyncio.get_running_loop()
    start = loop.time()
    blocked = asyncio.create_task(env.view(b"/srv/agent/main.py"))
    await asyncio.sleep(0.05)
    # The blocked read holds no lock: a step of the machine goes on.
    assert not env.machines._lock(machine_name(env.machines.config, AGENT)).locked()
    async with asyncio.timeout(0.2):
        status, _ = await env.view(b"/srv")
    assert status == 200
    status, body = await blocked
    assert (status, body["error"]["code"]) == (504, "timeout")
    assert loop.time() - start < 2
    env.disk.add(b"/srv/agent/main.py", text("x"))
    assert (await env.download(b"/srv/agent/main.py"))[0] == 504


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


async def test_a_sparse_file_of_1_tb_is_not_read(env: Env) -> None:
    env.disk.add(b"/srv/big", sparse(TIB))
    status, body = await env.view(b"/srv/big")
    assert status == 200
    assert (body["kind"], body["size"], body["download"]) == ("binary", TIB, False)
    status, raw, _ = await env.download(b"/srv/big")
    assert status == 413
    assert b"too_large" in raw


async def test_a_large_text_shows_its_size_and_no_content(env: Env) -> None:
    data = b"SECRET line\n" * 100_000
    env.disk.add(b"/srv/log", text(data))
    _, body = await env.view(b"/srv/log")
    assert (body["kind"], body["size"], body["label"]) == (
        "large",
        len(data),
        "Text file",
    )
    assert "text" not in body
    assert (await env.download(b"/srv/log"))[1] == data


async def test_a_file_that_lies_about_its_size_stops_at_the_limit(env: Env) -> None:
    read = [0]

    def endless(_at: int, count: int) -> bytes:
        read[0] += count
        return b"a" * count

    env.disk.add(b"/srv/endless", Node(stat.S_IFREG, 0, endless))
    _, body = await env.view(b"/srv/endless")
    assert body["kind"] == "large"
    assert read[0] <= LIMITS.view_bytes + 1


async def test_a_directory_with_100000_entries_stops_at_the_limit(env: Env) -> None:
    made = [0]

    def names() -> Iterable[tuple[bytes, Node]]:
        node = text("")
        for n in range(100_000):
            made[0] += 1
            yield f"f{n}".encode(), node

    env.disk.add(b"/many", Node(stat.S_IFDIR, names=names))
    status, body = await env.view(b"/many")
    assert (status, len(body["entries"]), body["more"]) == (200, 2000, True)
    # The app did not ask for the rest.
    assert made[0] < 2500


async def test_a_text_with_many_or_long_lines_is_cut(env: Env) -> None:
    env.disk.add(b"/srv/lines", text("\n" * 50_000))
    _, body = await env.view(b"/srv/lines")
    assert (body["lines"], body["shown_lines"]) == (50_000, 5000)
    env.disk.add(b"/srv/long", text("é" * 10_000 + "\r\nend\r\n"))
    _, body = await env.view(b"/srv/long")
    assert body["text"].split("\n") == ["é" * 2000 + "…", "end"]


@pytest.mark.parametrize(
    ("data", "kind", "label"),
    [
        (b"", "text", "Text file"),
        (b"SQLite format 3\0" + bytes(90), "binary", "SQLite database"),
        (b"\x89PNG\r\n\x1a\n", "binary", "PNG image"),
        (b"caf\xe9", "binary", "Binary file"),
        ("é" * 300_000, "large", "Text file"),
        # The end of the first read cuts a character of 3 bytes.
        ("x" + "€" * 200_000, "large", "Text file"),
    ],
)
async def test_the_kind_of_a_file(
    env: Env, data: bytes | str, kind: str, label: str
) -> None:
    env.disk.add(b"/srv/x", text(data))
    _, body = await env.view(b"/srv/x")
    assert (body["kind"], body["label"]) == (kind, label)


async def test_a_file_that_becomes_shorter_breaks_the_download(env: Env) -> None:
    data = b"z" * 100_000
    env.disk.add(b"/srv/x", Node(stat.S_IFREG, 200_000, lambda a, n: data[a : a + n]))
    with pytest.raises(Exception, match=r"(?i)payload|closed|disconnect|reset"):
        await env.download(b"/srv/x")


async def test_hanging_requests_do_not_pile_up(env: Env) -> None:
    def hang(kind: int, path: bytes) -> None:
        if kind == 3:
            env.disk.nodes[path] = FIFO

    env.disk.before = hang
    tasks = [asyncio.create_task(env.view(b"/srv/agent/main.py")) for _ in range(6)]
    codes = sorted([(await t)[0] for t in tasks])
    assert codes.count(429) >= 3
    assert env.files._open.total() == 0
    env.disk.before = lambda _k, _p: None
    assert (await env.view(b"/srv"))[0] == 200


@pytest.mark.parametrize(
    "garbage",
    [b"\xff\xff\xff\xff", b"\0\0\0\0", b"\0\0\0\x02\x68\0", b"HTTP/1.1 500"],
)
async def test_an_answer_that_is_not_sftp_ends_the_request(
    env: Env, garbage: bytes
) -> None:
    env.disk.garbage = garbage
    status, body = await env.view(b"/srv")
    assert status in {502, 504}
    assert body["error"]["code"] in {"read_failed", "timeout"}


async def test_an_incus_that_does_not_answer_is_no_crash(env: Env) -> None:
    await asyncio.to_thread(Path(env.machines.config.incus_socket).unlink)
    status, body = await env.view(b"/srv")
    assert (status, body["error"]["code"]) == (502, "read_failed")
    assert env.machines.config.incus_socket not in str(body)


# ---------------------------------------------------------------- the machine


async def test_a_machine_that_does_not_run_is_not_started(env: Env) -> None:
    env.set_status("Stopped")
    for starting, state in ((False, "stopped"), (True, "starting")):
        env.starting[0] = starting
        status, body = await env.view(b"/srv")
        assert status == 409
        assert body["error"]["code"] == "machine_not_running"
        assert body["error"]["details"] == {"state": state}
        assert (await env.download(b"/srv/agent/main.py"))[0] == 409
    env.fake.instances.clear()
    env.starting[0] = False
    status, body = await env.view(b"/srv")
    assert body["error"]["details"] == {"state": "missing"}
    # No write, and no file call: Incus mounts the disk of a stopped machine.
    assert {method for method, _, _ in env.fake.requests} == {"GET"}
    assert env.disk.connections == 0


async def test_an_instance_of_another_owner_is_never_read(env: Env) -> None:
    name = machine_name(env.machines.config, AGENT)
    env.fake.instances[name]["config"]["user.hagent.agent_id"] = "a2"
    status, body = await env.view(b"/srv")
    assert (status, body["error"]["code"]) == (502, "incus_error")
    assert env.disk.connections == 0


async def test_only_a_machine_agent_has_files(env: Env) -> None:
    async with env.api.get("/api/agents/other/machine/fs") as got:
        assert got.status == 404
    env.reader.kind = "code"
    assert (await env.view(b"/srv"))[0] == 404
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
    assert "SECRETTEXT" not in caplog.text
    own = [r for r in caplog.records if r.name.startswith("hagent_app")]
    assert not [r for r in own if "SECRET" in r.getMessage()]


async def test_the_slots_are_free_after_each_fault(env: Env) -> None:
    for path in (b"/none", b"/proc", b"/srv/agent/main.py"):
        with contextlib.suppress(BrowseError):
            await env.files.view(AGENT, path_token(path))
    assert env.files._open.total() == 0


def test_the_channel_of_the_agent_has_no_file_route() -> None:
    """Only the management API reads the disk: no module of the channel names
    the browser or its SFTP client."""
    root = Path(browse.__file__).parent
    users = {
        p.name
        for p in root.glob("*.py")
        if "machine.browse" in p.read_text() or "machine.sftp" in p.read_text()
    }
    assert users == {"browse.py", "browse_api.py", "component.py", "incus.py"}
