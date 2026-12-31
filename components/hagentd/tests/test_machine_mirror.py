"""TASK-241.7: the app mirrors a git repository of a machine.

A local folder stands for the machine (``LocalReader``): it gives the read
calls of the SFTP client. The tests make real git repositories in it, also
hostile ones. No test reaches a network or a real machine.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.machine.mirror import (
    INCOMING,
    MAIN,
    Mirror,
    MirrorError,
    MirrorLimits,
    list_objects,
    read_tip,
)
from hagent_app.machine.sftp import Attrs, SftpError

if TYPE_CHECKING:
    from hagent_app.machine.browse import Reader

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="no git")

_NO_FILE = 2


class LocalReader:
    """The read calls of ``SftpClient`` on a local folder. A path names a
    file below ``root``. As the SFTP server of Incus, ``open`` follows a
    link; ``lstat`` does not. It counts the open file and directory
    handles, as the SFTP server holds them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.opened: list[bytes] = []
        self._files: dict[bytes, Any] = {}
        self._made = 0
        self.open_dirs = 0
        self.most_open = 0

    @property
    def open_now(self) -> int:
        return len(self._files) + self.open_dirs

    def _count(self) -> None:
        self.most_open = max(self.most_open, self.open_now)

    def _path(self, path: bytes) -> str:
        return os.fsdecode(self.root) + os.fsdecode(path)

    @staticmethod
    def _attrs(st: os.stat_result) -> Attrs:
        return Attrs(st.st_mode, st.st_size, int(st.st_mtime))

    async def lstat(self, path: bytes) -> Attrs:
        try:
            return self._attrs(os.lstat(self._path(path)))
        except FileNotFoundError:
            raise SftpError(_NO_FILE) from None

    async def readlink(self, path: bytes) -> bytes:
        return os.fsencode(Path(self._path(path)).readlink())  # noqa: ASYNC240

    async def entries(self, path: bytes) -> AsyncGenerator[tuple[bytes, Attrs]]:
        try:
            names = sorted(os.listdir(self._path(path)))  # noqa: PTH208
        except FileNotFoundError:
            raise SftpError(_NO_FILE) from None
        self.open_dirs += 1
        self._count()
        try:
            for name in names:
                full = self._path(path) + "/" + name
                yield os.fsencode(name), self._attrs(os.lstat(full))
        finally:
            self.open_dirs -= 1

    async def open(self, path: bytes) -> tuple[bytes, Attrs]:
        self.opened.append(path)
        self._made += 1
        handle = os.fsencode(str(self._made))
        file = Path(self._path(path)).open("rb")  # noqa: ASYNC230, SIM115 - a fake
        self._files[handle] = file
        self._count()
        return handle, self._attrs(os.fstat(file.fileno()))

    async def close(self, handle: bytes) -> None:
        self._files.pop(handle).close()

    async def read(self, handle: bytes, offset: int, count: int) -> bytes:
        file = self._files[handle]
        file.seek(offset)
        return bytes(file.read(min(count, 32 * 1024)))


def git(repo: Path, *args: str) -> str:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(  # noqa: S603
        ["git", "-c", "core.hooksPath=/dev/null", *args],  # noqa: S607
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, name: str = "a.txt", text: str = "one") -> str:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def machine(tmp_path: Path) -> Path:
    root = tmp_path / "machine"
    repo = root / "srv" / "climate-agent"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "--initial-branch=main")
    return root


@pytest.fixture
def mirror(tmp_path: Path) -> Mirror:
    return Mirror(tmp_path / "mirrors")


PATH = b"/srv/climate-agent"


async def sync(
    mirror: Mirror,
    machine: Path,
    path: bytes = PATH,
    reader: LocalReader | None = None,
    name: str = "climate",
) -> Any:
    return await mirror.sync(
        reader or LocalReader(machine), "a1", name, path, GIT_WRITES.write
    )


def mirror_git(mirror: Mirror, *args: str) -> str:
    return git(mirror.paths("a1", "climate").mirror, *args)


async def test_a_new_commit_reaches_the_mirror(mirror: Mirror, machine: Path) -> None:
    repo = machine / "srv" / "climate-agent"
    first = commit(repo)
    state = await sync(mirror, machine)
    assert state.error is None
    assert state.commit == first
    assert await mirror.head("a1", "climate") == first
    second = commit(repo, "b.txt", "two")
    state = await sync(mirror, machine)
    assert (state.commit, state.machine_commit, state.diverged) == (
        second,
        second,
        False,
    )
    assert await mirror.head("a1", "climate") == second
    assert mirror_git(mirror, "cat-file", "-p", f"{second}:b.txt") == "two"
    # The staging ref is not a branch: the push sends main only.
    assert (
        mirror_git(mirror, "for-each-ref", "--format=%(refname)", "refs/heads/") == MAIN
    )


async def test_a_packed_repository_and_packed_refs(
    mirror: Mirror, machine: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    commit(repo)
    head = commit(repo, "b.txt")
    git(repo, "gc", "-q", "--prune=now")
    assert not (repo / ".git" / "refs" / "heads" / "main").exists()
    state = await sync(mirror, machine)
    assert state.error is None
    assert await mirror.head("a1", "climate") == head
    quarantine = mirror.paths("a1", "climate").quarantine
    # The app made each index itself.
    packs = sorted(p.suffix for p in (quarantine / "objects" / "pack").iterdir())
    assert packs[:2] == [".idx", ".pack"]


def pack_new_objects(repo: Path, name: str) -> Path:
    """Pack the loose objects of ``repo`` alone. ``name`` is one hexadecimal
    digit: it sets the place of the pack in the order of the names."""
    folder = repo / ".git" / "objects" / "pack"
    before = set(folder.glob("*.pack"))
    git(repo, "repack", "-q", "-d")
    (made,) = set(folder.glob("*.pack")) - before
    for path in folder.glob(f"{made.stem}.*"):
        path.rename(folder / f"pack-{name * 40}{path.suffix}")
    return folder / f"pack-{name * 40}.pack"


@pytest.mark.parametrize("names", [("0", "f"), ("f", "0")])
async def test_two_packs_sync_in_each_order(
    mirror: Mirror, machine: Path, names: tuple[str, str]
) -> None:
    repo = machine / "srv" / "climate-agent"
    commit(repo)
    pack_new_objects(repo, names[0])
    # The second commit and its tree name objects of the first pack.
    head = commit(repo, "b.txt", "two")
    pack_new_objects(repo, names[1])
    assert not list((repo / ".git" / "objects").glob("[0-9a-f][0-9a-f]"))
    state = await sync(mirror, machine)
    assert (state.error, state.commit) == (None, head)
    assert mirror_git(mirror, "cat-file", "-p", f"{head}:a.txt") == "one"
    mirror_git(mirror, "fsck", "--full", "--strict")


async def test_a_cruft_pack_with_a_missing_object_syncs(
    mirror: Mirror, machine: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    commit(repo)
    dropped = commit(repo, "b.txt", "two")
    blob = git(repo, "rev-parse", f"{dropped}:b.txt")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    head = commit(repo, "c.txt", "three")
    git(repo, "reflog", "expire", "--expire=all", "--all")
    # git keeps unreachable objects by age, so a cruft pack can hold a tree
    # without its blob.
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    git(repo, "gc", "-q", "--cruft", "--prune=2.weeks.ago")
    folder = repo / ".git" / "objects" / "pack"
    assert len(list(folder.glob("*.mtimes"))) == 1
    assert len(list(folder.glob("*.pack"))) == 2
    state = await sync(mirror, machine)
    assert (state.error, state.commit) == (None, head)
    # An unreachable commit does not reach the mirror.
    with pytest.raises(subprocess.CalledProcessError):
        mirror_git(mirror, "cat-file", "-e", dropped)


async def test_a_pack_without_a_needed_object_stores_nothing(
    mirror: Mirror, machine: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    good = commit(repo)
    assert (await sync(mirror, machine)).commit == good
    commit(repo, "b.txt", "two")
    lost = pack_new_objects(repo, "0")
    commit(repo, "c.txt", "three")
    pack_new_objects(repo, "f")
    lost.unlink()
    state = await sync(mirror, machine)
    assert state.error is not None
    assert state.commit == good
    assert await mirror.head("a1", "climate") == good
    assert not mirror.paths("a1", "climate").quarantine.exists()
    mirror_git(mirror, "fsck", "--full", "--strict")


async def test_a_corrupt_object_in_a_pack_stores_nothing(
    mirror: Mirror, machine: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    good = commit(repo)
    assert (await sync(mirror, machine)).commit == good
    # A tree with a file name that git does not accept.
    blob = git(repo, "rev-parse", f"{good}:a.txt")
    raw = b"100644 .git\0" + bytes.fromhex(blob)
    (repo / "tree").write_bytes(raw)
    tree = git(repo, "hash-object", "-t", "tree", "-w", "--literally", "tree")
    bad = git(repo, "commit-tree", tree, "-p", good, "-m", "bad")
    git(repo, "update-ref", MAIN, bad)
    pack_new_objects(repo, "0")
    state = await sync(mirror, machine)
    assert state.error is not None
    assert state.commit == good
    assert not mirror.paths("a1", "climate").quarantine.exists()


async def test_only_new_object_files_are_copied(mirror: Mirror, machine: Path) -> None:
    repo = machine / "srv" / "climate-agent"
    commit(repo)
    reader = LocalReader(machine)
    await mirror.sync(reader, "a1", "climate", PATH, GIT_WRITES.write)
    first = len(reader.opened)
    commit(repo, "b.txt", "two")
    reader = LocalReader(machine)
    await mirror.sync(reader, "a1", "climate", PATH, GIT_WRITES.write)
    objects = [p for p in reader.opened if b"/objects/" in p]
    # A commit, a tree and a blob: three new loose objects.
    assert len(objects) == 3
    assert first > len(objects)


async def test_the_path_can_be_a_link_in_the_machine(
    mirror: Mirror, machine: Path
) -> None:
    head = commit(machine / "srv" / "climate-agent")
    # An absolute link resolves inside the machine, not on the host.
    (machine / "repo").symlink_to("/srv/climate-agent")
    state = await sync(mirror, machine, b"/repo")
    assert state.commit == head


async def test_a_hostile_configuration_has_no_effect(
    mirror: Mirror, machine: Path, tmp_path: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    head = commit(repo)
    marker = tmp_path / "marker"
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for hook in (
        "post-checkout",
        "pre-receive",
        "post-update",
        "reference-transaction",
    ):
        (hooks / hook).write_text(f"#!/bin/sh\ntouch {marker}\n")
        (hooks / hook).chmod(0o755)
    with (repo / ".git" / "config").open("a") as config:
        config.write(
            f"[core]\n\tfsmonitor = touch {marker}\n\thooksPath = {hooks}\n"
            f"\tsshCommand = touch {marker}\n"
            f"[uploadpack]\n\tpackObjectsHook = touch {marker}\n"
            '[remote "origin"]\n\turl = https://example.invalid/x\n'
        )
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* filter=evil\n")
    state = await sync(mirror, machine)
    assert state.error is None
    assert state.commit == head
    assert not marker.exists()
    paths = mirror.paths("a1", "climate")
    for repo_dir in (paths.mirror, paths.quarantine):
        text = (repo_dir / "config").read_text()
        assert "fsmonitor" not in text
        assert "touch" not in text
        assert "origin" not in text
        assert not (repo_dir / "hooks").exists()
        assert not (repo_dir / "info" / "attributes").exists()


async def test_alternates_and_links_in_objects_copy_nothing_of_the_host(
    mirror: Mirror, machine: Path, tmp_path: Path
) -> None:
    host = tmp_path / "host"
    host.mkdir()
    git(host, "init", "-q", "--initial-branch=main")
    secret = commit(host, "secret.txt", "host secret")
    repo = machine / "srv" / "climate-agent"
    objects = repo / ".git" / "objects"
    # The machine names the objects of a host repository.
    (objects / "info").mkdir(exist_ok=True)
    (objects / "info" / "alternates").write_text(f"{host}/.git/objects\n")
    (objects / "info" / "http-alternates").write_text("https://example.invalid\n")
    # A link to a host folder with the name of an object folder, and a link
    # to a host pack.
    host_dir = secret[:2]
    (objects / host_dir).symlink_to(host / ".git" / "objects" / host_dir)
    git(host, "gc", "-q")
    pack = next((host / ".git" / "objects" / "pack").glob("*.pack"))
    (objects / "pack").mkdir(exist_ok=True)
    (objects / "pack" / pack.name).symlink_to(pack)
    # main names the host commit: the machine holds none of its objects.
    (repo / ".git" / "refs" / "heads").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "refs" / "heads" / "main").write_text(secret + "\n")
    state = await sync(mirror, machine)
    assert state.error is not None
    assert state.commit is None
    assert await mirror.head("a1", "climate") is None
    paths = mirror.paths("a1", "climate")
    # The quarantine went after the failure, and the mirror has no object.
    assert not paths.quarantine.exists()
    assert not (paths.mirror / "objects" / "info" / "alternates").exists()
    with pytest.raises(subprocess.CalledProcessError):
        mirror_git(mirror, "cat-file", "-e", secret)


async def test_a_corrupt_object_stores_nothing(mirror: Mirror, machine: Path) -> None:
    repo = machine / "srv" / "climate-agent"
    good = commit(repo)
    assert (await sync(mirror, machine)).commit == good
    bad = commit(repo, "b.txt", "two")
    blob = git(repo, "rev-parse", f"{bad}:b.txt")
    path = repo / ".git" / "objects" / blob[:2] / blob[2:]
    path.chmod(0o644)
    # Another valid object under the name of the blob.
    other = repo / ".git" / "objects" / good[:2] / good[2:]
    path.write_bytes(other.read_bytes())
    state = await sync(mirror, machine)
    assert state.error is not None
    assert state.failures == 1
    assert state.retry_at is not None
    assert state.commit == good
    assert await mirror.head("a1", "climate") == good
    assert not mirror.paths("a1", "climate").quarantine.exists()
    # A good object again: the next sync works.
    git(repo, "hash-object", "-w", "b.txt")
    path.chmod(0o644)
    path.unlink()
    git(repo, "hash-object", "-w", "b.txt")
    state = await sync(mirror, machine)
    assert (state.error, state.commit, state.failures) == (None, bad, 0)


async def test_a_large_object_is_refused(tmp_path: Path, machine: Path) -> None:
    mirror = Mirror(tmp_path / "mirrors", MirrorLimits(loose_bytes=1024))
    repo = machine / "srv" / "climate-agent"
    commit(repo)
    (repo / "big.bin").write_bytes(os.urandom(64 * 1024))
    git(repo, "add", "big.bin")
    git(repo, "commit", "-q", "-m", "big")
    state = await sync(mirror, machine)
    assert state.error is not None
    assert state.error.startswith("too_large")
    assert await mirror.head("a1", "climate") is None


async def test_too_many_files_is_refused(tmp_path: Path, machine: Path) -> None:
    mirror = Mirror(tmp_path / "mirrors", MirrorLimits(files=2))
    commit(machine / "srv" / "climate-agent")
    state = await sync(mirror, machine)
    assert state.error is not None
    assert state.error.startswith("too_large")


async def test_a_listing_stops_at_the_entry_limit() -> None:
    """Review finding H1: names that are no object count too, and the
    listing stops at the limit. It never reads or keeps all entries."""
    folder = Attrs(stat.S_IFDIR | 0o755, 0, 0)
    file = Attrs(stat.S_IFREG | 0o644, 1, 0)
    seen = [0]

    class Junk:
        async def lstat(self, path: bytes) -> Attrs:
            return folder

        async def entries(self, path: bytes) -> AsyncGenerator[tuple[bytes, Attrs]]:
            if path.endswith(b"objects"):
                yield b"ab", folder
                return
            for number in range(500_000):
                seen[0] += 1
                yield b"junk%d" % number, file

    with pytest.raises(MirrorError) as err:
        await list_objects(cast("Reader", Junk()), b"/r/.git", MirrorLimits(files=10))
    assert err.value.code == "too_large"
    assert seen[0] <= 10


async def test_handles_are_closed_during_a_sync(mirror: Mirror, machine: Path) -> None:
    """Review finding M2: a sync of many objects keeps few handles open."""
    repo = machine / "srv" / "climate-agent"
    for number in range(40):
        commit(repo, f"f{number}.txt", str(number))
    reader = LocalReader(machine)
    state = await sync(mirror, machine, reader=reader)
    assert state.error is None
    assert len(reader.opened) >= 100
    assert reader.most_open <= 2
    assert reader.open_now == 0


async def test_the_repositories_of_an_agent_share_a_byte_limit(
    tmp_path: Path, machine: Path
) -> None:
    """Review finding L2: all quarantines and mirrors of one agent count."""
    commit(machine / "srv" / "climate-agent")
    first = Mirror(tmp_path / "mirrors")
    assert (await sync(first, machine)).error is None
    folder = tmp_path / "mirrors" / "a1"
    used = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    second = Mirror(tmp_path / "mirrors", MirrorLimits(agent_bytes=used + 10))
    state = await sync(second, machine, name="other")
    assert state.error is not None
    assert state.error.startswith("too_large: the repositories of this machine")


async def test_a_rewritten_main_is_shown_not_forced(
    mirror: Mirror, machine: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    commit(repo)
    first = commit(repo, "b.txt")
    await sync(mirror, machine)
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    other = commit(repo, "c.txt")
    state = await sync(mirror, machine)
    assert state.diverged
    assert state.error is None
    assert (state.commit, state.machine_commit) == (first, other)
    assert await mirror.head("a1", "climate") == first
    # The new commit is in the staging ref only.
    assert mirror_git(mirror, "rev-parse", INCOMING) == other
    # A fast-forward after it clears the state.
    git(repo, "reset", "-q", "--hard", first)
    newer = commit(repo, "d.txt")
    state = await sync(mirror, machine)
    assert (state.diverged, state.commit) == (False, newer)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("git_file", "git_file"),
        ("shallow", "unsupported_repository"),
        ("reftable", "unsupported_repository"),
        ("detached", "unsupported_head"),
        ("other_branch", "unsupported_head"),
        ("no_git", "no_repository"),
        ("sha256", "unsupported_repository"),
        ("head_link", "bad_repository"),
    ],
)
async def test_unsupported_repositories_are_refused(
    machine: Path, change: str, code: str, tmp_path: Path
) -> None:
    repo = machine / "srv" / "climate-agent"
    head = commit(repo)
    dot = repo / ".git"
    if change == "git_file":
        shutil.move(dot, tmp_path / "elsewhere.git")
        dot.write_text(f"gitdir: {tmp_path / 'elsewhere.git'}\n")
    elif change == "shallow":
        (dot / "shallow").write_text(head + "\n")
    elif change == "reftable":
        (dot / "reftable").mkdir()
    elif change == "detached":
        (dot / "HEAD").write_text(head + "\n")
    elif change == "other_branch":
        (dot / "HEAD").write_text("ref: refs/heads/dev\n")
    elif change == "no_git":
        shutil.rmtree(dot)
    elif change == "sha256":
        (dot / "refs" / "heads" / "main").write_text("a" * 64 + "\n")
    elif change == "head_link":
        (dot / "HEAD").unlink()
        (dot / "HEAD").symlink_to(tmp_path / "nothing")
    with pytest.raises(MirrorError) as err:
        await read_tip(LocalReader(machine), PATH, MirrorLimits())
    assert err.value.code == code


async def test_an_empty_repository_has_no_commit(mirror: Mirror, machine: Path) -> None:
    state = await sync(mirror, machine)
    assert (state.error, state.commit, state.machine_commit) == (None, None, None)


async def test_a_missing_path_is_an_error_with_backoff(
    mirror: Mirror, machine: Path
) -> None:
    state = await sync(mirror, machine, b"/srv/none")
    assert state.error is not None
    assert state.error.startswith("no_repository")
    again = await sync(mirror, machine, b"/srv/none")
    assert again.failures == 2
