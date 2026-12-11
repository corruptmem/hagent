"""The fast paths of the repository reads and writes (TASK-236).

Each fast path must give what git gives, or leave the question to git. So
these tests compare with git, and they damage the files that a fast path
reads."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from hagent_app.repos import git as git_module
from hagent_app.repos.git import BranchRefusedError, Git, GitError
from hagent_app.repos.objects import blob_pack, loose_commit, only_branch, unborn
from hagent_app.tools.executor import _json_schema
from helpers.wait import WAIT_SECONDS
from pydantic import BaseModel

REF = "refs/heads/main"


def _real(git: Git, *args: str, data: bytes | None = None) -> str:
    """The output of a plain git command on the repository of ``git``."""
    command = ["git", f"--git-dir={git.git_dir}", f"--work-tree={git.tree}", *args]
    done = subprocess.run(  # noqa: S603 - fixed commands of this file
        command, input=data, capture_output=True, check=True
    )
    return done.stdout.decode().strip()


class _Steps:
    """The git commands that a ``Git`` ran."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ran: list[str] = []
        real = Git._exec

        async def counted(
            git: Git, args: tuple[str, ...], *rest: Any, **more: Any
        ) -> Any:
            self.ran.append(args[0])
            return await real(git, args, *rest, **more)

        monkeypatch.setattr(Git, "_exec", counted)

    def take(self) -> list[str]:
        ran, self.ran = self.ran, []
        return ran


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> _Steps:
    return _Steps(monkeypatch)


@pytest.fixture
async def git(tmp_path: Path) -> Git:
    """A repository with no commit."""
    for name in ("git", "tree", "home"):
        (tmp_path / name).mkdir()
    made = Git(tmp_path / "git", tmp_path / "tree", tmp_path / "home")
    await made.init()
    return made


async def _commit(git: Git, **files: str) -> str:
    for name, text in files.items():
        target = git.tree / name.replace("__", "/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    await git.commit(git_module.APP, "Change")
    return _real(git, "rev-parse", REF)


async def test_head_reads_a_loose_commit_with_no_process(
    git: Git, steps: _Steps
) -> None:
    steps.take()
    assert await git.head() is None
    assert steps.take() == []
    sha = await _commit(git, a="1")
    steps.take()
    assert await git.head() == sha
    assert steps.take() == []
    assert loose_commit(git.git_dir, REF) == (
        sha,
        _real(git, "rev-parse", f"{REF}^{{tree}}"),
    )


async def test_a_packed_ref_and_a_packed_commit_go_to_git(
    git: Git, steps: _Steps
) -> None:
    sha = await _commit(git, a="1")
    _real(git, "repack", "-a", "-d", "-q")
    assert loose_commit(git.git_dir, REF) is None
    assert await git.head() == sha
    _real(git, "pack-refs", "--all")
    steps.take()
    # The branch has no ref file now, and it is not unborn.
    assert not unborn(git.git_dir, REF)
    assert not only_branch(git.git_dir, REF)
    assert await git.head() == sha
    assert steps.take() == ["rev-parse"]


async def test_a_damaged_file_never_gives_a_commit(git: Git) -> None:
    sha = await _commit(git, a="1")
    other = _real(git, "hash-object", "-w", "--stdin", data=b"no commit")
    second = _real(git, "commit-tree", f"{REF}^{{tree}}", "-m", "other")
    path = git.git_dir / "objects" / sha[:2] / sha[2:]
    good = path.read_bytes()
    path.chmod(0o644)
    # Cut short, no zlib data, the bytes of a blob and of another commit, and
    # data after the object.
    blob, commit = (
        (git.git_dir / "objects" / o[:2] / o[2:]).read_bytes() for o in (other, second)
    )
    for bad in (good[:20], b"", b"junk", blob, commit, good + b"x"):
        path.write_bytes(bad)
        assert loose_commit(git.git_dir, REF) is None
    path.write_bytes(good)
    assert loose_commit(git.git_dir, REF) is not None
    ref = git.git_dir / REF
    for text in ("", "ref: refs/heads/x\n", sha[:39] + "\n", f"{sha}\n{sha}\n"):
        ref.write_text(text)
        assert loose_commit(git.git_dir, REF) is None
    ref.write_text(sha + "\n")
    (git.git_dir / "HEAD").write_text("ref: refs/heads/other\n")
    assert loose_commit(git.git_dir, REF) is None
    assert not unborn(git.git_dir, REF)


@pytest.mark.parametrize("name", ["HEAD", REF, "object"])
async def test_a_fifo_or_a_link_goes_to_git(git: Git, name: str) -> None:
    """A plain read of a FIFO waits without end."""
    sha = await _commit(git, a="1")
    path = git.git_dir / (f"objects/{sha[:2]}/{sha[2:]}" if name == "object" else name)
    kept = path.rename(git.git_dir / "kept")
    path.symlink_to(kept)
    assert loose_commit(git.git_dir, REF) is None
    path.unlink()
    os.mkfifo(path)
    async with asyncio.timeout(WAIT_SECONDS):
        assert await asyncio.to_thread(loose_commit, git.git_dir, REF) is None
        assert not await asyncio.to_thread(unborn, git.git_dir, REF)


async def test_a_large_commit_goes_to_git(git: Git) -> None:
    """A small file that unpacks to many bytes: the fast path stops at its
    limit, and git reads the commit."""
    await _commit(git, a="1")
    message = b"x" * (2 * 1024 * 1024)
    large = _real(git, "commit-tree", f"{REF}^{{tree}}", "-F", "-", data=message)
    path = git.git_dir / "objects" / large[:2] / large[2:]
    assert path.stat().st_size < 100_000
    _real(git, "update-ref", REF, large)
    assert loose_commit(git.git_dir, REF) is None
    assert await git.head() == large


async def test_only_branch_sees_another_branch(git: Git) -> None:
    sha = await _commit(git, a="1")
    assert only_branch(git.git_dir, REF)
    _real(git, "update-ref", "refs/heads/folder/x", sha)
    assert not only_branch(git.git_dir, REF)


async def test_a_branch_below_main_is_another_branch(git: Git) -> None:
    sha = await _commit(git, a="1")
    (git.git_dir / REF).unlink()
    (git.git_dir / REF).mkdir()
    (git.git_dir / REF / "x").write_text(sha + "\n")
    assert not only_branch(git.git_dir, REF)
    with pytest.raises(BranchRefusedError, match="main/x"):
        await git.require_main()


@pytest.mark.parametrize("size", [0, 1, 15, 16, 2047, 2048, 300_000])
async def test_git_reads_each_blob_of_a_pack(git: Git, size: int) -> None:
    """15 and 2047 are the last sizes with a header of 1 and 2 bytes."""
    blobs = [b"x" * size, b"other"]
    _real(git, "unpack-objects", "-q", data=blob_pack(blobs))
    for data in blobs:
        sha = _real(git, "hash-object", "--stdin", data=data)
        assert _real(git, "cat-file", "-s", sha) == str(len(data))


async def test_blobs_gives_what_blob_gives(git: Git, steps: _Steps) -> None:
    await _commit(git, a="1\n\nmissing\n", empty="", src__b="2")
    paths = ["a", "none", "empty", "src", "src/b"]
    steps.take()
    found = await git.blobs(paths)
    assert steps.take() == ["cat-file"]
    assert found == {
        "a": b"1\n\nmissing\n",
        "none": None,
        "empty": b"",
        "src": None,
        "src/b": b"2",
    }
    assert found == {path: await git.blob(path) for path in paths}
    assert await git.blobs([]) == {}


async def test_a_damaged_blob_does_not_hide_the_others(git: Git) -> None:
    await _commit(git, a="1", b="2")
    sha = _real(git, "rev-parse", f"{REF}:a")
    path = git.git_dir / "objects" / sha[:2] / sha[2:]
    path.chmod(0o644)
    path.write_bytes(b"junk")
    assert await git.blobs(["a", "b"]) == {"a": None, "b": b"2"}


async def test_store_blobs_names_and_stores_each_file(
    git: Git, steps: _Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"a": b"1", "same": b"1", "crlf": b"x\r\n", "empty": b""}
    want = {p: _real(git, "hash-object", "--stdin", data=d) for p, d in files.items()}
    steps.take()
    assert await git._store_blobs(files) == want
    assert steps.take() == ["unpack-objects"]
    for sha in want.values():
        assert _real(git, "cat-file", "-t", sha) == "blob"
    # A group above the limit goes blob by blob.
    monkeypatch.setattr(git_module, "_PACK_BYTES", 3)
    assert await git._store_blobs(files) == want
    assert steps.take() == ["hash-object"] * len(files)


async def test_the_identity_of_clean_code_is_the_one_of_the_index(
    git: Git, steps: _Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The short way for clean code and the long way with a temporary index
    give the same text."""
    await _commit(git, src__a="1", state__x="1")
    steps.take()
    short = await git.code_identity()
    assert steps.take() == ["status", "check-ignore", "ls-tree"]

    async def never(_git: Git, _paths: Sequence[str]) -> bool:
        return False

    with monkeypatch.context() as patch:
        patch.setattr(Git, "_clean", never)
        assert await git.code_identity() == short
    # The same size, an untracked file and a removed file each count.
    (git.tree / "src/a").write_text("2")
    changed = await git.code_identity()
    (git.tree / "src/a").write_text("1")
    (git.tree / "src/new").write_text("")
    untracked = await git.code_identity()
    (git.tree / "src/new").unlink()
    (git.tree / "src/a").unlink()
    removed = await git.code_identity()
    assert len({short, changed, untracked, removed}) == 4
    (git.tree / "src/a").write_text("1")
    (git.tree / "state/x").write_text("2")
    assert await git.code_identity() == short


async def test_a_damaged_index_does_not_stop_the_identity(git: Git) -> None:
    await _commit(git, src__a="1")
    want = await git.code_identity()
    for bad in (b"junk", b""):
        (git.git_dir / "index").write_bytes(bad)
        assert await git.code_identity() == want


@pytest.mark.parametrize("new", [True, False])
async def test_an_ignored_code_folder_has_no_identity(git: Git, new: bool) -> None:
    """``git status`` hides a new file of an ignored folder. The caller then
    loads the code again."""
    await _commit(git, src__a="1")
    (git.tree / ".gitignore").write_text("src/\n")
    if new:
        (git.tree / "src/n.py").write_text("1")
    with pytest.raises(GitError, match="ignored"):
        await git.code_identity()


async def test_an_ignored_path_that_does_not_exist_is_no_problem(git: Git) -> None:
    await _commit(git, src__a="1")
    want = await git.code_identity()
    (git.tree / ".gitignore").write_text("env\n")
    assert await git.code_identity() == want


def test_each_caller_gets_its_own_schema() -> None:
    class Args(BaseModel):
        name: str

    first = _json_schema(Args)
    first["properties"].clear()
    assert _json_schema(Args) == Args.model_json_schema()
