"""Tests of the memory of the brain commit (TASK-192).

A full brain commit reads each brain file of the tree. The tests prove:

- AC1: after many brain commits, no bytes that the read allocated stay
  alive. This is also true for a commit that a cancel stops, and for a
  commit that git fails.
- The read keeps only the bytes of the files that ``main`` lacks, so the
  memory of one commit does not grow with the history.
- The bounds of ``brain.files`` still count each file that the read accepts.
"""

from __future__ import annotations

import asyncio
import gc
import os
import tracemalloc
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from hagent_app.repos import brain
from hagent_app.repos.git import BRANCH_REF, Git, GitError
from test_code_files import Rig

# The fixture of the file tool tests, by another name: pytest finds it.
from test_code_files import rig as files_rig  # noqa: F401

RUNS = 12
FILES = 3
SIZE = 200_000


@pytest.fixture
def rig(files_rig: Rig) -> Rig:  # noqa: F811 - the fixture argument
    return files_rig


@pytest.fixture
def traced() -> Iterator[None]:
    tracemalloc.start(8)
    try:
        yield
    finally:
        tracemalloc.stop()


def _read_bytes() -> int:
    """The traced bytes that the tree read allocated and that are alive."""
    snapshot = tracemalloc.take_snapshot().filter_traces(
        [tracemalloc.Filter(inclusive=True, filename_pattern="*/repos/tree.py")]
    )
    return sum(stat.size for stat in snapshot.statistics("filename"))


async def _history(rig: Rig) -> tuple[str, Path]:
    """An agent after one turn, with ``RUNS`` runs of ``FILES`` snapshot
    files of ``SIZE`` bytes each in its history."""
    agent = await rig.agent()
    await rig.turn(agent)
    history = rig.tree(agent) / brain.HISTORY_DIR
    for run in range(RUNS):
        folder = history / f"run-{run:03d}" / brain.SNAPSHOTS_DIR
        folder.mkdir(parents=True)
        (folder.parent / "run.json").write_text("{}")
        for index in range(FILES):
            (folder / f"s{index}.json").write_bytes(os.urandom(SIZE))
    return agent.id, history


def _change(history: Path) -> Path:
    path = history / "run-000" / brain.SNAPSHOTS_DIR / "s0.json"
    path.write_bytes(os.urandom(SIZE))
    return path


async def _show(rig: Rig, agent_id: str, path: str) -> bytes:
    return await rig.repos.git(agent_id).run("show", f"{BRANCH_REF}:{path}")


@pytest.mark.usefixtures("traced")
async def test_many_brain_commits_keep_no_read_bytes(rig: Rig) -> None:
    """AC1: each commit holds the bytes of the tree, and no read bytes stay
    alive after it, without a garbage collection."""
    agent_id, history = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    tree = history.parents[1]
    for index in range(20):
        path = _change(history)
        assert await rig.repos.commit_brain(agent_id, f"commit {index}") is not None
        assert _read_bytes() < SIZE
        name = path.relative_to(tree).as_posix()
        assert await _show(rig, agent_id, name) == path.read_bytes()


async def test_a_commit_keeps_only_the_bytes_that_main_lacks(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit after a change of one file gets only that file. The other
    files stay in main, and no brain path leaves it."""
    agent_id, history = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    given: list[Mapping[str, bytes]] = []
    real = Git.commit_files

    async def spy(self: Git, *args: Any, **kwargs: Any) -> str | None:
        given.append(args[2])
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Git, "commit_files", spy)
    before = await rig.repos.git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRANCH_REF
    )
    _change(history)
    assert await rig.repos.commit_brain(agent_id, "one change") is not None
    assert [sorted(files) for files in given] == [
        [f"{brain.HISTORY_DIR}/run-000/{brain.SNAPSHOTS_DIR}/s0.json"]
    ]
    after = await rig.repos.git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRANCH_REF
    )
    assert after == before
    given.clear()
    assert await rig.repos.commit_brain(agent_id, "no change") is None
    assert given == [{}]


async def test_a_removed_brain_file_still_leaves_main(rig: Rig) -> None:
    agent_id, history = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    path = history / "run-001" / brain.SNAPSHOTS_DIR / "s1.json"
    path.unlink()
    assert await rig.repos.commit_brain(agent_id, "remove") is not None
    names = await rig.repos.git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRANCH_REF
    )
    assert b"run-001/snapshots/s1.json" not in names
    assert b"run-001/snapshots/s0.json" in names


async def test_the_byte_bound_counts_the_files_that_main_holds(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound of ``brain.files`` keeps its meaning: it counts each file
    that the read accepts, also a file that main holds with the same
    bytes."""
    agent_id, _ = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    monkeypatch.setattr(brain, "MAX_TOTAL_BYTES", SIZE * 2)
    with pytest.raises(brain.BrainError):
        await rig.repos.commit_brain(agent_id, "over the bound")


@pytest.mark.usefixtures("traced")
async def test_a_cancelled_commit_keeps_no_read_bytes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel while git stores the blobs frees the read bytes."""
    agent_id, history = await _history(rig)
    real = Git._internal
    started = asyncio.Event()

    async def stuck(self: Git, *args: str, **kwargs: Any) -> str:
        if args[0] == "hash-object":
            started.set()
            await asyncio.Event().wait()
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Git, "_internal", stuck)
    for index in range(3):
        started.clear()
        _change(history)
        task = asyncio.create_task(rig.repos.commit_brain(agent_id, f"c{index}"))
        await started.wait()
        assert _read_bytes() >= SIZE
        task.cancel()
        await asyncio.wait([task])
        assert task.cancelled()
        del task
    assert _read_bytes() < SIZE


@pytest.mark.usefixtures("traced")
async def test_a_failed_commit_keeps_no_read_bytes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A git failure in the commit frees the read bytes."""
    agent_id, history = await _history(rig)
    real = Git._internal

    async def late(self: Git, *args: str, **kwargs: Any) -> str:
        if args[0] == "read-tree" and kwargs.get("index") is not None:
            msg = "git read-tree took longer than 60 seconds"
            raise GitError(msg, "git_timeout")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Git, "_internal", late)
    for index in range(3):
        _change(history)
        with pytest.raises(GitError):
            await rig.repos.commit_brain(agent_id, f"c{index}")
    assert _read_bytes() < SIZE
    gc.collect()
    assert _read_bytes() < SIZE
