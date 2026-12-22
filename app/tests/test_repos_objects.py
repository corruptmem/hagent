"""The fast paths of the repository reads (TASK-236).

Each fast path must give what git gives, or leave the question to git. So
these tests compare with git, and they damage the files that a fast path
reads."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from hagent_app.repos.git import Git
from hagent_app.repos.objects import loose_commit, unborn
from hagent_app.tools.executor import _json_schema
from helpers.wait import WAIT_SECONDS
from pydantic import BaseModel

REF = "refs/heads/main"
_WHO = ("-c", "user.name=app", "-c", "user.email=app@hagent.invalid")


def _real(git: Git, *args: str, data: bytes | None = None) -> str:
    """The output of a plain git command on the repository of ``git``."""
    command = ["git", f"--git-dir={git.git_dir}", *_WHO, *args]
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
    (tmp_path / "home").mkdir()
    git_dir = tmp_path / "git"
    subprocess.run(  # noqa: S603, ASYNC221 - a fixed command of this file
        ["git", "init", "--bare", "-q", "-b", "main", str(git_dir)],  # noqa: S607
        check=True,
    )
    return Git(git_dir, tmp_path / "home")


async def _commit(git: Git, **files: str) -> str:
    lines = []
    for name, text in files.items():
        blob = _real(git, "hash-object", "-w", "--stdin", data=text.encode())
        lines.append(f"100644 blob {blob}\t{name}\n")
    tree = _real(git, "mktree", data="".join(lines).encode())
    commit = _real(git, "commit-tree", tree, "-m", "Change")
    _real(git, "update-ref", REF, commit)
    return commit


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


def test_each_caller_gets_its_own_schema() -> None:
    class Args(BaseModel):
        name: str

    first = _json_schema(Args)
    first["properties"].clear()
    assert _json_schema(Args) == Args.model_json_schema()
