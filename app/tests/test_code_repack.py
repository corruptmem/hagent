"""The repack and the git size of agent repositories (TASK-66.20).

The tests run the settings, agents and repos components through the HTTP
server, with a real git command. They cover design-code-first 5.3:

- A repack keeps each object: each reachable object, and each object that
  no ref names. All loose objects go into one pack.
- The repack runs with the hardened options, as an internal step only, and
  under the repository lock.
- A repository is due after ``REPACK_COMMITS`` new commits, or once a day at
  the quiet hour.
- A repack that the time limit stops loses no object.
- A failed repack is logged, and the maintenance pass and the timer go on.
- The storage route shows the git size and the warning above the setting
  ``repo_git_warning_mb``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import stat
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.repos import service as repo_service
from hagent_app.repos.component import REPACK_HOUR, ReposComponent
from hagent_app.repos.git import (
    APP,
    REPACK_ARGS,
    REPACK_CONFIG,
    Git,
    GitError,
    hardened_options,
)
from hagent_app.repos.service import RepoService
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.jump_clock import jump_clock
from helpers.wait import WAIT_SECONDS, polls, wait_until

GIT = shutil.which("git") or "git"
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


class Clock:
    """A local clock that the tests move."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 29, REPACK_HOUR, 10, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    repos: ReposComponent
    clock: Clock

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def settings(self, **values: Any) -> None:
        status, data = await self.call("PATCH", "/api/settings", values)
        assert status == 200, data

    async def create(self, name: str = "Heating") -> str:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(kind="code", name=name)}
        )
        assert status == 201, data
        await self.repos.idle()
        return str(data["id"])

    def git(self, agent_id: str) -> Git:
        return self.service.git(agent_id)


@pytest.fixture
async def rig(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Rig]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    clock = Clock()
    repos = ReposComponent(
        http.events,
        git_warning_mb=settings.harness("code").repo_git_warning_mb,
        clock=clock,
    )
    http.add_routes(repos.routes())
    app = App(config, [settings, agents, repos, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            rig = Rig(session, f"http://127.0.0.1:{http.port}", ctx, repos, clock)
            yield rig
    finally:
        await app.stop()


def _raw(git: Git, *args: str) -> str:
    """Run plain git on the git directory (test only)."""
    out = subprocess.run(  # noqa: S603 - fixed git command of the test
        [GIT, f"--git-dir={git.git_dir}", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout


def _all_objects(git: Git) -> set[str]:
    out = _raw(git, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    return set(out.split())


def _reachable(git: Git) -> set[str]:
    out = _raw(git, "rev-list", "--objects", "--all")
    return {line.split(" ", 1)[0] for line in out.splitlines() if line}


def _counts(git: Git) -> dict[str, int]:
    out = _raw(git, "count-objects", "-v")
    pairs = (line.split(": ", 1) for line in out.splitlines())
    return {k: int(v) for k, v in pairs if v.isdigit()}


async def _commits(git: Git, count: int, start: int = 0) -> None:
    for n in range(start, start + count):
        await git.commit_files(
            APP,
            f"Conversation turn {n}",
            {f".hagent/history/run-{n:04d}/run.json": f'{{"turn": {n}}}\n'.encode()},
        )


# ------------------------------------------------------------- objects


async def test_repack_keeps_each_object_and_packs_the_loose_ones(rig: Rig) -> None:
    agent_id = await rig.create()
    git = rig.git(agent_id)
    await _commits(git, 20)
    # A vetted snapshot of git.diff: a tree and a blob that no ref names.
    loose_tree = await git.tree_with({"workspace/notes.txt": b"not committed\n"})
    blob = _raw(git, "rev-parse", f"{loose_tree}:workspace/notes.txt").strip()
    reachable = _reachable(git)
    every = _all_objects(git)
    assert blob in every
    assert blob not in reachable
    assert _counts(git)["count"] > 0

    record = await rig.service.repack(agent_id)

    assert record is not None
    assert record.error is None
    assert record.head == await git.head()
    assert _reachable(git) == reachable
    assert _all_objects(git) >= every
    assert blob in _all_objects(git)
    counts = _counts(git)
    assert counts["count"] == 0
    assert counts["packs"] == 1
    _raw(git, "fsck", "--full", "--no-dangling")
    # A second repack also keeps each object.
    await _commits(git, 3, start=20)
    every = _all_objects(git)
    await rig.service.repack(agent_id)
    assert _all_objects(git) >= every
    assert _counts(git)["packs"] == 1


async def test_stopped_repack_loses_no_object(rig: Rig) -> None:
    """A real repack that the time limit stops keeps each object, and the
    next repack removes its temporary files (design-code-first 5.3)."""
    agent_id = await rig.create()
    git = rig.git(agent_id)
    for n in range(6):
        files = {f"workspace/data-{n}-{k:03d}.bin": os.urandom(4096) for k in range(50)}
        await git.commit_files(APP, f"Data {n}", files)
    loose_tree = await git.tree_with({"workspace/notes.txt": os.urandom(512)})
    blob = _raw(git, "rev-parse", f"{loose_tree}:workspace/notes.txt").strip()
    reachable = _reachable(git)
    every = _all_objects(git)
    assert blob in every

    stopped = 0
    for seconds in (0.02, 0.05, 0.1, 0.2, 0.02, 0.05):
        try:
            await git.repack(seconds=seconds)
        except GitError as err:
            assert err.code == "git_timeout"
            stopped += 1
        assert _all_objects(git) >= every
        _raw(git, "fsck", "--full", "--no-dangling")
    if stopped == 0:
        pytest.skip("each repack ended before the time limit")

    await git.repack()

    assert _reachable(git) == reachable
    assert _all_objects(git) >= every
    assert blob in _all_objects(git)
    _raw(git, "fsck", "--full", "--no-dangling")
    counts = _counts(git)
    assert counts["count"] == 0
    assert counts["packs"] == 1
    pack = git.git_dir / "objects" / "pack"
    assert not [p for p in pack.iterdir() if p.name.startswith(("tmp_", ".tmp-"))]


async def test_repack_runs_with_the_hardened_options(tmp_path: Path) -> None:
    calls = tmp_path / "argv"
    fake = tmp_path / "fake-git"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {calls}\n')
    fake.chmod(0o700)
    git_dir = tmp_path / "git"
    (git_dir / "objects" / "pack").mkdir(parents=True)
    tree = tmp_path / "tree"
    home = tmp_path / "home"
    tree.mkdir()
    home.mkdir()
    # A temporary pack of a stopped repack.
    stale = git_dir / "objects" / "pack" / "tmp_pack_abc"
    stale.write_bytes(b"x")
    git = Git(git_dir, tree, home, git=str(fake))

    await git.repack()

    argv = calls.read_text().splitlines()
    assert argv[-len(REPACK_ARGS) :] == list(REPACK_ARGS)
    for option in (*hardened_options(tree), *REPACK_CONFIG):
        assert option in argv
    assert "pack.deltaCacheSize=32m" in argv
    assert "gc.auto=0" in argv
    assert f"--git-dir={git_dir}" in argv
    assert not stale.exists()


async def test_no_tool_can_run_repack(rig: Rig) -> None:
    agent_id = await rig.create()
    with pytest.raises(GitError) as info:
        await rig.git(agent_id).run("repack", "-a", "-d")
    assert info.value.code == "git_refused"


async def test_the_agent_repository_never_drops_an_object(rig: Rig) -> None:
    """The brain repository reads the objects of the agent repository
    through its alternates (TASK-200): the runner of the agent repository
    refuses each step that drops objects."""
    agent_id = await rig.create()
    git = rig.git(agent_id)
    with pytest.raises(GitError) as info:
        await git.repack(drop_unreachable=True)
    assert info.value.code == "git_refused"
    with pytest.raises(GitError) as info:
        await git._internal("prune", "--expire=now")
    assert info.value.code == "git_refused"


async def test_repack_time_limit_kills_the_whole_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child"
    fake = tmp_path / "fake-git"
    fake.write_text(f"#!/bin/sh\nsleep 3600 &\necho $! > {pid_file}\nwait\n")
    fake.chmod(0o700)
    for name in ("git", "tree", "home"):
        (tmp_path / name).mkdir()
    git = Git(tmp_path / "git", tmp_path / "tree", tmp_path / "home", git=str(fake))

    repack = asyncio.create_task(git.repack(seconds=600))
    await wait_until(lambda: pid_file.exists() and pid_file.read_text().endswith("\n"))
    with jump_clock(monkeypatch), pytest.raises(GitError) as info:
        await repack

    assert info.value.code == "git_timeout"
    child = int(pid_file.read_text())
    for _ in polls():
        if not _alive(child):
            break
        await asyncio.sleep(0.05)
    assert not _alive(child)


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


# ------------------------------------------------------------- lock


async def test_repack_waits_for_the_repository_lock(rig: Rig) -> None:
    agent_id = await rig.create()
    service = rig.service
    git_dir = service.paths(agent_id).git_dir
    async with service.lock(agent_id):
        task = asyncio.create_task(service.repack(agent_id))
        await asyncio.sleep(0.3)
        assert not task.done()
        assert not (git_dir / repo_service.REPACK_FILE).exists()
    record = await task
    assert record is not None
    assert (git_dir / repo_service.REPACK_FILE).exists()


async def test_pass_skips_a_busy_repository(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    agent_id = await rig.create()
    caplog.set_level(logging.INFO, "hagent_app.repos.component")
    async with rig.service.lock(agent_id):
        assert await rig.repos.maintain() == []
    assert "the repack waits" in caplog.text
    assert await rig.service.repack_record(agent_id) is None
    assert await rig.repos.maintain() == [agent_id]


# ------------------------------------------------------------- when


async def test_due_once_a_day_at_the_quiet_hour(rig: Rig) -> None:
    agent_id = await rig.create()
    service = rig.service
    now = rig.clock.now
    assert not await service.repack_due(agent_id, now, quiet=False)
    assert await service.repack_due(agent_id, now, quiet=True)
    await service.repack(agent_id)
    assert not await service.repack_due(agent_id, now, quiet=True)
    later = datetime.now(UTC) + timedelta(hours=21)
    assert not await service.repack_due(agent_id, later, quiet=False)
    assert await service.repack_due(agent_id, later, quiet=True)


async def test_due_after_the_commit_count(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The rule is the same for each count. 100 commits cost 5 s.
    monkeypatch.setattr(repo_service, "REPACK_COMMITS", 8)
    agent_id = await rig.create()
    service = rig.service
    now = datetime.now(UTC)
    git = rig.git(agent_id)
    # Before the first repack, each commit of main counts.
    await _commits(git, repo_service.REPACK_COMMITS)
    assert await service.repack_due(agent_id, now, quiet=False)
    await service.repack(agent_id)
    await _commits(git, repo_service.REPACK_COMMITS - 1, start=1000)
    assert not await service.repack_due(agent_id, now, quiet=False)
    await _commits(git, 1, start=2000)
    assert await service.repack_due(agent_id, now, quiet=False)


async def test_pass_outside_the_quiet_hour_repacks_nothing_new(rig: Rig) -> None:
    agent_id = await rig.create()
    rig.clock.now = rig.clock.now.replace(hour=(REPACK_HOUR + 1) % 24)
    assert await rig.repos.maintain() == []
    assert await rig.service.repack_record(agent_id) is None


# ------------------------------------------------------------- failures


async def test_failed_repack_is_logged_and_the_pass_goes_on(
    rig: Rig, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await rig.create()
    second = await rig.create("Lights")
    bad = rig.service.paths(first).git_dir
    real = Git.repack

    async def repack(self: Git, seconds: float = 120.0) -> None:
        if self.git_dir == bad:
            msg = "git repack failed: disk full"
            raise GitError(msg)
        await real(self, seconds)

    monkeypatch.setattr(Git, "repack", repack)

    done = await rig.repos.maintain()

    assert done == [second]
    assert f"code agent {first}: the repack of the git directory failed" in (
        caplog.text
    )
    record = await rig.service.repack_record(first)
    assert record is not None
    assert record.error is not None
    assert "disk full" in record.error
    assert record.after_bytes is None
    # The failed repack waits for the next day.
    assert not await rig.service.repack_due(first, rig.clock.now, quiet=True)


async def test_timer_goes_on_after_a_failed_pass(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = 0
    second = asyncio.Event()

    async def maintain() -> list[str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            msg = "boom"
            raise RuntimeError(msg)
        second.set()
        return []

    monkeypatch.setattr(rig.repos, "maintain", maintain)
    rig.repos.tick_seconds = 0.01
    # Start a timer with the short tick; the stop of the app cancels it.
    await rig.repos.stop_timer()
    rig.repos.start_timer()
    await asyncio.wait_for(second.wait(), WAIT_SECONDS)
    assert "the maintenance pass of the repositories failed" in caplog.text


# ------------------------------------------------------------- size


async def test_storage_route_shows_the_size_and_the_warning(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    agent_id = await rig.create()
    status, data = await rig.call("GET", f"/api/agents/{agent_id}/code/storage")
    assert status == 200, data
    assert data["git_bytes"] > 0
    assert data["warning_bytes"] == 8192 * 1024 * 1024
    assert data["warning"] is False
    assert data["repack"] is None

    # 2 MiB of random bytes do not compress.
    git = rig.git(agent_id)
    await git.commit_files(APP, "Big", {".hagent/big.bin": os.urandom(2 << 20)})
    await rig.settings(**{"code.repo_git_warning_mb": 1})
    status, data = await rig.call("GET", f"/api/agents/{agent_id}/code/storage")
    assert status == 200, data
    assert data["warning_bytes"] == 1024 * 1024
    assert data["warning"] is True

    caplog.set_level(logging.WARNING, "hagent_app.repos.component")
    assert await rig.repos.maintain() == [agent_id]
    assert "above the warning limit of 1 MiB" in caplog.text
    status, data = await rig.call("GET", f"/api/agents/{agent_id}/code/storage")
    assert data["repack"]["error"] is None
    assert data["repack"]["after_bytes"] is not None


async def test_the_size_warning_reports_each_change(rig: Rig) -> None:
    """TASK-66.21: ``measure`` keeps the git size warning of each code agent
    for the link snapshot, and reports each change: above the limit, and
    back at or below it after a higher limit."""
    # The measure at start runs in the timer task: stop it, so that only
    # the calls of the test measure.
    await rig.repos.stop_timer()
    agent_id = await rig.create()
    changes: list[str] = []
    rig.repos.on_size_change = changes.append
    assert rig.repos.size_warning("no-such-agent") == "unknown"
    await rig.repos.measure()
    assert rig.repos.size_warning(agent_id) is None
    assert changes == [agent_id]
    await rig.repos.measure()
    assert changes == [agent_id]
    git = rig.git(agent_id)
    await git.commit_files(APP, "Big", {".hagent/big.bin": os.urandom(2 << 20)})
    await rig.settings(**{"code.repo_git_warning_mb": 1})
    await rig.repos.measure()
    warning = rig.repos.size_warning(agent_id)
    assert isinstance(warning, dict)
    assert warning["warning_mb"] == 1
    assert warning["git_mb"] >= 2
    assert changes == [agent_id, agent_id]
    await rig.settings(**{"code.repo_git_warning_mb": 100})
    await rig.repos.maintain()
    assert rig.repos.size_warning(agent_id) is None
    assert changes == [agent_id, agent_id, agent_id]


async def test_git_size_counts_regular_files_only(tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(b"x" * 10)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b").write_bytes(b"y" * 5)
    (tmp_path / "link").symlink_to("/etc/passwd")
    os.mkfifo(tmp_path / "fifo")
    assert stat.S_ISFIFO((tmp_path / "fifo").lstat().st_mode)
    assert repo_service.git_size(tmp_path) == 15
