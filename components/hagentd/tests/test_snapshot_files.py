"""TASK-293.18: the file browser on a version of a machine.

A folder of the test stands for the snapshot. The machine made each name and
link in it. No test needs Incus.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.machine.browse import BrowseError, Limits, MachineFiles, path_token
from hagent_app.machine.sftp import SftpError
from hagent_app.machine.snapshot_files import SnapshotReader
from hagent_app.machine.versions import VersionError

AGENT = "a1"
VERSION = "operator-20261230t120000z-abcdef"
# No request of a slow host reaches these limits.
LIMITS = Limits(seconds=600, download_seconds=36_000)


class Snapshot:
    def __init__(self, root: Path, limits: Limits = LIMITS) -> None:
        self.root = root

        async def folder(agent_id: str, version: str) -> Path:
            if (agent_id, version) != (AGENT, VERSION):
                raise VersionError("not_found", "no version with this ID")
            return root

        async def starting(_agent_id: str) -> bool:
            return False

        # No machine and no Incus: a call to one of them fails the test.
        nothing = cast("Any", None)
        self.files = MachineFiles(
            nothing, nothing, starting, limits, version_root=folder
        )

    def add(self, path: str, data: bytes | str = "") -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.encode() if isinstance(data, str) else data)
        return target

    async def view(self, path: bytes | None = None) -> dict[str, Any]:
        token = None if path is None else path_token(path)
        return await self.files.view(AGENT, token, VERSION)

    async def download(self, path: bytes) -> bytes:
        async with self.files.download(AGENT, path_token(path), VERSION) as found:
            return b"".join([part async for part in found.chunks])


@pytest.fixture
def snapshot(tmp_path: Path) -> Snapshot:
    (tmp_path / "secret").write_text("app token")
    (tmp_path / "rootfs").mkdir()
    return Snapshot(tmp_path / "rootfs")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """The type of each file that the app opens for a read."""
    real, modes = os.open, list[int]()

    def record(path: Any, flags: int, *more: Any, **named: Any) -> int:
        handle = real(path, flags, *more, **named)
        if not flags & os.O_PATH:
            modes.append(stat.S_IFMT(os.fstat(handle).st_mode))
        return handle

    monkeypatch.setattr(os, "open", record)
    yield modes
    assert set(modes) <= {stat.S_IFREG, stat.S_IFDIR}


async def test_a_version_shows_its_folders_and_files(snapshot: Snapshot) -> None:
    snapshot.add("srv/agent/main.py", "print('hello')\n")
    snapshot.add("srv/agent/data/x.bin", b"\0\1")
    first = await snapshot.view()
    assert first["path"] == "/srv/agent"
    assert [(e["name"], e["type"]) for e in first["entries"]] == [
        ("data", "directory"),
        ("main.py", "file"),
    ]
    file = await snapshot.view(b"/srv/agent/main.py")
    assert (file["kind"], file["text"]) == ("text", "print('hello')")
    assert await snapshot.download(b"/srv/agent/data/x.bin") == b"\0\1"
    big = os.urandom(600 * 1024)
    snapshot.add("big", big)
    assert await snapshot.download(b"/big") == big


async def test_an_unknown_version_is_not_found(snapshot: Snapshot) -> None:
    with pytest.raises(BrowseError) as caught:
        await snapshot.files.view(AGENT, "/", "agent-20261230t120000z-zzzzzz")
    assert caught.value.code == "not_found"


@pytest.mark.parametrize("up", ["/", "../../../../", "/../../"])
async def test_a_link_never_leads_out_of_the_version(
    snapshot: Snapshot, tmp_path: Path, up: str
) -> None:
    secret = str(tmp_path / "secret")
    (snapshot.root / "leak").symlink_to(up + secret.lstrip("/"))
    (snapshot.root / "dir").symlink_to(up + str(tmp_path).lstrip("/"))
    for path in (b"/leak", b"/dir/secret", b"/dir"):
        with pytest.raises(BrowseError) as caught:
            await snapshot.view(path)
        assert caught.value.code == "not_found"
    with pytest.raises(BrowseError):
        await snapshot.download(b"/leak")
    # The list shows the links and says nothing about files of the host.
    entries = (await snapshot.view(b"/"))["entries"]
    assert [e["type"] for e in entries] == ["link", "link"]
    assert all("target_type" not in e for e in entries)
    # The same path inside the version is the target.
    snapshot.add(secret.lstrip("/"), "in the version")
    assert (await snapshot.view(b"/leak"))["text"] == "in the version"
    assert await snapshot.download(b"/dir/secret") == b"in the version"


async def test_the_reader_follows_no_link_itself(
    snapshot: Snapshot, tmp_path: Path
) -> None:
    """Also a part that becomes a link after the check leads nowhere."""
    (snapshot.root / "dir").symlink_to(tmp_path)
    (snapshot.root / "file").symlink_to(tmp_path / "secret")
    reader = SnapshotReader(snapshot.root, 10)
    assert (await reader.lstat(b"/file")).is_link
    for call in (
        reader.lstat(b"/dir/secret"),
        reader.read(b"/dir/secret", 0, 10),
        reader.read(b"/file", 0, 10),
        reader.open(b"/file"),
        reader.lstat(b"/../secret"),
        reader.read(b"/dir/../../secret", 0, 10),
    ):
        with pytest.raises(SftpError):
            await call
    with pytest.raises(SftpError):
        _ = [e async for e in reader.entries(b"/dir")]


async def test_a_special_file_is_never_opened(
    snapshot: Snapshot, opened: list[int]
) -> None:
    os.mkfifo(snapshot.root / "pipe")
    os.mknod(snapshot.root / "socket", stat.S_IFSOCK | 0o600)
    (snapshot.root / "to-pipe").symlink_to("pipe")
    for name, label in (
        (b"/pipe", "Named pipe"),
        (b"/socket", "Socket"),
        (b"/to-pipe", "Named pipe"),
    ):
        view = await snapshot.view(name)
        assert (view["kind"], view["label"], view["download"]) == (
            "special",
            label,
            False,
        )
        with pytest.raises(BrowseError) as caught:
            await snapshot.download(name)
        assert caught.value.code == "not_a_file"
        with pytest.raises(SftpError):
            await SnapshotReader(snapshot.root, 10).read(name, 0, 1)
    assert opened == []
    assert {e["type"] for e in (await snapshot.view(b"/"))["entries"]} == {
        "special",
        "link",
    }


async def test_the_limits_of_the_machine_hold(tmp_path: Path) -> None:
    root = tmp_path / "rootfs"
    root.mkdir()
    snapshot = Snapshot(
        root, replace(LIMITS, entries=5, view_bytes=100, download_bytes=1000)
    )
    for n in range(9):
        snapshot.add(f"many/{n}")
    many = await snapshot.view(b"/many")
    assert (len(many["entries"]), many["more"]) == (5, True)
    snapshot.add("text", "x" * 101)
    assert (await snapshot.view(b"/text"))["kind"] == "large"
    # A sparse file of 1 TiB.
    with (root / "sparse").open("wb") as file:
        file.truncate(1024**4)
    view = await snapshot.view(b"/sparse")
    assert (view["kind"], view["download"]) == ("binary", False)
    with pytest.raises(BrowseError) as caught:
        await snapshot.download(b"/sparse")
    assert caught.value.code == "too_large"
    (root / "loop").symlink_to("loop")
    with pytest.raises(BrowseError) as caught:
        await snapshot.view(b"/loop")
    assert caught.value.code == "not_found"


async def test_names_and_times_of_the_machine_are_no_fault(
    snapshot: Snapshot,
) -> None:
    name = b"\xff%\n\x1b[31m"
    path = os.fsencode(snapshot.root) + b"/" + name
    snapshot.add(os.fsdecode(name), "x")
    for seconds in (-(2**33), 2**33):
        os.utime(path, (0, seconds))
        (entry,) = (await snapshot.view(b"/"))["entries"]
        assert entry["token"] == path_token(name)
        view = await snapshot.view(b"/" + name)
        assert view["text"] == "x"
        assert view["modified_at"][:4] in {"1970", "2106"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads each file")
async def test_a_file_that_the_app_cannot_read_gives_an_error(
    snapshot: Snapshot,
) -> None:
    snapshot.add("closed").chmod(0)
    with pytest.raises(BrowseError) as caught:
        await snapshot.view(b"/closed")
    assert caught.value.code == "no_access"


async def test_a_request_leaves_no_open_handle(snapshot: Snapshot) -> None:
    snapshot.add("srv/agent/a", "x")
    (snapshot.root / "gone").symlink_to("nothing")

    def handles() -> int:
        return len(list(Path("/proc/self/fd").iterdir()))

    await snapshot.view()
    before = handles()
    for _ in range(5):
        await snapshot.view()
        await snapshot.download(b"/srv/agent/a")
        for path in (b"/gone", b"/srv/agent/a/b", b"/none"):
            with pytest.raises(BrowseError):
                await snapshot.view(path)
    assert handles() == before
    assert snapshot.files.places() == 0
