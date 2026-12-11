"""Tests of the memory of the brain commit (TASK-192).

A full brain commit reads each brain file of the tree. The tests prove:

- AC1: after many brain commits, no bytes that the read allocated stay
  alive. This is also true for a commit that a cancel stops, and for a
  commit that git fails.
- The read keeps only the bytes of the files that ``main`` lacks, so the
  memory of one commit does not grow with the history.
- The bounds of ``brain.files`` still count each file that the read accepts.
- The shortcut takes only regular files of ``main`` (mode 100644), works
  for the batch commits of old runs, and works in a SHA-256 repository.

Round 3 (TASK-192): the memory that a turn frees goes back to the system.

- Each turn parses the history snapshot once, also after many turns: the
  brain commit reads only the snapshot states (``_newest_complete_id``).
  Each parse costs memory in the size of the history.
- The runner trims the heap after each turn, also after a failed turn.
- ``HeapTrim`` runs at most one trim at a time.
- A read of a small file with a large limit allocates about the file
  size, not the limit.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import os
import shutil
import stat
import subprocess
import tracemalloc
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import step_log
from hagent_app.code.history import LockedFileStepStore, conversation_id
from hagent_app.common.heap import HeapTrim, trim_heap
from hagent_app.repos import brain
from hagent_app.repos.brain_repo import BRAIN_REF
from hagent_app.repos.git import Git, GitError
from hagent_app.repos.tree import READ_CHUNK, blob_id, read_file
from helpers.wait import wait_until
from pydantic import ValidationError
from test_code_conversation import _chat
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
def traced() -> Iterator[Callable[[], None]]:
    """Start the trace of the allocations. The test calls it after its
    setup: the trace makes each allocation slow. One frame is enough,
    because ``_read_bytes`` filters by the file that allocates."""
    # No garbage search: it would hide bytes that only a cycle keeps alive.
    gc.disable()
    yield tracemalloc.start
    tracemalloc.stop()
    gc.enable()


def _read_bytes() -> int:
    """The traced bytes that the tree read and the pack of the blobs
    allocated and that are alive."""
    snapshot = tracemalloc.take_snapshot().filter_traces(
        [
            tracemalloc.Filter(inclusive=True, filename_pattern=f"*/repos/{name}.py")
            for name in ("tree", "objects")
        ]
    )
    return sum(stat.size for stat in snapshot.statistics("filename"))


async def _freed(size: int) -> None:
    """Fail when ``size`` read bytes or more stay alive.

    The thread of ``asyncio.to_thread`` gives its result first, and drops the
    files that it read a moment later. On a loaded host the commit can end
    before that. So this waits, and only bytes that stay are a fault."""
    await wait_until(lambda: _read_bytes() < size)


# A commit of the whole history stores its blobs with one of two commands
# (``Git._store_blobs``): a small history in one pack, a large one by file.
BOTH_WAYS = pytest.mark.parametrize(
    ("size", "command"), [(SIZE, "hash-object"), (20_000, "unpack-objects")]
)


async def _history(rig: Rig, size: int = SIZE) -> tuple[str, Path]:
    """An agent after one turn, with ``RUNS`` runs of ``FILES`` snapshot
    files of ``size`` bytes each in its history."""
    agent = await rig.agent()
    await rig.turn(agent)
    history = rig.tree(agent) / brain.HISTORY_DIR
    for run in range(RUNS):
        folder = history / f"run-{run:03d}" / brain.SNAPSHOTS_DIR
        folder.mkdir(parents=True)
        (folder.parent / "run.json").write_text("{}")
        for index in range(FILES):
            (folder / f"s{index}.json").write_bytes(os.urandom(size))
    return agent.id, history


def _change(history: Path, size: int = SIZE) -> Path:
    path = history / "run-000" / brain.SNAPSHOTS_DIR / "s0.json"
    path.write_bytes(os.urandom(size))
    return path


async def _show(rig: Rig, agent_id: str, path: str) -> bytes:
    return await rig.repos.brain_git(agent_id).run("show", f"{BRAIN_REF}:{path}")


async def test_many_brain_commits_keep_no_read_bytes(
    rig: Rig, traced: Callable[[], None]
) -> None:
    """AC1: each commit holds the bytes of the tree, and no read bytes stay
    alive after it, without a garbage collection."""
    agent_id, history = await _history(rig)
    traced()
    await rig.repos.commit_brain(agent_id, "first")
    tree = history.parents[1]
    for index in range(20):
        path = _change(history)
        assert await rig.repos.commit_brain(agent_id, f"commit {index}") is not None
        await _freed(SIZE)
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
    before = await rig.repos.brain_git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRAIN_REF
    )
    _change(history)
    assert await rig.repos.commit_brain(agent_id, "one change") is not None
    assert [sorted(files) for files in given] == [
        [f"{brain.HISTORY_DIR}/run-000/{brain.SNAPSHOTS_DIR}/s0.json"]
    ]
    after = await rig.repos.brain_git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRAIN_REF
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
    names = await rig.repos.brain_git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRAIN_REF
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


async def test_the_file_bound_counts_the_files_that_main_holds(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file bound counts each file that the read accepts, also a file
    that main holds with the same bytes. A commit with no change still
    fails when the folder holds too many files."""
    agent_id, _ = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    monkeypatch.setattr(brain, "MAX_FILES", RUNS)
    with pytest.raises(brain.BrainError, match="files"):
        await rig.repos.commit_brain(agent_id, "over the bound")


def _plumb(rig: Rig, agent_id: str, *args: str, data: bytes = b"") -> str:
    """Run git on the brain repository of ``agent_id`` with a test index,
    outside the app. The tests use it to put a path with another mode into
    the brain branch. The repository is bare: the home folder is the work
    tree of the test index."""
    paths = rig.repos.paths(agent_id)
    git_dir = paths.brain_dir
    env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_DIR": str(git_dir),
        "GIT_WORK_TREE": str(paths.home),
        "GIT_INDEX_FILE": str(git_dir / "test-index"),
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    done = subprocess.run(  # noqa: S603 - fixed git arguments of the test
        ["git", *args],  # noqa: S607
        input=data,
        env=env,
        capture_output=True,
        check=True,
    )
    return done.stdout.decode().strip()


def _put_in_branch(rig: Rig, agent_id: str, path: str, mode: str, data: bytes) -> None:
    """Commit ``data`` at ``path`` with ``mode`` on the brain branch."""
    sha = _plumb(rig, agent_id, "hash-object", "-w", "--stdin", data=data)
    _plumb(rig, agent_id, "read-tree", BRAIN_REF)
    _plumb(rig, agent_id, "update-index", "--cacheinfo", f"{mode},{sha},{path}")
    tree = _plumb(rig, agent_id, "write-tree")
    commit = _plumb(rig, agent_id, "commit-tree", tree, "-p", BRAIN_REF, "-m", "mode")
    _plumb(rig, agent_id, "update-ref", BRAIN_REF, commit)


@pytest.mark.parametrize("mode", ["100755", "120000"])
async def test_a_path_that_the_branch_holds_with_another_mode_is_read_again(
    rig: Rig, mode: str
) -> None:
    """A path that the brain branch holds as an executable file or as a
    symlink, with the blob of the bytes in the tree, is not in ``same``:
    the commit reads it again. Each brain file of the brain branch gets the
    mode 100644 (TASK-200)."""
    agent_id, history = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    path = history / "run-002" / brain.SNAPSHOTS_DIR / "s2.json"
    name = path.relative_to(history.parents[1]).as_posix()
    _put_in_branch(rig, agent_id, name, mode, path.read_bytes())
    entry = await rig.repos.brain_git(agent_id).run("ls-tree", BRAIN_REF, "--", name)
    assert entry.startswith(mode.encode())
    committed = await rig.repos.commit_brain(agent_id, "mode")
    entry = await rig.repos.brain_git(agent_id).run("ls-tree", BRAIN_REF, "--", name)
    assert committed is not None
    assert entry.startswith(b"100644 blob ")
    assert await _show(rig, agent_id, name) == path.read_bytes()


async def test_a_batch_commit_keeps_only_the_bytes_that_main_lacks(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A batch commit of old runs gets only the new and changed files of
    those runs, and no path leaves main."""
    agent_id, history = await _history(rig)
    await rig.repos.commit_brain(agent_id, "first")
    tree = history.parents[1]
    changed = _change(history)
    added = history / "run-001" / brain.SNAPSHOTS_DIR / "s9.json"
    added.write_bytes(os.urandom(SIZE))
    (history / "run-002" / brain.SNAPSHOTS_DIR / "s0.json").unlink()
    given: list[Mapping[str, bytes]] = []
    real = Git.commit_files

    async def spy(self: Git, *args: Any, **kwargs: Any) -> str | None:
        given.append(args[2])
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Git, "commit_files", spy)
    before = await rig.repos.brain_git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRAIN_REF
    )
    runs = {"run-000", "run-001", "run-002"}
    assert await rig.repos.commit_brain(agent_id, "batch", runs=runs) is not None
    assert [sorted(files) for files in given] == [
        sorted(p.relative_to(tree).as_posix() for p in (changed, added))
    ]
    after = await rig.repos.brain_git(agent_id).run(
        "ls-tree", "-r", "--name-only", BRAIN_REF
    )
    assert set(before.split(b"\n")) <= set(after.split(b"\n"))


def test_a_sha256_repository_finds_the_same_files(tmp_path: Path) -> None:
    """In a SHA-256 repository, ``blob_id`` gives the object IDs of git, so
    a file that main holds with the same bytes goes into ``same``."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    tree = tmp_path / "tree"
    folder = tree / brain.BRAIN_DIR / "notes"
    folder.mkdir(parents=True)
    (folder / "a.md").write_bytes(b"same bytes\n")
    (folder / "b.md").write_bytes(b"other bytes\n")
    env = {"PATH": os.environ.get("PATH", ""), "GIT_DIR": str(tmp_path / "git")}

    def git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed git arguments of the test
            ["git", *args],  # noqa: S607
            cwd=tree,
            env=env,
            capture_output=True,
            check=True,
        )
        return done.stdout.decode().strip()

    git("init", "--quiet", "--object-format=sha256")
    a = f"{brain.BRAIN_DIR}/notes/a.md"
    b = f"{brain.BRAIN_DIR}/notes/b.md"
    sha_a = git("hash-object", a)
    assert len(sha_a) == 64
    assert blob_id(b"same bytes\n", len(sha_a)) == sha_a
    read = brain.files(tree, known={a: sha_a, b: blob_id(b"old\n", 64)})
    assert read.same == {a}
    assert set(read.found) == {b}


@BOTH_WAYS
async def test_a_cancelled_commit_keeps_no_read_bytes(
    rig: Rig,
    traced: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    size: int,
    command: str,
) -> None:
    """A cancel while git stores the blobs frees the read bytes."""
    agent_id, history = await _history(rig, size)
    traced()
    real = Git._internal
    started = asyncio.Event()

    async def stuck(self: Git, *args: str, **kwargs: Any) -> str:
        if args[0] == command:
            started.set()
            await asyncio.Event().wait()
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Git, "_internal", stuck)
    for index in range(3):
        started.clear()
        _change(history, size)
        task = asyncio.create_task(rig.repos.commit_brain(agent_id, f"c{index}"))
        await started.wait()
        assert _read_bytes() >= size
        task.cancel()
        await asyncio.wait([task])
        assert task.cancelled()
        del task
    await _freed(size)


@BOTH_WAYS
async def test_a_failed_commit_keeps_no_read_bytes(
    rig: Rig,
    traced: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    size: int,
    command: str,
) -> None:
    """A git failure in the commit frees the read bytes."""
    agent_id, history = await _history(rig, size)
    traced()
    real = Git._internal
    ran: list[str] = []

    async def late(self: Git, *args: str, **kwargs: Any) -> str:
        ran.append(args[0])
        if args[0] == "read-tree" and kwargs.get("index") is not None:
            msg = "git read-tree took longer than 60 seconds"
            raise GitError(msg, "git_timeout")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Git, "_internal", late)
    for index in range(3):
        _change(history, size)
        with pytest.raises(GitError):
            await rig.repos.commit_brain(agent_id, f"c{index}")
    assert command in ran
    await _freed(size)


# ------------------------------------------------------------ round 3


TURNS = 6


async def test_each_turn_parses_the_history_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn loads the messages of the newest snapshot only for its
    history. The brain commit after the turn reads only the snapshot
    states. Before TASK-192 round 3, each turn parsed the snapshot twice."""
    agent = await rig.agent()
    await rig.turn(agent)
    loads: list[str] = []
    real = LockedFileStepStore.latest_snapshot

    async def spy(self: LockedFileStepStore, *args: Any, **kwargs: Any) -> Any:
        loads.append(kwargs.get("run_id", ""))
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(LockedFileStepStore, "latest_snapshot", spy)
    for index in range(TURNS):
        loads.clear()
        await rig.turn(
            agent, ("write_file", {"path": "notes.md", "content": f"{index}"})
        )
        assert len(loads) == 1, (index, loads)


async def test_the_brain_commit_still_keeps_the_newest_complete_run(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prune of the brain commit keeps the run that the next turn
    continues from, with the run ID from the snapshot states."""
    agent = await rig.agent()
    for _ in range(3):
        await rig.turn(agent)
    seen: list[frozenset[str]] = []
    real = brain.prune_plan

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["protect"])
        return real(*args, **kwargs)

    monkeypatch.setattr(brain, "prune_plan", spy)
    await rig.turn(agent)
    found = await rig.runner._newest_complete(agent.id)
    assert found is not None
    runs = await rig.runner.store(agent.id).list_runs(
        conversation_id=conversation_id(agent.id)
    )
    assert runs[-1].run_id == found[0].run_id
    # The newest complete run and the run before it (review S1).
    assert seen == [frozenset({runs[-1].run_id, runs[-2].run_id})]


async def test_the_prune_keeps_the_run_before_a_bad_complete_snapshot(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S1: the newest complete snapshot file has bad messages, so
    ``history()`` fails. The prune keeps the run before it: when the
    operator removes the bad run, the next turn continues from that run."""
    agent = await rig.agent()
    for _ in range(3):
        await rig.turn(agent)
    runs = await rig.runner.store(agent.id).list_runs(
        conversation_id=conversation_id(agent.id)
    )
    good, bad = runs[-2].run_id, runs[-1].run_id
    history = rig.tree(agent) / brain.HISTORY_DIR
    # The first message line of the step log gets a bad kind, with the
    # same length: the index stays good.
    path = history / bad / step_log.LOG_FILE
    lines = path.read_bytes().split(b"\n")
    bad_line = b'{"kind": "no such kind"}'
    lines[1] = bad_line + b" " * (len(lines[1]) - len(bad_line))
    path.write_bytes(b"\n".join(lines))
    assert await rig.runner._newest_complete_id(agent.id) == bad
    with pytest.raises((ValidationError, ValueError)):
        await rig.runner.history(agent.id)
    real = brain.prune_plan

    def tight(*args: Any, **kwargs: Any) -> Any:
        # The size rule and the count rule remove each run they can.
        return real(*args, **{**kwargs, "keep": 0, "target": 0})

    monkeypatch.setattr(brain, "prune_plan", tight)
    assert await rig.runner._commit_brain(agent.id, rig.repos, "prune") is not None
    kept = {p.name for p in history.iterdir() if p.is_dir()}
    assert {good, bad} <= kept
    assert runs[0].run_id not in kept
    shutil.rmtree(history / bad)
    found = await rig.runner.history(agent.id)
    assert found.messages


async def test_each_turn_releases_the_free_memory(rig: Rig) -> None:
    """The runner trims the heap after each turn, also after a turn that
    failed."""
    calls: list[int] = []

    async def release() -> None:
        calls.append(1)

    rig.runner.parts = dataclasses.replace(rig.runner.parts, release_memory=release)
    agent = await rig.agent()
    await rig.turn(agent)
    assert len(calls) == 1

    def fail(_messages: Any, _info: Any) -> Any:
        msg = "the model failed"
        raise RuntimeError(msg)

    rig.script.reply = fail
    rig.turns += 1
    outcome = await rig.runner(agent, _chat("work"), rig.turns)
    assert not outcome.ok
    assert len(calls) == 2


async def test_one_trim_runs_at_a_time() -> None:
    gate = asyncio.Event()
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    runs: list[int] = []

    def trim() -> bool:
        runs.append(1)
        loop.call_soon_threadsafe(started.set)
        asyncio.run_coroutine_threadsafe(gate.wait(), loop).result()
        return True

    heap = HeapTrim(trim)
    first = asyncio.create_task(heap())
    await started.wait()
    await heap()  # a trim runs: this call starts no second trim
    assert runs == [1]
    gate.set()
    await first  # the running trim runs once more for the call
    await heap()
    assert runs == [1, 1, 1]
    assert heap.count == 3


async def test_a_call_during_a_trim_trims_once_more() -> None:
    """Review N1: a turn can free its memory after the start of the running
    trim. Its call marks the running trim, and that trim runs once more.
    Many such calls give one more trim, not one each."""
    gate = asyncio.Event()
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    runs: list[int] = []

    def trim() -> bool:
        runs.append(1)
        if len(runs) == 1:
            loop.call_soon_threadsafe(started.set)
            asyncio.run_coroutine_threadsafe(gate.wait(), loop).result()
        return True

    heap = HeapTrim(trim)
    first = asyncio.create_task(heap())
    await started.wait()
    for _ in range(3):
        await heap()
    assert runs == [1]
    gate.set()
    await first
    assert runs == [1, 1]
    assert heap.count == 2


def test_the_trim_runs_on_this_host() -> None:
    """The real trim runs (glibc), or does nothing (another C library)."""
    assert trim_heap() in {True, False}


def test_a_small_read_allocates_the_file_size_not_the_limit(tmp_path: Path) -> None:
    """``os.read`` allocates its whole request first. A brain file read
    with a limit of 64 MiB must not ask for 64 MiB (TASK-192)."""
    (tmp_path / "small.json").write_bytes(b"x" * 1000)
    big = tmp_path / "big.json"
    big.write_bytes(os.urandom(3 * READ_CHUNK + 7))
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        assert read_file(
            tmp_path, "small.json", brain.MAX_SNAPSHOT_BYTES, any_mode=True
        ) == (b"x" * 1000)
        assert tracemalloc.get_traced_memory()[1] < 4 * READ_CHUNK
    finally:
        tracemalloc.stop()
    assert read_file(tmp_path, "big.json", brain.MAX_SNAPSHOT_BYTES, any_mode=True) == (
        big.read_bytes()
    )
    # The limit still holds (``test_a_file_that_grows_during_the_read``
    # covers a file that grows during the read).
    too_large = read_file(tmp_path, "big.json", 3 * READ_CHUNK, any_mode=True)
    assert getattr(too_large, "reason", None) == "too_large"


def test_a_file_that_grows_during_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N5: the file grows after the ``fstat``. Past the size from
    ``fstat``, the read asks for ``READ_CHUNK`` at a time, gets each byte,
    and still refuses the file past the limit."""
    path = tmp_path / "grows.json"
    content = os.urandom(3 * READ_CHUNK + 7)
    path.write_bytes(content)
    real = os.fstat

    def stale(fd: int) -> os.stat_result:
        info = real(fd)
        fields = list(info)
        fields[stat.ST_SIZE] = 100
        return os.stat_result(fields)

    # ``os`` is one module: the patch reaches ``repos.tree`` too.
    monkeypatch.setattr(os, "fstat", stale)
    asked: list[int] = []
    read = os.read

    def spy(fd: int, size: int) -> bytes:
        asked.append(size)
        return read(fd, size)

    monkeypatch.setattr(os, "read", spy)
    assert read_file(tmp_path, "grows.json", 4 * READ_CHUNK, any_mode=True) == content
    # Past the size from ``fstat``, each request is ``READ_CHUNK``.
    assert asked[: len(content) // READ_CHUNK + 1] == [READ_CHUNK] * 4
    too_large = read_file(tmp_path, "grows.json", 2 * READ_CHUNK, any_mode=True)
    assert getattr(too_large, "reason", None) == "too_large"
