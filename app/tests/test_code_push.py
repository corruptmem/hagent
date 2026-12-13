"""The push of an agent repository to its remote (TASK-66.11).

The tests run the settings, agents and repos components with a real git
command. A local bare repository is the remote: the test transport allows
the ``file`` protocol, which the app refuses. The hosts in the URLs are
``example.invalid``.

- No remote (the default): a commit starts no push, no remote step runs and
  no state file is written.
- After a commit, the app pushes ``main``. A nudge during a push runs one
  more push.
- The secret never enters the tree, the git directory, the command line,
  the state or the logs. The credential folder goes after each step.
- A public remote needs ``allow_public``. The daily check warns when the
  result changes.
- A push failure does not block a commit. The app keeps the error and tries
  again after a delay that doubles; a nudge before the retry time waits.
- No tool can run ``push`` or ``ls-remote``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import socket
import stat
import subprocess
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from hagent_app.agents import AgentsComponent
from hagent_app.app import App
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.repos import brain, brain_repo
from hagent_app.repos import push as push_module
from hagent_app.repos.component import ReposComponent
from hagent_app.repos.git import APP, Git, GitError
from hagent_app.repos.push import (
    NO_SECRET,
    PUBLIC_CHECK_FAILED,
    PUBLIC_REMOTE,
    PushOptions,
    RemotePusher,
)
from hagent_app.repos.remote import (
    PUSH_FILE,
    PushSecret,
    RemoteConfig,
    RemoteUrlError,
    anonymous_url,
    check_url,
    credential,
    redact,
    store_state,
)
from hagent_app.repos.service import RepoService
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.wait import wait_until

GIT = shutil.which("git") or "git"
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

TOKEN = "github_pat_Tok3nValue0123456789abcdef"
# A key in the shape of an SSH key file, with a neutral header.
KEY = (
    "-----BEGIN TEST KEY-----\nb3BlbnNzaC1rZXktdjEAAAAAkeyline\n-----END TEST KEY-----"
)
# The test transport: a local bare repository, never retried for long.
LOCAL = PushOptions(protocols=("file",), base_delay=60.0, max_delay=240.0)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Sources:
    """The remote and the secret of each agent."""

    remotes: dict[str, RemoteConfig] = field(default_factory=dict)
    secrets: dict[str, PushSecret] = field(default_factory=dict)

    def remote(self, agent_id: str) -> RemoteConfig | None:
        return self.remotes.get(agent_id)

    def secret(self, agent_id: str) -> PushSecret | None:
        return self.secrets.get(agent_id)


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    repos: ReposComponent
    tmp: Path
    sources: Sources
    clock: Clock

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def create(self) -> str:
        async with self.session.post(
            self.base + "/api/agents",
            json={"definition": definition(kind="code", name="Heating")},
        ) as resp:
            data = await resp.json()
            assert resp.status == 201, data
        await self.repos.idle()
        return str(data["id"])

    def pusher(self, options: PushOptions = LOCAL) -> RemotePusher:
        """A pusher with the test clock, bound to the commits."""
        pusher = RemotePusher(
            self.service,
            remote=self.sources.remote,
            secret=self.sources.secret,
            options=options,
            clock=self.clock,
        )
        self.service.on_commit = pusher.nudge
        return pusher

    def bare(self, name: str = "remote.git") -> Path:
        path = self.tmp / name
        subprocess.run(  # noqa: S603 - fixed git command of the test
            [GIT, "init", "--quiet", "--bare", str(path)], check=True
        )
        return path


@pytest.fixture
async def rig(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Rig]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    http.add_routes(repos.routes())
    app = App(config, [settings, agents, repos, http])
    await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Rig(
                session,
                f"http://127.0.0.1:{http.port}",
                repos,
                tmp_path,
                Sources(),
                Clock(),
            )
    finally:
        await app.stop()


def _head_of(bare: Path) -> str | None:
    out = subprocess.run(  # noqa: S603 - fixed git command of the test
        [GIT, f"--git-dir={bare}", "rev-parse", "--verify", "--quiet", "main"],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() or None


def _check_askpass(askpass: Path, tree: Path, env: dict[str, str]) -> None:
    """The askpass program of the app: mode 0700, outside the tree, and it
    answers the token from its environment."""
    assert stat.S_IMODE(askpass.stat().st_mode) == 0o700
    assert not askpass.is_relative_to(tree)
    out = subprocess.run(  # noqa: S603 - the askpass of the app
        [str(askpass), "Password for 'https://example.invalid': "],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip() == TOKEN


def _refs(git_dir: Path) -> list[str]:
    return subprocess.run(  # noqa: S603 - fixed git command of the test
        [GIT, f"--git-dir={git_dir}", "for-each-ref", "--format=%(refname)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()


async def _commit(git: Git, n: int) -> str:
    sha = await git.commit_files(APP, f"Turn {n}", {f"state/{n}.txt": b"x"})
    assert sha is not None
    return sha


def _files(root: Path) -> Iterator[Path]:
    return (p for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def _holders(root: Path, *secrets: str) -> list[Path]:
    """The files under ``root`` that hold a secret or a line of it."""
    parts = {line.strip() for s in secrets for line in s.splitlines() if line.strip()}
    parts -= {
        "-----BEGIN TEST KEY-----",
        "-----END TEST KEY-----",
    }
    return [p for p in _files(root) if any(x.encode() in p.read_bytes() for x in parts)]


# ------------------------------------------------- no remote (the default)


async def test_no_remote_runs_no_remote_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The analogue of AC1 (the setting code_agents is gone, TASK-82.1):
    with no remote, a commit and the maintenance pass run no remote step,
    start no task and write no state."""
    calls: list[str] = []

    async def refuse(self: Git, url: str, **_: Any) -> bool:
        calls.append(url)
        raise AssertionError

    monkeypatch.setattr(Git, "push", refuse)
    monkeypatch.setattr(Git, "ls_remote", refuse)
    agent_id = await rig.create()
    pusher = rig.repos.pusher
    assert pusher is not None
    assert rig.service.on_commit == pusher.nudge
    await _commit(rig.service.git(agent_id), 1)
    await rig.repos.maintain()
    assert pusher._tasks == {}
    await pusher.idle()
    assert calls == []
    assert not (rig.service.paths(agent_id).git_dir / PUSH_FILE).exists()
    async with rig.session.get(
        f"{rig.base}/api/agents/{agent_id}/code/storage"
    ) as resp:
        assert (await resp.json())["push"] is None


async def test_push_off_runs_no_remote_step(rig: Rig) -> None:
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), push=False)
    pusher = rig.pusher()
    await _commit(rig.service.git(agent_id), 1)
    await pusher.idle()
    assert _head_of(bare) is None
    assert await pusher.push(agent_id) is None


# ------------------------------------------------------- the push


async def test_a_commit_pushes_main(rig: Rig) -> None:
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), allow_public=True)
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    git = rig.service.git(agent_id)
    sha = await _commit(git, 1)
    await pusher.idle()
    assert _head_of(bare) == sha
    # Two commits during one push: the pusher pushes again after it.
    await _commit(git, 2)
    last = await _commit(git, 3)
    await pusher.idle()
    assert _head_of(bare) == last
    state = await pusher.state(agent_id)
    assert state is not None
    assert (state.pushed, state.error, state.failures) == (last, None, 0)
    # The local bare repository reads with no credential: it is public.
    assert state.visibility == "public"
    # No remote and no tracking ref in the git directory.
    config = (rig.service.paths(agent_id).git_dir / "config").read_text()
    assert "[remote" not in config
    refs = _refs(git.git_dir)
    assert refs == ["refs/heads/main"]
    async with rig.session.get(
        f"{rig.base}/api/agents/{agent_id}/code/storage"
    ) as resp:
        push = (await resp.json())["push"]
    assert push["pushed"] == last
    assert push["url"] == bare.as_uri()


def _ref_of(bare: Path, ref: str) -> str | None:
    out = subprocess.run(  # noqa: S603 - fixed git command of the test
        [GIT, f"--git-dir={bare}", "rev-parse", "--verify", "--quiet", ref],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() or None


async def _brain_commit(rig: Rig, agent_id: str, n: int) -> str:
    await rig.service.ensure_brain(agent_id)
    tree = rig.service.paths(agent_id).tree
    (tree / brain.BRAIN_DIR / f"note-{n}.md").write_text(f"note {n}\n")
    sha = await rig.service.commit_brain(agent_id, f"Brain {n}")
    assert sha is not None
    return sha


def _brain_name(root: str, head: str | None = None) -> str:
    return brain_repo.remote_ref(root, head)


async def _brain_rig(rig: Rig, *, allow_public: bool = True) -> tuple[str, Path]:
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(
        bare.as_uri(), allow_public=allow_public
    )
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    return agent_id, bare


def _fail_brain_pushes(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    """Each push of the brain repository fails with the token in its text."""
    real = Git.push

    async def fail_brain(self: Git, url: str, **kwargs: Any) -> None:
        if self.bare:
            calls.append(str(kwargs.get("target")))
            msg = f"push of the brain failed with {TOKEN}"
            raise GitError(msg)
        await real(self, url, **kwargs)

    monkeypatch.setattr(Git, "push", fail_brain)


async def test_the_brain_branch_goes_to_the_remote(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-228 AC3: the push of ``main`` also pushes the brain branch, to
    ``brain-<root>``, and the hourly pass pushes a new brain commit when
    ``main`` did not move. After a squash, the brain branch goes to a new
    remote branch (its new root), and the remote keeps the old history. A
    failed brain push is recorded, with no token in the state or the log,
    and changes neither the push of ``main`` nor its retry."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    git = rig.service.git(agent_id)
    first = await _brain_commit(rig, agent_id, 1)
    sha = await _commit(git, 1)
    await pusher.idle()
    assert _head_of(bare) == sha
    assert _ref_of(bare, _brain_name(first)) == first
    state = await pusher.state(agent_id)
    assert state is not None
    assert (state.brain_ref, state.brain_pushed, state.brain_error) == (
        _brain_name(first),
        first,
        None,
    )

    # A brain commit with no commit of main: the hourly pass pushes it.
    second = await _brain_commit(rig, agent_id, 2)
    await pusher.maintain(agent_id)
    await pusher.idle()
    assert _ref_of(bare, _brain_name(first)) == second

    # A squash: the new root goes to its own branch, and the old branch
    # keeps its history.
    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    await rig.service.maintain_brain(agent_id, rig.clock.now, quiet=False)
    root = await rig.service.brain_head(agent_id)
    assert root is not None
    assert root != second
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.brain_error is None
    assert _ref_of(bare, _brain_name(root)) == root
    assert _ref_of(bare, _brain_name(first)) == second
    assert _ref_of(bare, f"{second}~1") == first

    # A failed brain push: main is pushed, the error is kept for the brain
    # branch only, and no retry of main starts.
    caplog.set_level(logging.DEBUG)
    calls: list[str] = []
    _fail_brain_pushes(monkeypatch, calls)
    await _brain_commit(rig, agent_id, 3)
    sha = await _commit(git, 2)
    await pusher.idle()
    assert _head_of(bare) == sha
    state = await pusher.state(agent_id)
    assert state is not None
    assert (state.pushed, state.error, state.failures, state.retry_at) == (
        sha,
        None,
        0,
        None,
    )
    assert state.brain_error is not None
    assert "push of the brain failed" in state.brain_error
    assert TOKEN not in state.brain_error
    assert "push of the brain failed" in caplog.text
    assert TOKEN not in caplog.text
    assert _ref_of(bare, _brain_name(root)) == root


async def test_the_brain_push_sends_the_head_read_under_the_lock(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review M3: the brain push sends the commit that the pass read under
    the repository lock, not the branch at the time of the push. A brain
    commit after the read goes to the remote at the next pass."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    first = await _brain_commit(rig, agent_id, 1)
    real = Git.push
    later: list[str] = []

    async def commit_first(self: Git, url: str, **kwargs: Any) -> None:
        if self.bare and not later:
            later.append(await _brain_commit(rig, agent_id, 2))
        await real(self, url, **kwargs)

    monkeypatch.setattr(Git, "push", commit_first)
    await pusher.maintain(agent_id)
    await pusher.idle()
    assert later
    assert _ref_of(bare, _brain_name(first)) == first
    state = await pusher.state(agent_id)
    assert state is not None
    assert state.brain_pushed == first
    await pusher.maintain(agent_id)
    await pusher.idle()
    assert _ref_of(bare, _brain_name(first)) == later[0]
    state = await pusher.state(agent_id)
    assert state is not None
    assert state.brain_pushed == later[0]


def _hold_brain_pushes(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Each push of the brain repository waits for ``release``. ``started``
    is set when one waits."""
    started = asyncio.Event()
    release = asyncio.Event()
    real = Git.push

    async def held(self: Git, url: str, **kwargs: Any) -> None:
        if self.bare:
            started.set()
            await release.wait()
        await real(self, url, **kwargs)

    monkeypatch.setattr(Git, "push", held)
    return started, release


async def test_the_hourly_pass_does_not_wait_for_a_brain_push(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N1: while a long brain push runs, the hourly pass skips the
    due public check and returns at once. The next pass runs the check."""
    agent_id, _ = await _brain_rig(rig)
    pusher = rig.pusher()
    await _brain_commit(rig, agent_id, 1)
    started, release = _hold_brain_pushes(monkeypatch)
    task = asyncio.create_task(pusher.push(agent_id))
    try:
        async with asyncio.timeout(10):
            await started.wait()
        checked = rig.clock.now
        rig.clock.now = checked + timedelta(days=2)
        async with asyncio.timeout(2):
            await pusher.maintain(agent_id)
        assert not task.done()
    finally:
        release.set()
    async with asyncio.timeout(30):
        await task
        await pusher.idle()
    state = await pusher.state(agent_id)
    assert state is not None
    assert state.checked_at == checked.isoformat()
    async with asyncio.timeout(30):
        await pusher.maintain(agent_id)
        await pusher.idle()
    state = await pusher.state(agent_id)
    assert state is not None
    assert state.checked_at == rig.clock.now.isoformat()


async def test_push_off_clears_the_brain_push_fields(rig: Rig) -> None:
    """Review N2: with push off or no remote, the hourly pass clears the
    brain push fields. The storage route then shows no old brain error."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    await _brain_commit(rig, agent_id, 1)
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.brain_pushed is not None
    git_dir = rig.service.paths(agent_id).git_dir
    url = bare.as_uri()
    for remote in (RemoteConfig(url, push=False), None):
        store_state(git_dir, state.but(brain_error="old error", brain_failures=2))
        if remote is None:
            del rig.sources.remotes[agent_id]
        else:
            rig.sources.remotes[agent_id] = remote
        await pusher.maintain(agent_id)
        cleared = await rig.service.push_state(agent_id)
        assert cleared is not None
        assert (
            cleared.brain_ref,
            cleared.brain_pushed,
            cleared.brain_error,
            cleared.brain_failures,
            cleared.brain_retry_at,
        ) == (None, None, None, 0, None)
        assert cleared.pushed == state.pushed
        async with rig.session.get(
            f"{rig.base}/api/agents/{agent_id}/code/storage"
        ) as resp:
            push = (await resp.json())["push"]
        assert push is not None
        assert push["brain_error"] is None


async def test_the_root_lookup_runs_outside_the_repository_lock(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N3: the root lookup walks the whole brain branch. It runs
    outside the repository lock, so turns do not wait for it."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    first = await _brain_commit(rig, agent_id, 1)
    real = push_module._root
    held: list[bool] = []

    async def spy(git: Git, head: str) -> str | None:
        held.append(rig.service.lock(agent_id).locked())
        return await real(git, head)

    monkeypatch.setattr(push_module, "_root", spy)
    await pusher.push(agent_id)
    assert held == [False]
    assert _ref_of(bare, _brain_name(first)) == first


async def _squash_pass(
    rig: Rig, pusher: RemotePusher, monkeypatch: pytest.MonkeyPatch, agent_id: str
) -> list[dict[str, Any]]:
    """One maintenance pass of the component with ``pusher``. Return the
    ``brain_squashed`` events."""
    monkeypatch.setattr(rig.repos, "_pusher", pusher)
    await rig.repos.maintain()
    await pusher.idle()
    return [
        e
        for e in await rig.service.events(agent_id)
        if e["kind"] == brain_repo.BRAIN_SQUASHED
    ]


async def test_the_squash_waits_for_the_brain_push(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N4: above the bound, the squash waits while a remote with
    push on has not got the brain head. Above the hard cap it squashes
    anyway, and the event has ``unpushed``. With the head on the remote,
    the squash runs at the bound, and the event has no ``unpushed``."""
    agent_id, _ = await _brain_rig(rig)
    pusher = rig.pusher()
    await _brain_commit(rig, agent_id, 1)
    second = await _brain_commit(rig, agent_id, 2)
    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    monkeypatch.setattr(brain_repo, "SQUASH_HARD_BYTES", 1 << 40)
    calls: list[str] = []
    _fail_brain_pushes(monkeypatch, calls)
    assert await pusher.brain_behind(agent_id)
    assert await _squash_pass(rig, pusher, monkeypatch, agent_id) == []
    assert await rig.service.brain_head(agent_id) == second

    # Above the hard cap: the squash runs, and the event says so.
    monkeypatch.setattr(brain_repo, "SQUASH_HARD_BYTES", 1)
    squashed = await _squash_pass(rig, pusher, monkeypatch, agent_id)
    assert [e["detail"]["unpushed"] for e in squashed] == [True]
    root = await rig.service.brain_head(agent_id)
    assert root != second


async def test_the_squash_runs_when_the_remote_has_the_brain_head(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N4: with the brain head on the remote, the squash does not
    wait for the hard cap."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    first = await _brain_commit(rig, agent_id, 1)
    second = await _brain_commit(rig, agent_id, 2)
    await pusher.push(agent_id)
    assert _ref_of(bare, _brain_name(first)) == second
    assert not await pusher.brain_behind(agent_id)
    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    monkeypatch.setattr(brain_repo, "SQUASH_HARD_BYTES", 1 << 40)
    squashed = await _squash_pass(rig, pusher, monkeypatch, agent_id)
    assert [e["detail"]["unpushed"] for e in squashed] == [False]
    assert await rig.service.brain_head(agent_id) != second


async def test_the_brain_push_backs_off(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review I2 and mutation e: a failed brain push waits for its retry
    time (the same doubling as ``main``); a nudge before it tries nothing.
    After it, the push tries again and clears the error, also when the
    remote already holds the head."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    first = await _brain_commit(rig, agent_id, 1)
    calls: list[str] = []
    real = Git.push
    _fail_brain_pushes(monkeypatch, calls)
    state = await pusher.push(agent_id)
    assert state is not None
    assert len(calls) == 1
    assert state.brain_failures == 1
    retry = rig.clock.now + timedelta(seconds=LOCAL.base_delay)
    assert state.brain_retry_at == retry.isoformat()
    assert await pusher.push(agent_id) == state
    assert len(calls) == 1
    rig.clock.now = retry
    state = await pusher.push(agent_id)
    assert state is not None
    assert len(calls) == 2
    assert state.brain_failures == 2
    assert (
        state.brain_retry_at
        == (retry + timedelta(seconds=2 * LOCAL.base_delay)).isoformat()
    )

    monkeypatch.setattr(Git, "push", real)
    rig.clock.now = retry + timedelta(seconds=2 * LOCAL.base_delay)
    state = await pusher.push(agent_id)
    assert state is not None
    assert (state.brain_pushed, state.brain_error, state.brain_failures) == (
        first,
        None,
        0,
    )
    assert state.brain_retry_at is None
    assert _ref_of(bare, _brain_name(first)) == first

    # An error with the head already on the remote: the next push clears
    # it (the remote is up to date).
    git_dir = rig.service.paths(agent_id).git_dir
    store_state(git_dir, state.but(brain_error="old error"))
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.brain_error is None


async def test_a_lost_squash_state_still_starts_a_new_remote_branch(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review I1: the state write after the squash fails (a full disk). The
    remote name comes from the root commit of the branch, so the push of
    the new root still goes to a new branch and works."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    first = await _brain_commit(rig, agent_id, 1)
    await _brain_commit(rig, agent_id, 2)
    assert (await pusher.push(agent_id)) is not None

    def full(*_args: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(brain_repo, "SQUASH_BYTES", 1)
    monkeypatch.setattr(brain_repo, "store_squash", full)
    with pytest.raises(OSError, match="No space"):
        await rig.service.maintain_brain(agent_id, rig.clock.now, quiet=False)
    root = await rig.service.brain_head(agent_id)
    assert root is not None
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.brain_error is None
    assert _ref_of(bare, _brain_name(root)) == root
    assert _ref_of(bare, _brain_name(first)) is not None


async def test_a_restored_brain_goes_to_a_new_remote_branch(rig: Rig) -> None:
    """Review I1: after a restore of an older backup, the brain branch
    diverges from the remote branch. The remote refuses the push as no
    fast-forward; the push goes to a new name with the head in it, never
    with force. Later pushes go on there."""
    agent_id, bare = await _brain_rig(rig)
    pusher = rig.pusher()
    first = await _brain_commit(rig, agent_id, 1)
    second = await _brain_commit(rig, agent_id, 2)
    assert (await pusher.push(agent_id)) is not None
    assert _ref_of(bare, _brain_name(first)) == second
    brain_dir = rig.service.paths(agent_id).brain_dir
    subprocess.run(  # noqa: S603, ASYNC221 - fixed git command of the test
        [GIT, f"--git-dir={brain_dir}", "update-ref", "refs/heads/brain", first],
        check=True,
    )
    third = await _brain_commit(rig, agent_id, 3)
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.brain_error is None
    moved = _brain_name(first, third)
    assert state.brain_ref == moved
    assert _ref_of(bare, moved) == third
    assert _ref_of(bare, _brain_name(first)) == second
    fourth = await _brain_commit(rig, agent_id, 4)
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.brain_ref == moved
    assert _ref_of(bare, moved) == fourth


async def test_a_public_remote_gets_no_brain_branch_without_allow_public(
    rig: Rig,
) -> None:
    """Review mutation k: the brain branch holds the run history. A public
    remote with no ``allow_public`` gets no ref at all."""
    agent_id, bare = await _brain_rig(rig, allow_public=False)
    pusher = rig.pusher()
    await _brain_commit(rig, agent_id, 1)
    await _commit(rig.service.git(agent_id), 1)
    await pusher.idle()
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.error == PUBLIC_REMOTE
    assert _refs(bare) == []
    assert state.brain_pushed is None


async def test_the_push_target_must_be_a_branch(rig: Rig) -> None:
    """Review mutation g: the push names only a branch of the remote."""
    agent_id, bare = await _brain_rig(rig)
    await _brain_commit(rig, agent_id, 1)
    git = rig.service.brain_git(agent_id)
    for target in ("refs/tags/brain", "refs/heads/-x", "HEAD", "refs/remotes/b"):
        with pytest.raises(GitError) as found:
            await git.push(bare.as_uri(), protocols=("file",), target=target)
        assert found.value.code == "git_refused"
    with pytest.raises(GitError) as found:
        await git.push(bare.as_uri(), protocols=("file",), source="main")
    assert found.value.code == "git_refused"
    assert _refs(bare) == []


async def test_the_secret_never_leaves_the_app(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC2: the token is never on the command line, in the tree, in the git
    directory, in the state or in a log. The credential folder goes."""
    caplog.set_level(logging.DEBUG)
    seen: list[tuple[list[str], dict[str, str]]] = []
    spawn = Git._spawn

    async def record(self: Git, args: tuple[str, ...], *a: Any, **kw: Any) -> Any:
        env = dict(self.environment(None)) | dict(kw.get("env") or {})
        seen.append((self.argv(*args, config=kw.get("config", ())), env))
        if args[0] == "push":
            _check_askpass(Path(env["GIT_ASKPASS"]), self.tree, env)
        return await spawn(self, args, *a, **kw)

    monkeypatch.setattr(Git, "_spawn", record)
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), allow_public=True)
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    brain_head = await _brain_commit(rig, agent_id, 1)
    sha = await _commit(rig.service.git(agent_id), 1)
    await pusher.idle()
    assert _head_of(bare) == sha
    assert _ref_of(bare, _brain_name(brain_head)) == brain_head
    pushes = [(argv, env) for argv, env in seen if "push" in argv]
    # The push of main and the push of the brain branch.
    assert len(pushes) == 2
    for argv, _env in seen:
        assert not [a for a in argv if TOKEN in a]
    # Only the push gets the token, and only in its environment.
    assert all(TOKEN in env.values() for _argv, env in pushes)
    assert not [
        env for argv, env in seen if "push" not in argv and TOKEN in env.values()
    ]
    paths = rig.service.paths(agent_id)
    assert _holders(paths.tree, TOKEN) == []
    assert _holders(paths.git_dir, TOKEN) == []
    assert _holders(paths.brain_dir, TOKEN) == []
    assert _holders(bare, TOKEN) == []
    assert TOKEN not in caplog.text
    assert list((rig.service.root / ".push").iterdir()) == []


async def test_a_failure_does_not_block_a_commit_and_retries(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """AC4: a push to a missing remote fails. The commit stands, the state
    shows the error and the retry time, and the delay doubles. A nudge
    before the retry time waits. After the remote is fixed, the next try
    pushes."""
    agent_id = await rig.create()
    missing = rig.tmp / "missing.git"
    rig.sources.remotes[agent_id] = RemoteConfig(missing.as_uri())
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    pusher = rig.pusher(PushOptions(protocols=("file",), public_check=False))
    git = rig.service.git(agent_id)
    sha = await _commit(git, 1)
    await pusher.idle()
    assert await git.head() == sha
    state = await pusher.state(agent_id)
    assert state is not None
    assert state.error is not None and "push failed" in state.error
    assert TOKEN not in state.error
    assert state.failures == 1
    assert state.retry_at == (rig.clock.now + timedelta(seconds=60)).isoformat()
    assert "the push failed (1 in a row)" in caplog.text
    # A nudge before the retry time waits for it.
    await _commit(git, 2)
    await pusher.idle()
    again = await pusher.state(agent_id)
    assert again is not None and again.failures == 1
    # At the retry time the push fails again: the delay doubles.
    rig.clock.now += timedelta(seconds=61)
    second = await pusher.push(agent_id)
    assert second is not None and second.failures == 2
    assert second.retry_at == (rig.clock.now + timedelta(seconds=120)).isoformat()
    # The operator makes the remote. The next try pushes.
    rig.bare("missing.git")
    rig.clock.now += timedelta(seconds=121)
    done = await pusher.push(agent_id)
    assert done is not None
    assert (done.error, done.failures, done.retry_at) == (None, 0, None)
    assert _head_of(missing) == await git.head()
    await pusher.stop()


async def test_a_failed_push_retries_by_itself(rig: Rig) -> None:
    """AC4 with the real clock: the retry timer pushes after the remote is
    fixed, with no other call. A new pusher (an app restart: no timer) with
    a stored retry time retries at that time after a nudge."""
    agent_id = await rig.create()
    missing = rig.tmp / "later.git"
    rig.sources.remotes[agent_id] = RemoteConfig(missing.as_uri())
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)

    def pusher(delay: float = 0.05) -> RemotePusher:
        made = RemotePusher(
            rig.service,
            remote=rig.sources.remote,
            secret=rig.sources.secret,
            options=PushOptions(
                protocols=("file",), public_check=False, base_delay=delay
            ),
        )
        rig.service.on_commit = made.nudge
        return made

    first = pusher()
    sha = await _commit(rig.service.git(agent_id), 1)
    await first.idle()
    state = await first.state(agent_id)
    assert state is not None and state.failures == 1
    rig.bare("later.git")
    await wait_until(lambda: _head_of(missing) == sha)
    await first.stop()

    # The restart: a failure with a stored retry time 0.5 s ahead, and a
    # new pusher with no timer. Its nudge comes before the retry time.
    missing_two = rig.tmp / "other.git"
    rig.sources.remotes[agent_id] = RemoteConfig(missing_two.as_uri())
    second = pusher(0.5)
    failed = await second.push(agent_id)
    assert failed is not None and failed.retry_at is not None
    await second.stop()
    third = pusher(0.5)
    rig.bare("other.git")
    third.nudge(agent_id)
    await third.idle()
    waiting = await third.state(agent_id)
    assert waiting is not None and waiting.pushed != sha
    await wait_until(lambda: _head_of(missing_two) == sha)
    await third.stop()


async def test_the_delay_stops_at_the_maximum(rig: Rig) -> None:
    agent_id = await rig.create()
    rig.sources.remotes[agent_id] = RemoteConfig((rig.tmp / "none.git").as_uri())
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    pusher = rig.pusher(
        PushOptions(protocols=("file",), public_check=False, max_delay=240.0)
    )
    delays = []
    for _ in range(5):
        state = await pusher.push(agent_id)
        assert state is not None and state.retry_at is not None
        retry = datetime.fromisoformat(state.retry_at)
        delays.append((retry - rig.clock.now).total_seconds())
        rig.clock.now = retry
    assert delays == [60, 120, 240, 240, 240]
    await pusher.stop()


async def test_no_secret_waits_for_the_operator(rig: Rig) -> None:
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), allow_public=True)
    pusher = rig.pusher()
    state = await pusher.push(agent_id)
    assert state is not None
    assert (state.error, state.retry_at) == (NO_SECRET, None)
    assert _head_of(bare) is None
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    state = await pusher.push(agent_id)
    assert state is not None and state.error is None
    assert _head_of(bare) == await rig.service.git(agent_id).head()


# -------------------------------------------------- AC3: public remote


async def test_a_public_remote_needs_allow_public(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri())
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    state = await pusher.push(agent_id)
    assert state is not None
    assert (state.visibility, state.error) == ("public", PUBLIC_REMOTE)
    assert _head_of(bare) is None
    assert "the remote is public" in caplog.text
    # The second confirmation of the operator.
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), allow_public=True)
    state = await pusher.push(agent_id)
    assert state is not None and state.error is None
    assert _head_of(bare) == await rig.service.git(agent_id).head()


async def test_the_daily_check_warns_when_the_visibility_changes(
    rig: Rig, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first check gets a 401 (private). The next day the repository
    reads with no credential (public): a warning, and the push stops until
    the operator sets allow_public."""
    agent_id = await rig.create()
    path = rig.tmp / "later.git"
    rig.sources.remotes[agent_id] = RemoteConfig(path.as_uri())
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)

    async def private(_self: Git, _url: str, **_: Any) -> bool:
        return False  # git ls-remote got HTTP 401

    with monkeypatch.context() as patch:
        patch.setattr(Git, "ls_remote", private)
        pusher = rig.pusher()
        await pusher.maintain(agent_id)
        await pusher.idle()
    first = await pusher.state(agent_id)
    assert first is not None
    assert (first.visibility, first.changed_at) == ("private", None)
    rig.bare("later.git")
    # Within the day, no new check.
    rig.clock.now += timedelta(hours=1)
    await pusher.maintain(agent_id)
    await pusher.idle()
    same = await pusher.state(agent_id)
    assert same is not None and same.checked_at == first.checked_at
    rig.clock.now += timedelta(days=1)
    await pusher.maintain(agent_id)
    await pusher.idle()
    later = await pusher.state(agent_id)
    assert later is not None
    assert later.visibility == "public"
    assert later.changed_at == rig.clock.now.isoformat()
    assert later.error == PUBLIC_REMOTE
    assert "the remote is public now; it was private" in caplog.text
    await pusher.stop()


async def test_a_new_url_starts_a_new_state(rig: Rig) -> None:
    agent_id = await rig.create()
    one, two = rig.bare("one.git"), rig.bare("two.git")
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    rig.sources.remotes[agent_id] = RemoteConfig(one.as_uri(), allow_public=True)
    assert (await pusher.push(agent_id)) is not None
    rig.sources.remotes[agent_id] = RemoteConfig(two.as_uri(), allow_public=True)
    state = await pusher.push(agent_id)
    assert state is not None and state.url == two.as_uri()
    head = await rig.service.git(agent_id).head()
    assert _head_of(one) == head == _head_of(two)


# ---------------------------------------------------- rules and parts


async def test_no_tool_can_run_a_remote_step(rig: Rig) -> None:
    agent_id = await rig.create()
    git = rig.service.git(agent_id)
    for args in (("push", "x", "main"), ("ls-remote", "x"), ("fetch", "x")):
        with pytest.raises(GitError) as info:
            await git.run(*args)
        assert info.value.code in {"git_refused", "branch_refused"}


async def test_a_remote_step_refuses_other_protocols(rig: Rig) -> None:
    """The production transport allows https and ssh only."""
    agent_id = await rig.create()
    bare = rig.bare()
    git = rig.service.git(agent_id)
    # A refused protocol is no result of the public check (fail closed).
    with pytest.raises(GitError):
        await git.ls_remote(bare.as_uri())
    with pytest.raises(GitError):
        await git.push(bare.as_uri())
    assert _head_of(bare) is None


def test_a_refused_url_counts_as_no_remote(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service = RepoService(None, tmp_path)  # type: ignore[arg-type]
    url = "https://user:secret@example.invalid/o/r.git"
    pusher = RemotePusher(
        service,
        remote=lambda _id: RemoteConfig(url),
        secret=lambda _id: None,
    )
    assert pusher._config("a" * 32) is None
    assert "the remote is refused" in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid/owner/repo.git",
        "ssh://git@example.invalid/owner/repo.git",
        "ssh://git@example.invalid:2222/owner/repo.git",
        "git@example.invalid:owner/repo.git",
    ],
)
def test_allowed_urls(url: str) -> None:
    assert check_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "/srv/repo.git",
        "file:///srv/repo.git",
        "ext::sh -c touch% /tmp/x",
        "git://example.invalid/repo.git",
        "http://example.invalid/repo.git",
        "https://token@example.invalid/repo.git",
        "https://user:pass@example.invalid/repo.git",
        "ssh://git:pass@example.invalid/repo.git",
        "https://example.invalid/",
        "https://example.invalid/repo.git?x=1",
        "-uhttps://example.invalid/repo.git",
        "https://example.invalid/re po.git",
        "https://exa_mple.invalid/repo.git",
    ],
)
def test_refused_urls(url: str) -> None:
    with pytest.raises(RemoteUrlError):
        check_url(url)


def test_a_file_url_only_for_the_test_transport() -> None:
    assert check_url("file:///srv/repo.git", local=True)
    with pytest.raises(RemoteUrlError):
        check_url("file://host/srv/repo.git", local=True)


def test_the_public_check_reads_the_https_form() -> None:
    assert (
        anonymous_url("git@example.invalid:owner/repo.git")
        == "https://example.invalid/owner/repo.git"
    )
    assert (
        anonymous_url("ssh://git@example.invalid:2222/owner/repo.git")
        == "https://example.invalid/owner/repo.git"
    )
    url = "https://example.invalid/owner/repo.git"
    assert anonymous_url(url) == url


def test_a_key_goes_to_a_private_file_that_goes_after_the_step(
    tmp_path: Path,
) -> None:
    scratch = tmp_path / "scratch"
    known = tmp_path / "known_hosts"
    with credential(PushSecret("key", KEY), scratch, known) as cred:
        command = cred.env["GIT_SSH_COMMAND"]
        assert "BatchMode=yes" in command
        assert "StrictHostKeyChecking=accept-new" in command
        assert f"UserKnownHostsFile={known}" in command
        key = Path(command.split(" -i ", 1)[1].split()[0])
        assert key.read_text() == KEY + "\n"
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
        assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
        assert "GIT_ASKPASS" not in cred.env
        assert KEY not in command
    assert not key.exists()
    assert list(scratch.iterdir()) == []


def test_no_secret_gives_no_credential(tmp_path: Path) -> None:
    with credential(None, tmp_path / "s", tmp_path / "k") as cred:
        assert set(cred.env) == {"GIT_SSH_COMMAND"}
        assert " -i " not in cred.env["GIT_SSH_COMMAND"]


def test_the_folder_goes_on_an_error(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    with (
        pytest.raises(RuntimeError),
        credential(PushSecret("token", TOKEN), scratch, tmp_path / "k"),
    ):
        raise RuntimeError
    assert list(scratch.iterdir()) == []


def test_redact_removes_the_token_and_each_key_line() -> None:
    text = f"fatal: auth {TOKEN} and b3BlbnNzaC1rZXktdjEAAAAAkeyline"
    assert TOKEN not in redact(text, PushSecret("token", TOKEN))
    assert "b3BlbnNzaC1rZXktdjEAAAAAkeyline" not in redact(text, PushSecret("key", KEY))
    assert redact(text, None) == text


def test_the_state_file_is_app_private(tmp_path: Path) -> None:
    from hagent_app.repos.remote import PushState, load_state, store_state  # noqa: PLC0415

    store_state(tmp_path, PushState(url="https://example.invalid/o/r.git"))
    path = tmp_path / PUSH_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_state(tmp_path).url == "https://example.invalid/o/r.git"
    path.write_text("not json")
    assert load_state(tmp_path).url is None


# ------------------------------------------ TASK-66.11.1: the sources


async def test_an_async_secret_source_gives_the_push_secret(rig: Rig) -> None:
    """The GitHub App makes a token over the network: the source can be a
    coroutine function."""
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), allow_public=True)
    calls: list[str] = []

    async def secret(agent: str) -> PushSecret | None:
        calls.append(agent)
        await asyncio.sleep(0)
        return PushSecret("token", TOKEN)

    pusher = RemotePusher(
        rig.service,
        remote=rig.sources.remote,
        secret=secret,
        options=LOCAL,
        clock=rig.clock,
    )
    state = await pusher.push(agent_id)
    assert state is not None and state.error is None
    assert calls == [agent_id]
    assert _head_of(bare) == await rig.service.git(agent_id).head()


_MINT_TEXT = "the installation token: GitHub answered HTTP 502"


class _MintError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message + " " + TOKEN)
        self.message = message


async def test_a_failed_secret_source_is_a_push_failure(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed token mint does not raise: the push keeps the message of
    the error (never the rest of its text) and backs off."""
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri(), allow_public=True)

    async def secret(_agent: str) -> PushSecret | None:
        raise _MintError(_MINT_TEXT)

    pusher = RemotePusher(
        rig.service,
        remote=rig.sources.remote,
        secret=secret,
        options=LOCAL,
        clock=rig.clock,
    )
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.error == (
        "push_secret_failed: the installation token: GitHub answered HTTP 502"
    )
    assert state.failures == 1
    assert state.retry_at == (rig.clock.now + timedelta(seconds=60)).isoformat()
    assert _head_of(bare) is None
    assert TOKEN not in caplog.text
    await pusher.stop()


async def test_a_failed_public_check_fails_closed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batch 6 review: with no result of the first public check, the app
    does not push. It retries with backoff, and the retry checks again."""
    agent_id = await rig.create()
    bare = rig.bare()
    rig.sources.remotes[agent_id] = RemoteConfig(bare.as_uri())
    rig.sources.secrets[agent_id] = PushSecret("token", TOKEN)

    down = "the network is down"

    async def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise GitError(down)

    monkeypatch.setattr(Git, "ls_remote", broken)
    pusher = rig.pusher()
    state = await pusher.push(agent_id)
    assert state is not None
    assert state.visibility is None
    assert (state.error, state.failures) == (PUBLIC_CHECK_FAILED, 1)
    assert state.retry_at is not None
    assert _head_of(bare) is None
    # The check works again: the bare repository is public, so the push
    # still waits for allow_public.
    monkeypatch.undo()
    rig.clock.now += timedelta(minutes=2)
    state = await pusher.push(agent_id)
    assert state is not None
    assert (state.visibility, state.error) == ("public", PUBLIC_REMOTE)
    assert _head_of(bare) is None
    await pusher.stop()


async def test_the_remote_comes_from_the_definition(rig: Rig) -> None:
    """The repos component reads the remote of each code agent from its
    definition, after each change."""
    url = "https://github.com/example-owner/heating"
    async with rig.session.post(
        rig.base + "/api/agents",
        json={
            "definition": definition(kind="code", name="Heating", remote={"url": url})
        },
    ) as resp:
        data = await resp.json()
        assert resp.status == 201, data
    await rig.repos.idle()
    agent_id = str(data["id"])
    assert rig.repos.remote(agent_id) == RemoteConfig(url)
    new = dict(data["definition"])
    new["remote"] = {"url": url, "push": False, "allow_public": True}
    async with rig.session.put(
        f"{rig.base}/api/agents/{agent_id}",
        json={"definition": new, "base_version": data["version"]},
    ) as resp:
        assert resp.status == 200, await resp.json()
    await rig.repos.idle()
    assert rig.repos.remote(agent_id) == RemoteConfig(url, False, True)
    del new["remote"]
    async with rig.session.put(
        f"{rig.base}/api/agents/{agent_id}",
        json={"definition": new, "base_version": data["version"] + 1},
    ) as resp:
        assert resp.status == 200, await resp.json()
    await rig.repos.idle()
    assert rig.repos.remote(agent_id) is None


# ---------------------------- TASK-66.11.1: the public check of real git


@contextlib.asynccontextmanager
async def _status_server(status: int) -> AsyncIterator[str]:
    """A local HTTP server that answers each git request with ``status``."""

    async def refuse(_request: web.Request) -> web.Response:
        challenge = {"WWW-Authenticate": 'Basic realm="GitHub"'}
        headers = challenge if status == 401 else {}
        return web.Response(status=status, headers=headers)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", refuse)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    try:
        yield f"http://127.0.0.1:{port}/example-owner/heating.git"
    finally:
        await runner.cleanup()


@pytest.fixture
async def http_remote() -> AsyncIterator[str]:
    """A local HTTP server that answers each git request as GitHub answers
    a private (or missing) repository with no credential: 401."""
    async with _status_server(401) as url:
        yield url


async def test_the_public_check_reads_a_refusal_as_private(
    rig: Rig, http_remote: str
) -> None:
    """Real git against a server that asks for a credential: private."""
    agent_id = await rig.create()
    git = rig.service.git(agent_id)
    with credential(None, rig.tmp / "scratch", rig.tmp / "known") as cred:
        public = await git.ls_remote(http_remote, env=cred.env, protocols=("http",))
    assert public is False


@pytest.mark.parametrize("status", [403, 404])
async def test_the_public_check_has_no_result_on_403_or_404(
    rig: Rig, status: int
) -> None:
    """Only a 401 counts as private. A rate limit or a proxy can answer 403
    or 404 for a public repository: no result, so the push fails closed
    (TASK-66.11.1 review L5)."""
    agent_id = await rig.create()
    git = rig.service.git(agent_id)
    async with _status_server(status) as url:
        with (
            credential(None, rig.tmp / "scratch", rig.tmp / "known") as cred,
            pytest.raises(GitError) as err,
        ):
            await git.ls_remote(url, env=cred.env, protocols=("http",))
    assert err.value.code == "ls_remote_failed"


async def test_the_public_check_has_no_result_on_a_network_failure(
    rig: Rig,
) -> None:
    """Real git against a closed port: no result, so the push fails closed
    (before TASK-66.11.1 this counted as private)."""
    agent_id = await rig.create()
    git = rig.service.git(agent_id)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}/example-owner/heating.git"
    with (
        credential(None, rig.tmp / "scratch", rig.tmp / "known") as cred,
        pytest.raises(GitError) as err,
    ):
        await git.ls_remote(url, env=cred.env, protocols=("http",))
    assert err.value.code == "ls_remote_failed"
