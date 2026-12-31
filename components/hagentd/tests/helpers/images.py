"""Machine images for the tests of TASK-264.2: a small image file, and a file
server that publishes releases as GitHub does. No test needs the network."""

from __future__ import annotations

import asyncio
import hashlib
import io
import lzma
import tarfile
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from aiohttp import web
from hagent_app.skills.fetch import HttpFetcher

# The image that the fake Incus always has. ``conftest.py`` gives it to each
# agent that a test makes with no image record.
TEST_IMAGE = "f" * 64
FILE = "machine.tar.xz"

type Member = tuple[tarfile.TarInfo, bytes]


def member(
    name: str,
    data: bytes = b"",
    *,
    kind: bytes = tarfile.REGTYPE,
    link: str = "",
    mode: int = 0o644,
) -> Member:
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.mode, info.size = kind, link, mode, len(data)
    return info, data


def folder(name: str) -> Member:
    return member(name, kind=tarfile.DIRTYPE, mode=0o755)


def symlink(name: str, target: str) -> Member:
    return member(name, kind=tarfile.SYMTYPE, link=target)


def root_files(version: str = "IMAGE_VERSION=12\n") -> list[Member]:
    """The smallest root file system that hagent takes."""
    return [
        folder("."),
        symlink("./sbin", "usr/sbin"),
        folder("./usr/sbin"),
        symlink("./usr/sbin/init", "../lib/systemd/systemd"),
        folder("./usr/lib/systemd"),
        member("./usr/lib/systemd/systemd", b"\x7fELF" * 2000, mode=0o755),
        folder("./etc"),
        member("./etc/hagent-image", version.encode()),
        symlink("./etc/localtime", "/usr/share/zoneinfo/Etc/UTC"),
        *(folder(f"./hagent{n}") for n in ("", "/ipc", "/bin", "/run")),
    ]


def pack(members: Iterable[Member], fmt: int = tarfile.GNU_FORMAT) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=fmt) as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data))
    return lzma.compress(out.getvalue(), preset=0)


def image_file(note: str = "", manifest: bytes | None = None) -> bytes:
    """A good image. ``note`` makes another file."""
    more = [] if manifest is None else [member("./etc/hagent-manifest.json", manifest)]
    return pack([*root_files(), member("./note", note.encode()), *more])


@dataclass
class Files:
    """The releases of one repository. ``latest`` is the newest one."""

    base: str = ""
    latest: str = "v1.0.0"
    releases: dict[str, bytes] = field(default_factory=dict)
    # The text of the hash file of a release, when it is not the right one.
    hashes: dict[str, str] = field(default_factory=dict)
    # The manifest file of a release. A release with none gives 404.
    manifests: dict[str, bytes] = field(default_factory=dict)
    # The status of the manifest file, when it is not 200 or 404.
    manifest_status: int | None = None
    requests: list[str] = field(default_factory=list)
    # Send only this many bytes, then cut the connection.
    cut_at: int | None = None
    # Send no Content-Length.
    chunked: bool = False
    # The file waits for this event.
    gate: asyncio.Event | None = None
    # The end of each redirect to the asset, when it is not this server.
    asset: Callable[[str], str] | None = None
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def address(self) -> str:
        return f"{self.base}/me/image/releases/latest/download/{FILE}"

    def pinned(self, tag: str) -> str:
        return f"{self.base}/me/image/releases/download/{tag}/{FILE}"

    def sha256(self, tag: str) -> str:
        return hashlib.sha256(self.releases[tag]).hexdigest()

    def publish(self, tag: str, manifest: bytes, note: str = "") -> None:
        """A release with ``manifest`` in the image and next to it."""
        self.releases[tag] = image_file(note, manifest)
        self.manifests[tag] = manifest

    @property
    def downloads(self) -> list[str]:
        """The requests for the content of an image file."""
        return [r for r in self.requests if r.startswith("/asset/") and _is_file(r)]

    def fetcher(self, max_bytes: int = 50_000_000, timeout: float = 30) -> HttpFetcher:
        """A fetcher that can reach this server. No API sets these switches."""
        return HttpFetcher(
            max_bytes=max_bytes,
            timeout=timeout,
            allow_private=True,
            schemes=("http",),
        )


def _is_file(path: str) -> bool:
    return not path.endswith((".sha256", ".manifest.json"))


def _app(files: Files) -> web.Application:
    async def latest(request: web.Request) -> web.StreamResponse:
        files.requests.append(request.path)
        name = request.match_info["name"]
        raise web.HTTPFound(f"/me/image/releases/download/{files.latest}/{name}")

    async def pinned(request: web.Request) -> web.StreamResponse:
        files.requests.append(request.path)
        target = f"/asset/{request.match_info['tag']}/{request.match_info['name']}"
        raise web.HTTPFound(target if files.asset is None else files.asset(target))

    async def asset(request: web.Request) -> web.StreamResponse:
        files.requests.append(request.path)
        tag = request.match_info["tag"]
        data = files.releases.get(tag)
        if data is None:
            raise web.HTTPNotFound
        if request.match_info["name"].endswith(".sha256"):
            text = files.hashes.get(tag, f"{files.sha256(tag)}  {FILE}\n")
            return web.Response(text=text)
        if request.match_info["name"].endswith(".manifest.json"):
            if files.manifest_status is not None:
                return web.Response(status=files.manifest_status)
            if tag not in files.manifests:
                raise web.HTTPNotFound
            return web.Response(body=files.manifests[tag])
        if files.gate is not None:
            await files.gate.wait()
        response = web.StreamResponse(headers=files.headers)
        if not files.chunked:
            response.content_length = len(data)
        await response.prepare(request)
        await response.write(data if files.cut_at is None else data[: files.cut_at])
        if files.cut_at is not None:
            assert request.transport is not None
            request.transport.close()
        return response

    app = web.Application()
    root = "/me/image/releases"
    app.router.add_get(root + "/latest/download/{name}", latest)
    app.router.add_get(root + "/download/{tag}/{name}", pinned)
    app.router.add_get("/asset/{tag}/{name}", asset)
    return app


@asynccontextmanager
async def file_server() -> AsyncIterator[Files]:
    files = Files(releases={"v1.0.0": image_file()})
    runner = web.AppRunner(_app(files), access_log=None, shutdown_timeout=1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    files.base = f"http://127.0.0.1:{runner.addresses[0][1]}"
    try:
        yield files
    finally:
        await runner.cleanup()
