"""The push of a repository to its remote (TASK-66.11, TASK-241.7).

The pusher (``repos/push.py``) sends the mirror of a machine repository to a
remote. These tests run it with real git on local bare repositories: the push
secret, the retries, the public check and the rules of a remote URL. The
tests of the mirror and of its use by a machine agent are in
``test_machine_repos.py`` and ``test_machine_mirror.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import stat
import subprocess
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.repos.git import Git, GitError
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
    PushState,
    RemoteConfig,
    RemoteUrlError,
    anonymous_url,
    check_url,
    credential,
    load_state,
    redact,
    store_state,
)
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
REPO = "a" * 32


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

    def remote(self, key: str) -> RemoteConfig | None:
        return self.remotes.get(key)

    def secret(self, key: str) -> PushSecret | None:
        return self.secrets.get(key)


@dataclass
class Repos:
    """The repositories that the pusher reads (``PushSource``)."""

    root: Path
    on_commit: Callable[[str], None] | None = None
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def git(self, key: str) -> Git:
        return Git(self.root / key / "git", self.root / key / "home")

    def lock(self, key: str) -> asyncio.Lock:
        return self.locks.setdefault(key, asyncio.Lock())


@dataclass
class Rig:
    service: Repos
    tmp: Path
    sources: Sources
    clock: Clock

    def commit(self, n: int) -> str:
        """Add a commit to the repository, as a sync does."""
        git_dir = self.service.git(REPO).git_dir
        who = ("-c", "user.name=app", "-c", "user.email=app@hagent.invalid")
        run = [GIT, f"--git-dir={git_dir}", *who]
        tree = _out(*run, "mktree", data="")
        sha = _out(*run, "commit-tree", tree, "-m", f"Change {n}")
        _out(*run, "update-ref", "refs/heads/main", sha)
        if self.service.on_commit is not None:
            self.service.on_commit(REPO)
        return sha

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
def rig(tmp_path: Path) -> Rig:
    """A repository ``REPO`` with one commit."""
    repos = Repos(tmp_path / "repos")
    git_dir = repos.git(REPO).git_dir
    git_dir.parent.mkdir(parents=True)
    (git_dir.parent / "home").mkdir()
    _out(GIT, "init", "--quiet", "--bare", "-b", "main", str(git_dir))
    made = Rig(repos, tmp_path, Sources(), Clock())
    made.commit(0)
    return made


def _out(*command: str, data: str | None = None) -> str:
    return subprocess.run(  # noqa: S603 - fixed git commands of the test
        command, input=data, capture_output=True, text=True, check=True
    ).stdout.strip()


def _head_of(bare: Path) -> str | None:
    out = subprocess.run(  # noqa: S603 - fixed git command of the test
        [GIT, f"--git-dir={bare}", "rev-parse", "--verify", "--quiet", "main"],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() or None


def _check_askpass(askpass: Path, git_dir: Path, env: dict[str, str]) -> None:
    """The askpass program of the app: mode 0700, outside the git directory, and it
    answers the token from its environment."""
    assert stat.S_IMODE(askpass.stat().st_mode) == 0o700
    assert not askpass.is_relative_to(git_dir)
    out = subprocess.run(  # noqa: S603 - the askpass of the app
        [str(askpass), "Password for 'https://example.invalid': "],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip() == TOKEN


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


# ------------------------------------------------------------ the push


async def test_the_secret_never_leaves_the_app(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """the token is never on the command line, in the git
    directory, in the state or in a log. The credential folder goes."""
    caplog.set_level(logging.DEBUG)
    seen: list[tuple[list[str], dict[str, str]]] = []
    real = Git._exec

    async def record(self: Git, args: tuple[str, ...], *a: Any, **kw: Any) -> Any:
        env = dict(self.environment()) | dict(kw.get("env") or {})
        seen.append((self.argv(*args, config=kw.get("config", ())), env))
        if args[0] == "push":
            _check_askpass(Path(env["GIT_ASKPASS"]), self.git_dir, env)
        return await real(self, args, *a, **kw)

    monkeypatch.setattr(Git, "_exec", record)
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    sha = rig.commit(1)
    await pusher.idle()
    assert _head_of(bare) == sha
    pushes = [(argv, env) for argv, env in seen if "push" in argv]
    assert len(pushes) == 1
    for argv, _env in seen:
        assert not [a for a in argv if TOKEN in a]
    # Only the push gets the token, and only in its environment.
    assert all(TOKEN in env.values() for _argv, env in pushes)
    assert not [
        env for argv, env in seen if "push" not in argv and TOKEN in env.values()
    ]
    assert _holders(rig.service.root, TOKEN) == []
    assert _holders(bare, TOKEN) == []
    assert TOKEN not in caplog.text
    assert list((rig.service.root / ".push").iterdir()) == []


async def test_a_failure_does_not_block_a_commit_and_retries(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """a push to a missing remote fails. The commit stands, the state
    shows the error and the retry time, and the delay doubles. A nudge
    before the retry time waits. After the remote is fixed, the next try
    pushes."""
    missing = rig.tmp / "missing.git"
    rig.sources.remotes[REPO] = RemoteConfig(missing.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    pusher = rig.pusher(PushOptions(protocols=("file",), public_check=False))
    git = rig.service.git(REPO)
    sha = rig.commit(1)
    await pusher.idle()
    assert await git.head() == sha
    state = await pusher.state(REPO)
    assert state is not None
    assert state.error is not None and "push failed" in state.error
    assert TOKEN not in state.error
    assert state.failures == 1
    assert state.retry_at == (rig.clock.now + timedelta(seconds=60)).isoformat()
    assert "the push failed (1 in a row)" in caplog.text
    # A nudge before the retry time waits for it.
    rig.commit(2)
    await pusher.idle()
    again = await pusher.state(REPO)
    assert again is not None and again.failures == 1
    # At the retry time the push fails again: the delay doubles.
    rig.clock.now += timedelta(seconds=61)
    second = await pusher.push(REPO)
    assert second is not None and second.failures == 2
    assert second.retry_at == (rig.clock.now + timedelta(seconds=120)).isoformat()
    # The operator makes the remote. The next try pushes.
    rig.bare("missing.git")
    rig.clock.now += timedelta(seconds=121)
    done = await pusher.push(REPO)
    assert done is not None
    assert (done.error, done.failures, done.retry_at) == (None, 0, None)
    assert _head_of(missing) == await git.head()
    await pusher.stop()


async def test_a_failed_push_retries_by_itself(rig: Rig) -> None:
    """The retry timer pushes after the remote is fixed, with no other call. A new
    pusher (an app restart: no timer) with a stored retry time retries at that time
    after a nudge."""
    missing = rig.tmp / "later.git"
    rig.sources.remotes[REPO] = RemoteConfig(missing.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)

    # The timers are real, but no push runs before the clock of the rig moves.
    options = PushOptions(protocols=("file",), public_check=False, base_delay=0.05)
    first = rig.pusher(options)
    sha = rig.commit(1)
    await first.idle()
    state = await first.state(REPO)
    assert state is not None and state.failures == 1
    rig.bare("later.git")
    rig.clock.now += timedelta(seconds=0.05)
    await wait_until(lambda: _head_of(missing) == sha)
    await first.stop()

    # The restart: a failure with a stored retry time, and a new pusher with no
    # timer. Its nudge comes before the retry time.
    missing_two = rig.tmp / "other.git"
    rig.sources.remotes[REPO] = RemoteConfig(missing_two.as_uri())
    second = rig.pusher(options)
    failed = await second.push(REPO)
    assert failed is not None and failed.retry_at is not None
    await second.stop()
    third = rig.pusher(options)
    rig.bare("other.git")
    third.nudge(REPO)
    await third.idle()
    waiting = await third.state(REPO)
    assert waiting is not None and waiting.pushed != sha
    rig.clock.now += timedelta(seconds=0.05)
    await wait_until(lambda: _head_of(missing_two) == sha)
    await third.stop()


async def test_the_delay_stops_at_the_maximum(rig: Rig) -> None:
    rig.sources.remotes[REPO] = RemoteConfig((rig.tmp / "none.git").as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    pusher = rig.pusher(
        PushOptions(protocols=("file",), public_check=False, max_delay=240.0)
    )
    delays = []
    for _ in range(5):
        state = await pusher.push(REPO)
        assert state is not None and state.retry_at is not None
        retry = datetime.fromisoformat(state.retry_at)
        delays.append((retry - rig.clock.now).total_seconds())
        rig.clock.now = retry
    assert delays == [60, 120, 240, 240, 240]
    await pusher.stop()


async def test_no_secret_waits_for_the_operator(rig: Rig) -> None:
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)
    pusher = rig.pusher()
    state = await pusher.push(REPO)
    assert state is not None
    assert (state.error, state.retry_at) == (NO_SECRET, None)
    assert _head_of(bare) is None
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    state = await pusher.push(REPO)
    assert state is not None and state.error is None
    assert _head_of(bare) == await rig.service.git(REPO).head()


async def test_an_async_secret_source_gives_the_push_secret(rig: Rig) -> None:
    """The GitHub App makes a token over the network: the source can be a
    coroutine function."""
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)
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
    state = await pusher.push(REPO)
    assert state is not None and state.error is None
    assert calls == [REPO]
    assert _head_of(bare) == await rig.service.git(REPO).head()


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
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)

    async def secret(_agent: str) -> PushSecret | None:
        raise _MintError(_MINT_TEXT)

    pusher = RemotePusher(
        rig.service,
        remote=rig.sources.remote,
        secret=secret,
        options=LOCAL,
        clock=rig.clock,
    )
    state = await pusher.push(REPO)
    assert state is not None
    assert state.error == (
        "push_secret_failed: the installation token: GitHub answered HTTP 502"
    )
    assert state.failures == 1
    assert state.retry_at == (rig.clock.now + timedelta(seconds=60)).isoformat()
    assert _head_of(bare) is None
    assert TOKEN not in caplog.text
    await pusher.stop()


# ---------------------------------------------------- the public check


async def test_a_public_remote_needs_allow_public(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    state = await pusher.push(REPO)
    assert state is not None
    assert (state.visibility, state.error) == ("public", PUBLIC_REMOTE)
    assert _head_of(bare) is None
    assert "the remote is public" in caplog.text
    # The second confirmation of the operator.
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)
    state = await pusher.push(REPO)
    assert state is not None and state.error is None
    assert _head_of(bare) == await rig.service.git(REPO).head()


async def test_each_push_looks_directly_before_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored result permits no push, and no answer is a refusal. After an export
    the app looks again. A copy or the operator can change something during the look."""
    bare, other = rig.bare(), rig.bare("other.git")
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    steps: list[Callable[[], bool]] = []

    async def ls_remote(_self: Git, _url: str, **_: Any) -> bool:
        return steps.pop(0)() if steps else False

    def public() -> bool:
        return True

    def fail() -> bool:
        raise GitError("down")

    def export() -> bool:
        # The end of a pause of the writes.
        GIT_WRITES.resume()
        return False

    def change() -> bool:
        rig.sources.remotes[REPO] = RemoteConfig(other.as_uri())
        return False

    monkeypatch.setattr(Git, "ls_remote", ls_remote)
    pusher = rig.pusher()
    rig.service.on_commit = None
    await pusher.push(REPO)
    old = _head_of(bare)
    assert old is not None
    rig.commit(2)
    for looks, error in (
        ([fail], PUBLIC_CHECK_FAILED),
        ([export, public], PUBLIC_REMOTE),
    ):
        steps[:] = looks
        rig.clock.now += timedelta(minutes=2)
        state = await pusher.push(REPO)
        assert state is not None
        assert (state.error, _head_of(bare)) == (error, old)
        assert steps == []
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)
    steps[:] = [change]
    state = await pusher.push(REPO)
    assert state is not None and state.pushed == old
    assert (_head_of(bare), _head_of(other)) == (old, None)
    state = await pusher.push(REPO)
    assert state is not None
    assert (_head_of(bare), _head_of(other)) == (old, state.pushed)
    await pusher.stop()


async def test_a_push_sends_the_commit_that_it_reports(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy moves ``main`` during the look at the remote."""
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    rig.service.on_commit = None
    looks = 0

    async def ls_remote(_self: Git, _url: str, **_: Any) -> bool:
        nonlocal looks
        looks += 1
        if looks == 2:
            rig.commit(2)
        return False

    monkeypatch.setattr(Git, "ls_remote", ls_remote)
    first = await rig.service.git(REPO).head()
    state = await pusher.push(REPO)
    assert state is not None
    assert state.pushed == _head_of(bare) == first
    await pusher.stop()


async def test_the_daily_check_warns_when_the_visibility_changes(
    rig: Rig, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first check gets a 401 (private). The next day the repository
    reads with no credential (public): a warning, and the push stops until
    the operator sets allow_public."""
    path = rig.bare("later.git")
    rig.sources.remotes[REPO] = RemoteConfig(path.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)

    async def private(_self: Git, _url: str, **_: Any) -> bool:
        return False  # git ls-remote got HTTP 401

    with monkeypatch.context() as patch:
        patch.setattr(Git, "ls_remote", private)
        pusher = rig.pusher()
        await pusher.maintain(REPO)
        await pusher.idle()
    first = await pusher.state(REPO)
    assert first is not None
    assert (first.visibility, first.changed_at) == ("private", None)
    assert first.pushed is not None
    # Within the day, no new check when there is nothing to push.
    rig.clock.now += timedelta(hours=1)
    await pusher.maintain(REPO)
    await pusher.idle()
    same = await pusher.state(REPO)
    assert same is not None and same.checked_at == first.checked_at
    rig.clock.now += timedelta(days=1)
    await pusher.maintain(REPO)
    await pusher.idle()
    later = await pusher.state(REPO)
    assert later is not None
    assert later.visibility == "public"
    assert later.changed_at == rig.clock.now.isoformat()
    assert later.error == PUBLIC_REMOTE
    assert "the remote is public now; it was private" in caplog.text
    await pusher.stop()


async def test_the_warning_of_an_allowed_remote_starts_at_a_change(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``warn_at``: only a repository that became public while the remote
    allowed it. An operator who allows it later knows that it is public."""
    bare = rig.bare()
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    public = False

    async def ls_remote(_self: Git, _url: str, **_: Any) -> bool:
        return public

    monkeypatch.setattr(Git, "ls_remote", ls_remote)
    pusher = rig.pusher()

    async def step(
        allow_public: bool, now_public: bool, *, check: bool = True
    ) -> str | None:
        nonlocal public
        public = now_public
        rig.clock.now += timedelta(days=1)
        rig.sources.remotes[REPO] = RemoteConfig(
            bare.as_uri(), allow_public=allow_public
        )
        if check:
            await pusher.check(REPO)
        state = await pusher.push(REPO)
        assert state is not None
        return state.warn_at

    assert await step(False, False) is None
    assert await step(False, True) is None
    assert await step(True, True) is None
    assert await step(True, False) is None
    warned = await step(True, True)
    assert warned == rig.clock.now.isoformat()
    assert await step(True, True) == warned
    # The push alone drops it when the operator takes the confirmation back.
    assert await step(False, True, check=False) is None
    assert await step(True, True) is None
    await pusher.stop()


async def test_copy_now_does_not_wait_for_the_retry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri(), allow_public=True)
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    public = True

    async def ls_remote(_self: Git, _url: str, **_: Any) -> bool:
        return public

    down = "the network is down"

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise GitError(down)

    monkeypatch.setattr(Git, "ls_remote", ls_remote)
    pusher = rig.pusher()
    with monkeypatch.context() as patch:
        patch.setattr(Git, "push", broken)
        failed = await pusher.push(REPO)
    assert failed is not None
    assert failed.visibility == "public"
    assert failed.retry_at is not None
    public = False
    # A push of its own waits for the retry time.
    waited = await pusher.push(REPO)
    assert waited == failed

    pusher.recheck(REPO)
    await pusher.idle()

    state = await pusher.state(REPO)
    assert state is not None
    assert (state.visibility, state.error, state.retry_at) == ("private", None, None)
    assert _head_of(bare) == await rig.service.git(REPO).head()
    await pusher.stop()


async def test_copy_now_with_no_remote_keeps_nothing(rig: Rig) -> None:
    pusher = rig.pusher()
    pusher.recheck(REPO)
    assert pusher._recheck == set()


async def test_a_failed_public_check_fails_closed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no result of the first public check, the app
    does not push. It retries with backoff, and the retry checks again."""
    bare = rig.bare()
    rig.sources.remotes[REPO] = RemoteConfig(bare.as_uri())
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)

    down = "the network is down"

    async def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise GitError(down)

    monkeypatch.setattr(Git, "ls_remote", broken)
    pusher = rig.pusher()
    state = await pusher.push(REPO)
    assert state is not None
    assert state.visibility is None
    assert (state.error, state.failures) == (PUBLIC_CHECK_FAILED, 1)
    assert state.retry_at is not None
    assert _head_of(bare) is None
    # The check works again: the bare repository is public, so the push
    # still waits for allow_public.
    monkeypatch.undo()
    rig.clock.now += timedelta(minutes=2)
    state = await pusher.push(REPO)
    assert state is not None
    assert (state.visibility, state.error) == ("public", PUBLIC_REMOTE)
    assert _head_of(bare) is None
    await pusher.stop()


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
    git = rig.service.git(REPO)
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
    git = rig.service.git(REPO)
    async with _status_server(status) as url:
        with (
            credential(None, rig.tmp / "scratch", rig.tmp / "known") as cred,
            pytest.raises(GitError) as err,
        ):
            await git.ls_remote(url, env=cred.env, protocols=("http",))
    assert err.value.code == "ls_remote_failed"


async def test_the_public_check_has_no_result_on_a_network_failure(
    rig: Rig, closed_port: int
) -> None:
    """Real git against a closed port: no result, so the push fails closed
    (before TASK-66.11.1 this counted as private)."""
    git = rig.service.git(REPO)
    url = f"http://127.0.0.1:{closed_port}/example-owner/heating.git"
    with (
        credential(None, rig.tmp / "scratch", rig.tmp / "known") as cred,
        pytest.raises(GitError) as err,
    ):
        await git.ls_remote(url, env=cred.env, protocols=("http",))
    assert err.value.code == "ls_remote_failed"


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


# ---------------------------------------------------- rules and parts


async def test_a_new_url_starts_a_new_state(rig: Rig) -> None:
    one, two = rig.bare("one.git"), rig.bare("two.git")
    rig.sources.secrets[REPO] = PushSecret("token", TOKEN)
    pusher = rig.pusher()
    rig.sources.remotes[REPO] = RemoteConfig(one.as_uri(), allow_public=True)
    assert (await pusher.push(REPO)) is not None
    rig.sources.remotes[REPO] = RemoteConfig(two.as_uri(), allow_public=True)
    state = await pusher.push(REPO)
    assert state is not None and state.url == two.as_uri()
    head = await rig.service.git(REPO).head()
    assert _head_of(one) == head == _head_of(two)


async def test_a_remote_step_refuses_other_protocols(rig: Rig) -> None:
    """The production transport allows https and ssh only."""
    bare = rig.bare()
    git = rig.service.git(REPO)
    # A refused protocol is no result of the public check (fail closed).
    with pytest.raises(GitError):
        await git.ls_remote(bare.as_uri())
    with pytest.raises(GitError):
        await git.push(bare.as_uri())
    assert _head_of(bare) is None


def test_a_refused_url_counts_as_no_remote(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service = Repos(tmp_path)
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
    store_state(tmp_path, PushState(url="https://example.invalid/o/r.git"))
    path = tmp_path / PUSH_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_state(tmp_path).url == "https://example.invalid/o/r.git"
    path.write_text("not json")
    assert load_state(tmp_path).url is None
