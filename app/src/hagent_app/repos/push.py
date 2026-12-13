"""The push of an agent repository to its remote (TASK-66.11,
design-code-first 21).

``RemotePusher`` pushes ``main`` after each commit. ``RepoService`` calls
``nudge`` when a commit moves ``main`` (``RepoService.on_commit``), and the
hourly maintenance pass of ``ReposComponent`` calls ``maintain``. So a
missed nudge heals at the next pass.

Inputs: ``remote`` gives the remote of an agent (``RemoteConfig``) or
``None``, and ``secret`` gives its push secret (``PushSecret``) or
``None``. ``secret`` can be a coroutine function: the GitHub App makes an
installation token over the network (TASK-66.11.1). A failure of
``secret`` is a push failure: the error text holds only its ``message``
attribute or the name of its type, and the push backs off. With no
remote (the default), ``nudge`` and ``maintain`` do nothing: no git
command runs, no task starts and no state file is written.

Rules:

- One push of an agent runs at a time. A nudge during a push runs one more
  push after it.
- The push does not hold the repository lock during the network step. It
  waits until the lock is free (a commit or a repack ends), reads ``main``
  under the lock, then pushes that commit.
- A failure does not block a commit. The app keeps the error (with no
  secret in it) and tries again after a delay that doubles with each
  failure in a row (``BASE_DELAY`` to ``MAX_DELAY``). A nudge before the
  retry time waits for it.
- **Public check.** Before the first push to a URL, and then each day
  (``CHECK_EVERY``), the app runs ``git ls-remote`` with no credential on
  the HTTPS form of the URL (``remote.anonymous_url``). If that works, the
  remote is public. The app pushes to a public remote only when the
  operator sets ``allow_public``. A change of the result logs a warning
  and sets ``changed_at``. With no result (the first check failed), the
  push fails closed: no push, the error ``PUBLIC_CHECK_FAILED`` and a
  retry with backoff, which runs the check again.
- A remote with other commits refuses the push (no force). The app never
  fetches, so the error stays until the operator acts.
- **Brain branch** (TASK-228). After the push of ``main``, the same pass
  pushes the branch ``brain`` of the brain repository
  (``repos/brain_repo.py``) to the same remote, with the same gates (the
  public check and the push secret). So the history of the agent (the run
  history: chat text, tool results, HA states and step logs) has a copy
  off the host. The remote branch is ``brain-<root>``, named after the
  root commit, so each squash starts a new one (``brain_repo.remote_ref``):
  no force, so the remote keeps the old history. A failure of this push
  is stored in ``brain_error`` and backs off as the push of ``main`` does.
  It fails no turn, and it does not change the retry of ``main``.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from hagent_app.repos import brain_repo
from hagent_app.repos.git import PUSH_REJECTED, REMOTE_PROTOCOLS, Git, GitError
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

if TYPE_CHECKING:
    from pathlib import Path

_LOG = logging.getLogger(__name__)

# The delay before the first retry, and the longest delay.
BASE_DELAY = 60.0
MAX_DELAY = 3600.0
# The time limit of one push of the brain branch (TASK-228). The first
# push sends the whole history, up to 2 GiB: 30 minutes take it at about
# 1.2 MB/s. The push holds no repository lock and no write gate (the
# network step runs without them), so only the next push of this agent
# waits. The back-off bounds the cost of a push that fails each time.
BRAIN_PUSH_SECONDS = 1800.0
# The time between two public checks of one remote.
CHECK_EVERY = timedelta(days=1)
# The scratch folder of the credentials, under the repository root.
SCRATCH_DIR = ".push"
# The known hosts file of an SSH remote, in the git directory.
KNOWN_HOSTS = "hagent-known-hosts"
# The longest error text that the state keeps.
ERROR_CHARS = 500
# The errors of the state that are no git failure. They wait for the
# operator, so they start no retry timer.
PUBLIC_REMOTE = (
    "public_remote: the remote is public; the app pushes to it only when the "
    "operator sets allow_public. The push sends the code and the run history "
    "(chat text, tool results, Home Assistant states and step logs)"
)
NO_SECRET = "no_push_secret: the agent has no push secret"  # noqa: S105 - a message
# A git failure, so it backs off: the check runs again at the retry.
PUBLIC_CHECK_FAILED = (
    "public_check_failed: the app cannot tell whether the remote is public, "
    "so it does not push"
)
SECRET_FAILED = "push_secret_failed"  # noqa: S105 - the prefix of a message
type SecretSource = Callable[[str], PushSecret | Awaitable[PushSecret | None] | None]


class PushPaths(Protocol):
    """The folders of one pushed repository."""

    @property
    def git_dir(self) -> Path: ...

    @property
    def brain_dir(self) -> Path: ...


class PushSource(Protocol):
    """The repositories that a ``RemotePusher`` pushes, by key.
    ``RepoService`` gives the repositories of code agents (the key is the
    agent ID). The mirrors of machine repositories (TASK-241.7,
    ``machine/repos.py``) give one more source, with no brain branch."""

    @property
    def root(self) -> Path: ...

    def paths(self, agent_id: str) -> PushPaths: ...

    def git(self, agent_id: str) -> Git: ...

    def brain_git(self, agent_id: str) -> Git: ...

    def lock(self, agent_id: str) -> asyncio.Lock: ...

    async def brain_head(self, agent_id: str) -> str | None: ...


def _secret_error(err: Exception) -> str:
    """The text of a failure of the secret source: its ``message``
    attribute (``GitHubError`` holds no secret in it), else the type."""
    message = getattr(err, "message", None)
    return message if isinstance(message, str) else type(err).__name__


async def _root(git: Git, head: str) -> str | None:
    """The root commit of the brain branch at ``head`` (a commit with no
    parent). The branch is linear, so it has one root."""
    out = await git.text("rev-list", "--max-parents=0", head)
    roots = out.split()
    return roots[-1] if roots else None


def _now() -> datetime:
    return datetime.now(UTC)


def _time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class PushOptions:
    """The fixed parts of the pusher. Tests change them."""

    protocols: Sequence[str] = REMOTE_PROTOCOLS
    base_delay: float = BASE_DELAY
    max_delay: float = MAX_DELAY
    check_every: timedelta = CHECK_EVERY
    # The public check. Off: each remote counts as private (tests).
    public_check: bool = True
    # The time limit of one push of the brain branch.
    brain_seconds: float = BRAIN_PUSH_SECONDS


class RemotePusher:
    """Pushes the repository of each code agent with a remote. ``label``
    names a key in the log lines ("code agent", or "repository" for the
    mirrors of machine repositories)."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        service: PushSource,
        *,
        remote: Callable[[str], RemoteConfig | None],
        secret: SecretSource,
        options: PushOptions | None = None,
        clock: Callable[[], datetime] = _now,
        label: str = "code agent",
    ) -> None:
        self._service = service
        self._label = label
        self._remote = remote
        self._secret = secret
        self._options = options or PushOptions()
        self._clock = clock
        self._busy: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()
        self._timers: dict[str, asyncio.TimerHandle] = {}

    # ------------------------------------------------------------ triggers

    def nudge(self, agent_id: str) -> None:
        """Start a push of ``agent_id`` soon. It must not block: a commit
        calls it."""
        if self._config(agent_id) is None:
            return
        task = self._tasks.get(agent_id)
        if task is not None and not task.done():
            self._again.add(agent_id)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._tasks[agent_id] = loop.create_task(self._run(agent_id))

    async def maintain(self, agent_id: str) -> None:
        """The hourly pass: the public check when it is due, then a nudge.

        The pass never waits for a running push (a brain push can take
        ``BRAIN_PUSH_SECONDS``): while the pusher lock of the agent is held,
        the check waits for the next pass. With push off or no remote, the
        pass clears the brain push fields, so the storage view shows no old
        error."""
        config = self._config(agent_id)
        if config is None:
            await self._forget_brain(agent_id)
            return
        state = await self.state(agent_id)
        checked = _time(state.checked_at) if state is not None else None
        if checked is None or self._clock() - checked >= self._options.check_every:
            if self._lock(agent_id).locked():
                _LOG.info(
                    "%s %s: a push runs; the public check waits for the next pass",
                    self._label,
                    agent_id,
                )
            else:
                await self.check(agent_id)
        self.nudge(agent_id)

    async def brain_behind(self, agent_id: str) -> bool:
        """True when a remote with push on has not got the brain head of
        ``agent_id``. A public remote without ``allow_public`` gets no brain
        branch, so it counts as not behind. The squash of the brain waits
        while this is true, up to ``brain_repo.SQUASH_HARD_BYTES``."""
        config = self._config(agent_id)
        if config is None:
            return False
        state = await self.state(agent_id)
        if state is None:
            return False
        if state.url == config.url and (
            state.visibility == "public" and not config.allow_public
        ):
            return False
        head = await self._service.brain_head(agent_id)
        if head is None:
            return False
        return state.url != config.url or head != state.brain_pushed

    async def _forget_brain(self, agent_id: str) -> None:
        """Clear the brain push fields of the stored state (push off or no
        remote). Skip while a push runs: the next pass clears them."""
        git_dir = self._service.paths(agent_id).git_dir
        lock = self._lock(agent_id)
        if lock.locked() or not await asyncio.to_thread((git_dir / PUSH_FILE).is_file):
            return
        async with lock:
            state = await asyncio.to_thread(load_state, git_dir)
            clear = state.but(
                brain_ref=None,
                brain_pushed=None,
                brain_pushed_at=None,
                brain_error=None,
                brain_failures=0,
                brain_retry_at=None,
            )
            if clear != state:
                await self._save(git_dir, clear)

    async def idle(self) -> None:
        """Wait until no push runs. For tests."""
        while any(not t.done() for t in self._tasks.values()):
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    async def stop(self) -> None:
        """Cancel the retry timers and wait for the running pushes."""
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()
        self._again.clear()
        await self.idle()

    async def forget(self, agent_id: str) -> None:
        """The key is gone: cancel its retry timer and its running push,
        and drop its lock. The caller removed its remote first, so a later
        nudge does nothing."""
        handle = self._timers.pop(agent_id, None)
        if handle is not None:
            handle.cancel()
        self._again.discard(agent_id)
        task = self._tasks.pop(agent_id, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait([task])
        self._busy.pop(agent_id, None)

    async def _run(self, agent_id: str) -> None:
        while True:
            self._again.discard(agent_id)
            try:
                await self.push(agent_id)
            except Exception:
                _LOG.exception("%s %s: the push failed", self._label, agent_id)
            if agent_id not in self._again:
                return

    # ------------------------------------------------------------- steps

    def _config(self, agent_id: str) -> RemoteConfig | None:
        """The remote of ``agent_id`` with push on, or ``None``. A URL that
        ``check_url`` refuses counts as no remote, with an error log."""
        try:
            config = self._remote(agent_id)
            if config is None or not config.push:
                return None
            check_url(config.url, local="file" in self._options.protocols)
        except RemoteUrlError as err:
            _LOG.error("%s %s: the remote is refused: %s", self._label, agent_id, err)
            return None
        except Exception:
            _LOG.exception("%s %s: cannot read the remote", self._label, agent_id)
            return None
        return config

    def _lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._busy.get(agent_id)
        if lock is None:
            lock = self._busy[agent_id] = asyncio.Lock()
        return lock

    async def state(self, agent_id: str) -> PushState | None:
        """The stored state, or ``None`` with no repository."""
        git_dir = self._service.paths(agent_id).git_dir
        if not git_dir.is_dir():
            return None
        return await asyncio.to_thread(load_state, git_dir)

    async def _save(self, git_dir: Path, state: PushState) -> None:
        await asyncio.to_thread(store_state, git_dir, state)

    async def check(self, agent_id: str) -> PushState | None:
        """Run the public check of the remote of ``agent_id`` and store the
        result. Return the new state, or ``None`` with no remote."""
        config = self._config(agent_id)
        git_dir = self._service.paths(agent_id).git_dir
        if config is None or not git_dir.is_dir():
            return None
        async with self._lock(agent_id):
            state = await self._for_url(git_dir, config)
            state = await self._checked(agent_id, git_dir, config, state)
            await self._save(git_dir, state)
            return state

    async def _for_url(self, git_dir: Path, config: RemoteConfig) -> PushState:
        """The stored state, or a new state for a new URL."""
        state = await asyncio.to_thread(load_state, git_dir)
        if state.url != config.url:
            return PushState(url=config.url)
        return state

    async def _checked(
        self, agent_id: str, git_dir: Path, config: RemoteConfig, state: PushState
    ) -> PushState:
        """``state`` with the result of a new public check."""
        now = self._clock().isoformat()
        if not self._options.public_check:
            return state.but(visibility="private", checked_at=now)
        git = self._service.git(agent_id)
        try:
            with credential(None, self._scratch(), git_dir / KNOWN_HOSTS) as cred:
                public = await git.ls_remote(
                    anonymous_url(config.url),
                    env=cred.env,
                    protocols=self._options.protocols,
                )
        except GitError as err:
            _LOG.warning(
                "%s %s: the public check of the remote failed: %s",
                self._label,
                agent_id,
                err,
            )
            return state
        visibility = "public" if public else "private"
        changed = state.changed_at
        if state.visibility is not None and state.visibility != visibility:
            changed = now
            _LOG.warning(
                "%s %s: the remote is %s now; it was %s",
                self._label,
                agent_id,
                visibility,
                state.visibility,
            )
        elif state.visibility is None and public:
            _LOG.warning("%s %s: the remote is public", self._label, agent_id)
        return state.but(visibility=visibility, checked_at=now, changed_at=changed)

    def _scratch(self) -> Path:
        return self._service.root / SCRATCH_DIR

    async def push(self, agent_id: str) -> PushState | None:
        """One push attempt of ``agent_id``. Return the new state, or
        ``None`` with no remote or no repository."""
        config = self._config(agent_id)
        git_dir = self._service.paths(agent_id).git_dir
        if config is None or not git_dir.is_dir():
            return None
        async with self._lock(agent_id):
            state = await self._for_url(git_dir, config)
            retry = _time(state.retry_at)
            now = self._clock()
            if retry is not None and now < retry:
                # The timer of the retry can be gone (an app restart) or
                # early: a new one runs the push at the retry time.
                self._schedule_retry(agent_id, (retry - now).total_seconds())
                return state
            if state.visibility is None:
                state = await self._checked(agent_id, git_dir, config, state)
            state = await self._attempt(agent_id, git_dir, config, state)
            await self._save(git_dir, state)
            return state

    async def _gate(
        self, agent_id: str, config: RemoteConfig, state: PushState
    ) -> PushSecret | PushState:
        """The push secret of ``agent_id`` when the push may run, else the
        new state: a public remote with no ``allow_public``, no result of
        the public check (fail closed), a failed secret source or no
        secret."""
        if state.visibility == "public" and not config.allow_public:
            return state.but(error=PUBLIC_REMOTE, retry_at=None)
        if state.visibility is None:
            return self._failed(agent_id, state, PUBLIC_CHECK_FAILED, self._clock())
        try:
            found = self._secret(agent_id)
            secret = await found if inspect.isawaitable(found) else found
        except Exception as err:
            text = f"{SECRET_FAILED}: {_secret_error(err)}"
            return self._failed(agent_id, state, text, self._clock())
        if secret is None:
            return state.but(error=NO_SECRET, retry_at=None)
        return secret

    async def _attempt(
        self, agent_id: str, git_dir: Path, config: RemoteConfig, state: PushState
    ) -> PushState:
        secret = await self._gate(agent_id, config, state)
        if isinstance(secret, PushState):
            return secret
        git = self._service.git(agent_id)
        # Wait for a commit or a repack to end. The network step runs
        # without the lock.
        async with self._service.lock(agent_id):
            head = await git.head()
        if head is None or (head == state.pushed and state.error is None):
            return await self._brain(agent_id, git_dir, config, secret, state)
        now = self._clock()
        try:
            with credential(secret, self._scratch(), git_dir / KNOWN_HOSTS) as cred:
                await git.push(
                    config.url, env=cred.env, protocols=self._options.protocols
                )
        except (GitError, OSError) as err:
            return self._failed(agent_id, state, redact(str(err), secret), now)
        self._cancel_retry(agent_id)
        _LOG.info("%s %s: pushed %s to the remote", self._label, agent_id, head[:12])
        state = state.but(
            pushed=head,
            pushed_at=now.isoformat(),
            attempt_at=now.isoformat(),
            error=None,
            failures=0,
            retry_at=None,
        )
        return await self._brain(agent_id, git_dir, config, secret, state)

    async def _brain(
        self,
        agent_id: str,
        git_dir: Path,
        config: RemoteConfig,
        secret: PushSecret,
        state: PushState,
    ) -> PushState:
        """Push the brain branch (TASK-228) after the push of ``main``: the
        remote then holds the history that the app pushed, also the runs
        that a later squash removes on this host (the squash waits for the
        push, up to ``brain_repo.SQUASH_HARD_BYTES``). It runs at the same points as the
        push of ``main`` (each commit of ``main`` and the hourly pass), so
        at most once per commit of the agent and once an hour.

        The remote branch comes from the root commit of the branch
        (``brain_repo.remote_ref``). When the remote refuses the push as no
        fast-forward (a restore of an older backup), the push goes to a new
        name with the head in it. No force.

        A failure is stored in ``brain_error`` and logged, and the next try
        waits (``brain_retry_at``, the same doubling as ``main``). It fails
        no turn and does not change the retry of ``main``."""
        now = self._clock()
        retry = _time(state.brain_retry_at)
        if retry is not None and now < retry:
            return state
        git = self._service.brain_git(agent_id)
        try:
            tip = await self._brain_tip(agent_id, git)
        except GitError as err:
            text = redact(str(err), secret)
            return self._brain_failed(agent_id, state, state.brain_ref, text, now)
        if tip is None:
            return state
        head, root = tip
        base = brain_repo.remote_ref(root)
        target = (
            state.brain_ref
            if state.brain_ref is not None and state.brain_ref.startswith(base)
            else base
        )
        if (
            head == state.brain_pushed
            and target == state.brain_ref
            and state.brain_error is None
        ):
            return state
        try:
            with credential(secret, self._scratch(), git_dir / KNOWN_HOSTS) as cred:
                try:
                    await self._push_brain(git, config, cred.env, head, target)
                except GitError as err:
                    if err.code != PUSH_REJECTED:
                        raise
                    moved = brain_repo.remote_ref(root, head)
                    _LOG.warning(
                        "%s %s: the remote branch %s has other commits; "
                        "the brain branch goes to %s",
                        self._label,
                        agent_id,
                        target,
                        moved,
                    )
                    target = moved
                    await self._push_brain(git, config, cred.env, head, target)
        except (GitError, OSError) as err:
            text = redact(str(err), secret)
            return self._brain_failed(agent_id, state, target, text, now)
        _LOG.info(
            "%s %s: pushed the brain branch %s to %s",
            self._label,
            agent_id,
            head[:12],
            target,
        )
        return state.but(
            brain_ref=target,
            brain_pushed=head,
            brain_pushed_at=now.isoformat(),
            brain_error=None,
            brain_failures=0,
            brain_retry_at=None,
        )

    async def _brain_tip(self, agent_id: str, git: Git) -> tuple[str, str] | None:
        """The head of the brain branch and its root commit, or ``None`` with
        no brain branch. The head is read under the repository lock, so the
        push sends a commit that a commit or a squash wrote in full. The
        root lookup walks the whole branch: it runs outside the lock, on the
        fixed SHA. A squash after the read only makes the push fail, and
        the push backs off."""
        paths = self._service.paths(agent_id)
        if not await asyncio.to_thread((paths.brain_dir / "HEAD").is_file):
            return None
        async with self._service.lock(agent_id):
            head = await git.head()
        if head is None:
            return None
        root = await _root(git, head)
        return None if root is None else (head, root)

    async def _push_brain(
        self,
        git: Git,
        config: RemoteConfig,
        env: dict[str, str],
        head: str,
        target: str,
    ) -> None:
        """One push of the commit ``head`` (read under the repository lock,
        so a squash after the read cannot send a new root to an old name)
        to ``target``, with the time limit ``BRAIN_PUSH_SECONDS``."""
        await git.push(
            config.url,
            env=env,
            protocols=self._options.protocols,
            target=target,
            source=head,
            seconds=self._options.brain_seconds,
        )

    def _brain_failed(
        self,
        agent_id: str,
        state: PushState,
        target: str | None,
        text: str,
        now: datetime,
    ) -> PushState:
        failures = state.brain_failures + 1
        delay = min(
            self._options.base_delay * 2 ** (failures - 1), self._options.max_delay
        )
        retry = now + timedelta(seconds=delay)
        _LOG.warning(
            "%s %s: the push of the brain branch failed (%d in a row), "
            "next try at %s or later: %s",
            self._label,
            agent_id,
            failures,
            retry.isoformat(),
            text,
        )
        return state.but(
            brain_ref=target,
            brain_error=text[:ERROR_CHARS],
            brain_failures=failures,
            brain_retry_at=retry.isoformat(),
        )

    def _failed(
        self, agent_id: str, state: PushState, text: str, now: datetime
    ) -> PushState:
        failures = state.failures + 1
        delay = min(
            self._options.base_delay * 2 ** (failures - 1), self._options.max_delay
        )
        retry = now + timedelta(seconds=delay)
        _LOG.warning(
            "%s %s: the push failed (%d in a row), next try at %s: %s",
            self._label,
            agent_id,
            failures,
            retry.isoformat(),
            text,
        )
        self._schedule_retry(agent_id, delay)
        return state.but(
            attempt_at=now.isoformat(),
            error=text[:ERROR_CHARS],
            failures=failures,
            retry_at=retry.isoformat(),
        )

    def _schedule_retry(self, agent_id: str, delay: float) -> None:
        self._cancel_retry(agent_id)
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            self._timers[agent_id] = loop.call_later(delay, self.nudge, agent_id)

    def _cancel_retry(self, agent_id: str) -> None:
        handle = self._timers.pop(agent_id, None)
        if handle is not None:
            handle.cancel()
