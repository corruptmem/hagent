"""Tests of the brain repository (TASK-200 part 2, ``repos/brain_repo.py``).

The tests prove these points:

- AC3: the app makes no commit on ``main`` at the end of a turn. It commits
  the brain folder to the branch ``brain`` of the brain repository.
  ``code_turns.history_commit`` names that commit.
- AC3: each commit of the agent carries the brain folder of that moment.
- AC6 (second half): the commit count of ``main`` for N turns.
- The prune removes a run that only the brain branch holds.
- The first brain commit of an upgraded agent starts from the brain of
  ``main`` and borrows its objects through the alternate object store.
- The maintenance pass repacks the brain repository without the objects of
  the agent repository, and squashes it above its bound.
- A crash in the middle of a brain commit leaves a usable state: the brain
  branch names the last complete commit, the prune keeps each run that the
  branch lacks, and the next turn commits.
"""

from __future__ import annotations

import asyncio
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.backup import control
from hagent_app.code import conversation as conversation_module
from hagent_app.code import turn_rows
from hagent_app.code.conversation import run_id
from hagent_app.repos import agent_git, brain, brain_repo, stale
from hagent_app.repos import service as service_module
from hagent_app.repos.git import APP, BRANCH_REF, REPACK_SECONDS, Git, GitError
from test_code_files import Rig

# The fixture of the file tool tests, by another name: pytest finds it.
from test_code_files import rig as files_rig  # noqa: F401

HISTORY = brain.HISTORY_DIR


@pytest.fixture
def rig(files_rig: Rig) -> Rig:  # noqa: F811 - the fixture argument
    """The rig of the file tool tests: the runner with the file tools."""
    return files_rig


async def _main(rig: Rig, agent_id: str, *args: str) -> str:
    return await rig.repos.git(agent_id).text(*args)


async def _brain(rig: Rig, agent_id: str, *args: str) -> str:
    return await rig.repos.brain_git(agent_id).text(*args)


async def _count(rig: Rig, agent_id: str, *, branch: str) -> int:
    if branch == "main":
        out = await _main(rig, agent_id, "rev-list", "--count", BRANCH_REF)
    else:
        out = await _brain(rig, agent_id, "rev-list", "--count", brain_repo.BRAIN_REF)
    return int(out.strip())


async def _events(rig: Rig, agent_id: str, kind: str) -> list[dict[str, Any]]:
    return [e for e in await rig.repos.events(agent_id) if e["kind"] == kind]


def _loose(git_dir: Path, sha: str) -> Path:
    return git_dir / "objects" / sha[:2] / sha[2:]


# ------------------------------------------------------------ AC3


async def test_a_turn_commits_the_brain_to_the_brain_branch_only(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: ``main`` does not move. The brain branch gets one commit of the
    author ``app`` with the run of the turn, and ``history_commit`` names
    it. The dirty files of the agent stay dirty."""
    stored: list[tuple[int, str | None]] = []
    monkeypatch.setattr(
        turn_rows,
        "set_history_commit",
        lambda _c, turn_id, commit: stored.append((turn_id, commit)),
    )
    agent = await rig.agent()
    rig.write(agent, "src/agent/__init__.py", "X = 1\n")
    head = await _main(rig, agent.id, "rev-parse", BRANCH_REF)
    await rig.turn(agent)
    assert await _main(rig, agent.id, "rev-parse", BRANCH_REF) == head
    ref = brain_repo.BRAIN_REF
    author = await _brain(rig, agent.id, "log", "-1", "--format=%an", ref)
    assert author.strip() == "app"
    paths = (await _brain(rig, agent.id, "ls-tree", "-r", "--name-only", ref)).split()
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in paths
    assert all(p.startswith(".hagent/") for p in paths)
    assert stored == [(1, await rig.repos.brain_head(agent.id))]
    changes = {p for _s, p in await rig.repos.git(agent.id).changes()}
    assert "src/agent/__init__.py" in changes


async def test_the_brain_repository_is_bare_private_and_borrows_main(
    rig: Rig,
) -> None:
    """The brain repository is bare, mode 0700, beside the git directory,
    and names the objects of the agent repository with a relative path."""
    agent = await rig.agent()
    await rig.turn(agent)
    paths = rig.repos.paths(agent.id)
    assert paths.brain_dir == paths.git_dir.parent / "brain"
    assert stat.S_IMODE(paths.brain_dir.stat().st_mode) == 0o700
    assert not (paths.brain_dir / "index").exists()
    alternates = brain_repo.alternates_path(paths.brain_dir).read_text()
    assert alternates == "../../git/objects\n"
    assert not Path(alternates.strip()).is_absolute()
    main_blob = await _main(rig, agent.id, "rev-parse", f"{BRANCH_REF}:AGENTS.md")
    data = await rig.repos.brain_git(agent.id).read_blob(main_blob.strip())
    assert data


async def test_turns_add_no_commit_to_main(rig: Rig) -> None:
    """AC6 (second half): the commit count of ``main`` stays the same for
    five turns; the brain branch gets one commit per turn."""
    agent = await rig.agent()
    before = await _count(rig, agent.id, branch="main")
    for _ in range(5):
        await rig.turn(agent)
    assert await _count(rig, agent.id, branch="main") == before
    assert await _count(rig, agent.id, branch="brain") == 5


async def test_main_gets_no_commit_with_the_author_app(rig: Rig) -> None:
    """AC3: after the layout, ``main`` holds no commit of the author
    ``app``: not for the turns, and not for a commit of the agent that
    carries the brain folder."""
    agent = await rig.agent()
    start = (await _main(rig, agent.id, "rev-parse", BRANCH_REF)).strip()
    for turn in range(4):
        await rig.turn(agent)
        if turn == 1:
            rig.write(agent, "src/agent/__init__.py", "X = 5\n")
            assert (await agent_git.commit(rig.repos, agent, "Change X")).sha
    authors = await _main(
        rig, agent.id, "log", "--format=%an", f"{start}..{BRANCH_REF}"
    )
    assert authors.split() == [agent.id]
    assert await _count(rig, agent.id, branch="brain") == 4


async def test_an_agent_commit_carries_the_brain_folder(rig: Rig) -> None:
    """AC3: a commit of the agent holds its change and the brain folder of
    the tree; the author is the agent."""
    agent = await rig.agent()
    await rig.turn(agent)
    rig.write(agent, "src/agent/__init__.py", "X = 2\n")
    result = await agent_git.commit(rig.repos, agent, "Change X")
    assert result.sha is not None
    assert result.files == 1
    names = await _main(rig, agent.id, "show", "--name-only", "--format=", BRANCH_REF)
    assert "src/agent/__init__.py" in names.split()
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in names.split()
    author = await _main(rig, agent.id, "log", "-1", "--format=%an", BRANCH_REF)
    assert author.strip() == agent.id
    assert await rig.repos.git(agent.id).changes() == []


async def test_an_agent_commit_with_only_brain_changes_makes_no_commit(
    rig: Rig,
) -> None:
    """A commit with no change of the agent makes no commit, also when the
    brain folder changed."""
    agent = await rig.agent()
    await rig.turn(agent)
    head = await _main(rig, agent.id, "rev-parse", BRANCH_REF)
    result = await agent_git.commit(rig.repos, agent, "Nothing")
    assert result.sha is None
    assert await _main(rig, agent.id, "rev-parse", BRANCH_REF) == head


async def test_an_agent_commit_leaves_out_a_brain_above_the_bound(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the app cannot read the brain folder (a bound), the commit holds
    the change of the agent only, and the app records
    ``brain_commit_failed``."""
    agent = await rig.agent()
    await rig.turn(agent)
    monkeypatch.setattr(brain, "MAX_FILES", 1)
    rig.write(agent, "src/agent/__init__.py", "X = 3\n")
    result = await agent_git.commit(rig.repos, agent, "Change X")
    assert result.sha is not None
    names = await _main(rig, agent.id, "show", "--name-only", "--format=", BRANCH_REF)
    assert names.split() == ["src/agent/__init__.py"]
    failed = await _events(rig, agent.id, brain.BRAIN_FAILED)
    assert failed
    assert failed[-1]["detail"]["commit"] == "Change X"


# ------------------------------------------------------------ prune


async def test_the_prune_removes_a_run_that_only_the_brain_branch_holds(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that ``main`` never held leaves the tree when the brain branch
    holds it; git keeps it in an older brain commit."""
    monkeypatch.setattr(conversation_module, "PROTECTED_COMPLETE_RUNS", 1)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    agent = await rig.agent()
    await rig.turn(agent)
    await rig.turn(agent)
    history = rig.tree(agent) / HISTORY
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 2)]
    assert run_id(agent.id, 1) not in await rig.repos.brain_held(agent.id)
    ref = brain_repo.BRAIN_REF
    now = await _brain(rig, agent.id, "ls-tree", "-r", "--name-only", ref)
    assert run_id(agent.id, 1) not in now
    old = await _brain(rig, agent.id, "ls-tree", "-r", "--name-only", f"{ref}~1")
    assert run_id(agent.id, 1) in old


async def test_a_run_that_neither_branch_holds_stays(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that the brain commit lacks (the commit failed) stays in the
    tree. The next commit takes it, and then the prune removes it."""
    monkeypatch.setattr(conversation_module, "PROTECTED_COMPLETE_RUNS", 1)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    agent = await rig.agent()
    real = rig.repos.commit_brain

    async def broken(*_args: Any, **_kwargs: Any) -> str | None:
        raise brain.BrainError("refused")

    monkeypatch.setattr(rig.repos, "commit_brain", broken)
    await rig.turn(agent)
    await rig.turn(agent)
    history = rig.tree(agent) / HISTORY
    assert {p.name for p in history.iterdir()} == {
        run_id(agent.id, 1),
        run_id(agent.id, 2),
    }
    monkeypatch.setattr(rig.repos, "commit_brain", real)
    await rig.turn(agent)
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 3)]
    log = await _brain(
        rig, agent.id, "log", "--name-only", "--format=", brain_repo.BRAIN_REF
    )
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in log.split()


# ------------------------------------------------------------ upgrade


async def test_the_first_brain_commit_starts_from_the_brain_of_main(
    rig: Rig,
) -> None:
    """Upgrade: an agent of an earlier version has its brain on ``main``.
    The first brain commit holds it and stores no copy of its blobs; the
    app brain commits on ``main`` stay."""
    agent = await rig.agent()
    tree = rig.tree(agent)
    await rig.repos.ensure_brain(agent.id)
    (tree / brain.CHAT_FILE).write_text('{"old": 1}\n')
    git = rig.repos.git(agent.id)
    async with rig.repos.lock(agent.id):
        old = await git.commit_files(
            APP, "Conversation turn 0", {brain.CHAT_FILE: b'{"old": 1}\n'}
        )
    assert old is not None
    chat = (await _main(rig, agent.id, "rev-parse", f"{old}:{brain.CHAT_FILE}")).strip()
    sha = await rig.repos.commit_brain(agent.id, "Move the brain")
    assert sha is not None
    held = await _brain(rig, agent.id, "rev-parse", f"{sha}:{brain.CHAT_FILE}")
    assert held.strip() == chat
    brain_dir = rig.repos.paths(agent.id).brain_dir
    assert not _loose(brain_dir, chat).exists()
    assert await _main(rig, agent.id, "rev-parse", BRANCH_REF) == old + "\n"
    parents = await _brain(rig, agent.id, "rev-list", "--parents", "-1", sha)
    assert parents.split() == [sha]


async def test_a_second_commit_with_no_change_returns_none(rig: Rig) -> None:
    agent = await rig.agent()
    await rig.turn(agent)
    assert await rig.repos.commit_brain(agent.id, "again") is None


# ------------------------------------------------------------ maintenance


async def test_the_brain_repack_leaves_out_the_objects_of_main(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repack of the brain repository runs after the commit bound and
    packs no object of the agent repository (``-l``)."""
    monkeypatch.setattr(service_module, "REPACK_COMMITS", 2)
    agent = await rig.agent()
    await rig.turn(agent)
    now = datetime.now(UTC).replace(hour=12)
    assert await rig.repos.maintain_brain(agent.id, now, quiet=False) is None
    await rig.turn(agent)
    record = await rig.repos.maintain_brain(agent.id, now, quiet=False)
    assert record is not None
    assert record.error is None
    brain_dir = rig.repos.paths(agent.id).brain_dir
    packs = list((brain_dir / "objects" / "pack").glob("*.idx"))
    assert len(packs) == 1
    main_blob = (
        await _main(rig, agent.id, "rev-parse", f"{BRANCH_REF}:AGENTS.md")
    ).strip()
    pack_ids = _pack_ids(packs[0])
    assert main_blob not in pack_ids
    head = await rig.repos.brain_head(agent.id)
    assert head is not None
    assert head in pack_ids
    assert (brain_dir / brain_repo.REPACK_FILE).is_file()
    # The record counts: no new commit, no repack.
    assert await rig.repos.maintain_brain(agent.id, now, quiet=False) is None


def _pack_ids(idx: Path) -> set[str]:
    """The object IDs of the pack index ``idx`` (``verify-pack`` is not an
    allowed command; read the version 2 index format)."""
    data = idx.read_bytes()
    assert data[:4] == b"\xfftOc"
    count = int.from_bytes(data[8 + 255 * 4 : 8 + 256 * 4], "big")
    start = 8 + 256 * 4
    return {data[start + 20 * i : start + 20 * (i + 1)].hex() for i in range(count)}


async def test_the_squash_keeps_the_tree_and_drops_old_runs(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Above the byte bound, the maintenance pass replaces the brain
    branch with one commit of its last tree, removes the objects of the old
    commits, records ``brain_squashed``, and leaves ``main`` alone."""
    monkeypatch.setattr(conversation_module, "PROTECTED_COMPLETE_RUNS", 1)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    agent = await rig.agent()
    main_before = await _main(rig, agent.id, "rev-parse", BRANCH_REF)
    for _ in range(3):
        await rig.turn(agent)
    ref = brain_repo.BRAIN_REF
    old_run = f"{HISTORY}/{run_id(agent.id, 1)}/run.json"
    log = await _brain(rig, agent.id, "log", "--name-only", "--format=", ref)
    assert old_run in log.split()
    old_blob = (await _brain(rig, agent.id, "rev-parse", f"{ref}~2:{old_run}")).strip()
    tree_before = await _brain(rig, agent.id, "rev-parse", f"{ref}^{{tree}}")
    now = datetime.now(UTC).replace(hour=12)
    record = await rig.repos.maintain_brain(agent.id, now, quiet=False)
    assert record is not None
    assert await _count(rig, agent.id, branch="brain") == 1
    assert await _brain(rig, agent.id, "rev-parse", f"{ref}^{{tree}}") == tree_before
    assert await rig.repos.brain_git(agent.id).read_blob(old_blob) is None
    assert await _main(rig, agent.id, "rev-parse", BRANCH_REF) == main_before
    squashed = await _events(rig, agent.id, brain_repo.BRAIN_SQUASHED)
    assert len(squashed) == 1
    assert squashed[0]["detail"]["commits"] == 3
    assert squashed[0]["detail"]["limit_bytes"] == 1
    assert "limit_commits" not in squashed[0]["detail"]
    state = brain_repo.read_squash(rig.repos.paths(agent.id).brain_dir)
    assert state == brain_repo.SquashState()
    # A turn after the squash commits on top of the new root.
    await rig.turn(agent)
    assert await _count(rig, agent.id, branch="brain") == 2


async def test_no_commit_count_starts_a_squash(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-228 AC2: below the byte bound, many brain commits only repack.
    The history stays whole."""
    monkeypatch.setattr(service_module, "REPACK_COMMITS", 2)
    agent = await rig.agent()
    for _ in range(4):
        await rig.turn(agent)
    now = datetime.now(UTC).replace(hour=12)
    record = await rig.repos.maintain_brain(agent.id, now, quiet=False)
    assert record is not None
    assert record.error is None
    assert await _count(rig, agent.id, branch="brain") == 4
    assert await _events(rig, agent.id, brain_repo.BRAIN_SQUASHED) == []
    assert not brain_repo.squash_due(brain_repo.SQUASH_BYTES)
    assert not hasattr(brain_repo, "SQUASH_COMMITS")


async def test_a_failed_squash_backs_off(  # noqa: PLR0915 - one story of passes
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-228 AC1: a squash whose repack fails records no
    ``brain_squashed`` event, stores the failure in the squash state, and
    the next passes do not squash until the retry time. The wait doubles.
    A later try never squashes again, also after new turns (review I4): it
    only repeats the repack, with the squash time limit, and the event
    gives the commit count of the first squash."""
    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    agent = await rig.agent()
    for _ in range(3):
        await rig.turn(agent)
    real_repack = Git.repack
    real_squash = Git.squash
    calls: list[tuple[str, float]] = []
    fail = [True]

    async def repack(self: Git, seconds: float = 120.0, **kwargs: Any) -> None:
        calls.append(("repack", seconds))
        if fail[0] and kwargs.get("drop_unreachable"):
            msg = "git repack took longer than 600 seconds"
            raise GitError(msg, "git_timeout")
        await real_repack(self, seconds, **kwargs)

    async def squash(self: Git, *args: Any) -> str | None:
        calls.append(("squash", 0.0))
        return await real_squash(self, *args)

    monkeypatch.setattr(Git, "repack", repack)
    monkeypatch.setattr(Git, "squash", squash)
    brain_dir = rig.repos.paths(agent.id).brain_dir
    now = datetime.now(UTC).replace(hour=12)

    with pytest.raises(GitError):
        await rig.repos.maintain_brain(agent.id, now, quiet=False)
    assert calls == [("squash", 0.0), ("repack", brain_repo.SQUASH_SECONDS)]
    assert await _events(rig, agent.id, brain_repo.BRAIN_SQUASHED) == []
    state = brain_repo.read_squash(brain_dir)
    assert state.failures == 1
    assert state.pending == 3
    assert state.retry_at == (now + brain_repo.SQUASH_RETRY_FIRST).isoformat()
    assert "600 seconds" in (state.error or "")

    # A pass before the retry time does not squash.
    calls.clear()
    soon = now + timedelta(minutes=30)
    assert await rig.repos.maintain_brain(agent.id, soon, quiet=False) is None
    assert calls == []

    # Turns during the back-off add brain commits.
    await rig.turn(agent)
    await rig.turn(agent)
    assert await _count(rig, agent.id, branch="brain") == 3

    # At the retry time only the repack runs: no second squash. It fails
    # again: the wait doubles.
    later = now + brain_repo.SQUASH_RETRY_FIRST
    with pytest.raises(GitError):
        await rig.repos.maintain_brain(agent.id, later, quiet=False)
    assert calls == [("repack", brain_repo.SQUASH_SECONDS)]
    state = brain_repo.read_squash(brain_dir)
    assert state.failures == 2
    assert state.retry_at == (later + 2 * brain_repo.SQUASH_RETRY_FIRST).isoformat()

    # The back-off is in the brain repository: it survives a restart. A
    # repack that works ends it, and records one event.
    calls.clear()
    fail[0] = False
    last = later + 2 * brain_repo.SQUASH_RETRY_FIRST
    record = await rig.repos.maintain_brain(agent.id, last, quiet=False)
    assert record is not None
    assert record.error is None
    assert calls == [("repack", brain_repo.SQUASH_SECONDS)]
    assert brain_repo.read_squash(brain_dir) == brain_repo.SquashState()
    squashed = await _events(rig, agent.id, brain_repo.BRAIN_SQUASHED)
    assert len(squashed) == 1
    assert squashed[0]["detail"]["commits"] == 3
    # The commits of the back-off time stay.
    assert await _count(rig, agent.id, branch="brain") == 3


def test_the_squash_wait_stops_at_the_longest_wait() -> None:
    state = brain_repo.SquashState()
    now = datetime(2026, 12, 12, tzinfo=UTC)
    for _ in range(20):
        state = state.failed(now, "x")
    assert state.retry_at == (now + brain_repo.SQUASH_RETRY_MAX).isoformat()
    assert state.waits(now)
    assert not state.waits(now + brain_repo.SQUASH_RETRY_MAX)


def test_the_remote_branch_comes_from_the_root_commit() -> None:
    root, head = "a" * 40, "b" * 40
    assert brain_repo.remote_ref(root) == f"refs/heads/brain-{'a' * 12}"
    assert brain_repo.remote_ref(root, head) == (
        f"refs/heads/brain-{'a' * 12}-{'b' * 12}"
    )


async def test_an_os_error_after_the_squash_backs_off_and_never_squashes_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review I1: the state write after ``update-ref`` fails (a full disk).
    The pass stores the back-off (best effort) and raises. The branch has
    moved; the remote name comes from its new root, not from the state."""
    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    agent = await rig.agent()
    for _ in range(3):
        await rig.turn(agent)
    real = brain_repo.store_squash
    failed = [True]

    def store(brain_dir: Path, state: brain_repo.SquashState) -> None:
        if failed[0] and state.pending and not state.failures:
            failed[0] = False
            raise OSError(28, "No space left on device")
        real(brain_dir, state)

    monkeypatch.setattr(brain_repo, "store_squash", store)
    now = datetime.now(UTC).replace(hour=12)
    with pytest.raises(OSError, match="No space"):
        await rig.repos.maintain_brain(agent.id, now, quiet=False)
    assert await _count(rig, agent.id, branch="brain") == 1
    state = brain_repo.read_squash(rig.repos.paths(agent.id).brain_dir)
    assert state.failures == 1
    assert state.pending == 3
    assert await _events(rig, agent.id, brain_repo.BRAIN_SQUASHED) == []


def test_a_damaged_squash_state_reads_as_the_empty_state(tmp_path: Path) -> None:
    """Review mutation j: a damaged file gives the empty state, no error."""
    for text in ("{", "[1, 2]", '{"pending": "x", "failures": null}'):
        (tmp_path / brain_repo.SQUASH_FILE).write_text(text)
        assert brain_repo.read_squash(tmp_path) == brain_repo.SquashState()
    brain_repo.store_squash(tmp_path, brain_repo.SquashState(pending=2))
    assert brain_repo.read_squash(tmp_path) == brain_repo.SquashState(pending=2)


def test_the_brain_clear_removes_the_temporary_squash_state(tmp_path: Path) -> None:
    """Review mutation i: an interrupted write of the squash state leaves
    ``.hagent-squash.json.tmp``; the clear removes it."""
    temp = tmp_path / f".{brain_repo.SQUASH_FILE}.tmp"
    temp.write_text("{")
    assert brain_repo.find_stale(tmp_path) == [temp]
    assert brain_repo.clear_stale(tmp_path) == [temp.name]
    assert not temp.exists()


def test_the_clear_keeps_a_symbolic_link(tmp_path: Path) -> None:
    """Review mutation c: a symbolic link named ``index.lock`` stays, and
    its target too. Only regular files are removed."""
    target = tmp_path / "target"
    target.write_text("keep")
    (tmp_path / "index.lock").symlink_to(target)
    assert stale.find_stale(tmp_path, stale.AGENT_LOCKS) == []
    assert stale.clear_stale(tmp_path, stale.AGENT_LOCKS) == []
    assert (tmp_path / "index.lock").is_symlink()
    assert target.read_text() == "keep"


def test_the_backup_pause_outlasts_a_squash() -> None:
    """Review mutation f: a backup pause waits longer than the longest git
    write, the repack of a squash."""
    assert control.PAUSE_WAIT_SECONDS > brain_repo.SQUASH_SECONDS
    assert control.PAUSE_WAIT_SECONDS > REPACK_SECONDS


async def test_a_stale_main_lock_does_not_block_the_next_agent_commit(
    rig: Rig,
) -> None:
    """TASK-227: a crash during ``update-ref`` of ``main`` leaves
    ``refs/heads/main.lock``. The next commit of the agent removes it under
    the repository lock and commits. A file that git does not make
    stays."""
    agent = await rig.agent()
    git_dir = rig.repos.paths(agent.id).git_dir
    lock = git_dir / f"{BRANCH_REF}.lock"
    lock.write_text("0" * 40 + "\n")
    (git_dir / "index.lock").write_text("")
    other = git_dir / "refs" / "heads" / "other.lock"
    other.write_text("")
    rig.write(agent, "src/agent/__init__.py", "X = 9\n")
    result = await agent_git.commit(rig.repos, agent, "Change X")
    assert result.sha is not None
    assert (await _main(rig, agent.id, "rev-parse", BRANCH_REF)).strip() == result.sha
    assert not lock.exists()
    assert not (git_dir / "index.lock").exists()
    assert other.exists()


async def test_the_git_size_counts_the_brain_repository(rig: Rig) -> None:
    agent = await rig.agent()
    before = await rig.repos.git_size(agent.id)
    await rig.turn(agent)
    paths = rig.repos.paths(agent.id)
    brain_bytes = service_module.git_size(paths.brain_dir)
    assert brain_bytes > 0
    after = await rig.repos.git_size(agent.id)
    assert after == service_module.git_size(paths.git_dir) + brain_bytes
    assert after > before


# ------------------------------------------------------------ crash


async def test_a_failed_brain_ref_update_leaves_a_usable_state(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash between ``commit-tree`` and ``update-ref`` of the brain
    branch: the turn stays ok, ``main`` and the brain branch do not move,
    ``history_commit`` is ``None``, and the run that the branch lacks stays
    in the tree. The next turn commits it, and only then can the prune
    remove it."""
    monkeypatch.setattr(conversation_module, "PROTECTED_COMPLETE_RUNS", 1)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    stored: list[tuple[int, str | None]] = []
    monkeypatch.setattr(
        turn_rows,
        "set_history_commit",
        lambda _c, turn_id, commit: stored.append((turn_id, commit)),
    )
    agent = await rig.agent()
    await rig.turn(agent)
    main_head = await _main(rig, agent.id, "rev-parse", BRANCH_REF)
    brain_head = await rig.repos.brain_head(agent.id)
    real = Git._internal
    made: list[str] = []

    async def crash(self: Git, *args: str, **kwargs: Any) -> str:
        if self.bare and args[0] == "update-ref":
            raise GitError("killed")
        out = await real(self, *args, **kwargs)
        if self.bare and args[0] == "commit-tree":
            made.append(out)
        return out

    monkeypatch.setattr(Git, "_internal", crash)
    await rig.turn(agent)
    assert made
    assert await rig.repos.brain_head(agent.id) == brain_head
    assert await _main(rig, agent.id, "rev-parse", BRANCH_REF) == main_head
    assert stored[-1] == (2, None)
    history = rig.tree(agent) / HISTORY
    assert run_id(agent.id, 2) in {p.name for p in history.iterdir()}
    assert run_id(agent.id, 2) not in await rig.repos.brain_runs(agent.id)
    brain_dir = rig.repos.paths(agent.id).brain_dir
    fsck = await asyncio.to_thread(
        subprocess.run,
        ["git", f"--git-dir={brain_dir}", "fsck", "--no-dangling"],
        capture_output=True,
        check=False,
    )
    assert fsck.returncode == 0, fsck.stderr

    monkeypatch.setattr(Git, "_internal", real)
    await rig.turn(agent)
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 3)]
    log = await _brain(
        rig, agent.id, "log", "--name-only", "--format=", brain_repo.BRAIN_REF
    )
    assert f"{HISTORY}/{run_id(agent.id, 2)}/run.json" in log.split()
    assert stored[-1] == (3, await rig.repos.brain_head(agent.id))


async def test_stale_lock_and_temporary_files_do_not_block_the_next_commit(
    rig: Rig,
) -> None:
    """A crash during ``update-ref`` or during the tree build leaves a lock
    file of git and a temporary index. Only the app writes the brain
    repository, so the next commit removes them and commits."""
    agent = await rig.agent()
    await rig.turn(agent)
    brain_dir = rig.repos.paths(agent.id).brain_dir
    head = await rig.repos.brain_head(agent.id)
    stale = [
        brain_dir / "refs" / "heads" / "brain.lock",
        brain_dir / "HEAD.lock",
        brain_dir / "index.hagent-0123456789abcdef",
    ]
    for path in stale:
        path.write_text("stale\n")
    await rig.turn(agent)
    assert not any(path.exists() for path in stale)
    new = await rig.repos.brain_head(agent.id)
    assert new is not None
    assert new != head
    parent = await _brain(rig, agent.id, "rev-parse", f"{brain_repo.BRAIN_REF}~1")
    assert parent.strip() == head


@pytest.mark.parametrize("part", ["HEAD", "config"])
async def test_an_incomplete_brain_repository_is_completed(rig: Rig, part: str) -> None:
    """A crash of ``git init`` leaves a repository without ``HEAD`` or
    ``config``. The next commit runs ``git init`` again: the repository
    keeps its objects and the brain branch, and the commit continues it."""
    agent = await rig.agent()
    await rig.turn(agent)
    brain_dir = rig.repos.paths(agent.id).brain_dir
    head = await rig.repos.brain_head(agent.id)
    (brain_dir / part).unlink()
    await rig.turn(agent)
    assert (brain_dir / "HEAD").read_text() == f"ref: {brain_repo.BRAIN_REF}\n"
    parent = await _brain(rig, agent.id, "rev-parse", f"{brain_repo.BRAIN_REF}~1")
    assert parent.strip() == head
    assert await _count(rig, agent.id, branch="brain") == 2
