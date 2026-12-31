"""The push of a repository to its remote (TASK-66.11, design-machine 21).

``RemotePusher`` pushes ``main`` of the mirror of each repository that a
machine registered (``machine/repos.py``). A sync that moves ``main`` calls
``nudge``, and an hourly pass calls ``maintain``. So a missed nudge heals
at the next pass. A **key** names one repository: ``<agent ID>/<name>``.

Inputs: ``remote`` gives the remote of a key (``RemoteConfig``) or
``None``, and ``secret`` gives its push secret (``PushSecret``) or
``None``. ``secret`` can be a coroutine function: the GitHub App makes an
installation token over the network (TASK-66.11.1). A failure of
``secret`` is a push failure: the error text holds only its ``message``
attribute or the name of its type, and the push backs off. With no
remote (the default), ``nudge`` and ``maintain`` do nothing: no git
command runs, no task starts and no state file is written.

Rules:

- One push of a key runs at a time. A nudge during a push runs one more
  push after it.
- The push does not hold the repository lock during the network step. It
  waits until the lock is free, reads ``main`` under the lock, then pushes
  that commit.
- A failure does not block a sync. The app keeps the error (with no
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
  retry with backoff, which runs the check again. ``recheck`` runs the
  check of a public remote at once: the operator made it private.
- **One door.** Each change of a ref of a repository and each start of a push to its
  remote runs inside ``holding``: it holds the write gate and the ref lock, and compares
  the ``Revision`` of the operation with the one of now. A change of the settings takes
  the same lock. The order is always the gate, then the lock.
- **Old check.** An export can start between the public check and the push, and the push
  then waits for its end. ``holding`` refuses a check from before a start or an end of a
  pause (``WriteGate.generation``), and the app runs the check again.
- A remote with other commits refuses the push (no force). The app never
  fetches, so the error stays until the operator acts.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from hagent_app.backup.gate import GIT_WRITES
from hagent_app.repos.git import REMOTE_PROTOCOLS, Git, GitError
from hagent_app.repos.remote import (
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
    "operator sets allow_public"
)
NO_SECRET = "no_push_secret: the repository has no push secret"  # noqa: S105 - a message
# A git failure, so it backs off: the check runs again at the retry.
PUBLIC_CHECK_FAILED = (
    "public_check_failed: the app cannot tell whether the remote is public, "
    "so it does not push"
)
SECRET_FAILED = "push_secret_failed"  # noqa: S105 - the prefix of a message
PUSH_OFF = "push_off: the operator turned the push to the remote off"
REMOTE_CHANGED = "remote_changed: the operator changed the remote during the push"
type SecretSource = Callable[[str], PushSecret | Awaitable[PushSecret | None] | None]


class PushSource(Protocol):
    """The repositories that a ``RemotePusher`` pushes, by key: the mirrors
    of machine repositories (``machine/repos.py``)."""

    @property
    def root(self) -> Path: ...

    def git(self, key: str) -> Git: ...

    def lock(self, key: str) -> asyncio.Lock: ...


def _secret_error(err: Exception) -> str:
    """The text of a failure of the secret source: its ``message``
    attribute (``GitHubError`` holds no secret in it), else the type."""
    message = getattr(err, "message", None)
    return message if isinstance(message, str) else type(err).__name__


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
    # More ``-c`` options of git, for example the certificate of a test server.
    config: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class Revision:
    """The remote of a repository at one time. ``number`` moves with each change, so a
    change and its undo are two changes. One operation uses one revision."""

    number: int
    config: RemoteConfig | None

    @property
    def url(self) -> str:
        return "" if self.config is None else self.config.url


class PushDeniedError(Exception):
    """The app may not push to the remote now. The text starts with a code."""


class RemoteChangedError(Exception):
    """The operator changed the remote or the way since the start of the operation."""


class _OldCheckError(Exception):
    """An export came between the public check and the push."""


class RemotePusher:
    """Pushes each repository with a remote. ``label`` names a key in the
    log lines."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        service: PushSource,
        *,
        remote: Callable[[str], RemoteConfig | None],
        secret: SecretSource,
        options: PushOptions | None = None,
        clock: Callable[[], datetime] = _now,
        label: str = "repository",
        pushes: Callable[[str], bool] = lambda _key: True,
        number: Callable[[str], int] = lambda _key: 0,
    ) -> None:
        self._service = service
        self._label = label
        # False for a key that another part pushes (``machine/origin.py``): then this
        # one keeps only the public check and the state.
        self._pushes = pushes
        # It counts the changes of the remote of a key (``Revision``).
        self._number = number
        self._remote = remote
        self._secret = secret
        self._options = options or PushOptions()
        self._clock = clock
        self._busy: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()
        # The keys whose next push checks a public remote again.
        self._recheck: set[str] = set()
        self._timers: dict[str, asyncio.TimerHandle] = {}

    # ------------------------------------------------------------ triggers

    def nudge(self, key: str) -> None:
        """Start a push of ``key`` soon. It must not block: a sync
        calls it."""
        if self._config(key) is None or not self._pushes(key):
            return
        task = self._tasks.get(key)
        if task is not None and not task.done():
            self._again.add(key)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._tasks[key] = loop.create_task(self._run(key))

    def recheck(self, key: str) -> None:
        """The operator asks for a push of ``key`` now. It does not wait for the
        retry time, and it first checks a public remote again."""
        if self._config(key) is None:
            return
        self._recheck.add(key)
        self.nudge(key)

    async def maintain(self, key: str) -> None:
        """The hourly pass: the public check when it is due, then a nudge.

        The pass never waits for a running push: while the pusher lock of
        the key is held, the check waits for the next pass."""
        config = self._config(key)
        if config is None:
            return
        state = await self.state(key)
        checked = _time(state.checked_at) if state is not None else None
        if checked is None or self._clock() - checked >= self._options.check_every:
            if self._lock(key).locked():
                _LOG.info(
                    "%s %s: a push runs; the public check waits for the next pass",
                    self._label,
                    key,
                )
            else:
                await self.check(key)
        self.nudge(key)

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

    async def forget(self, key: str) -> None:
        """The key is gone: cancel its retry timer and its running push,
        and drop its lock. The caller removed its remote first, so a later
        nudge does nothing."""
        handle = self._timers.pop(key, None)
        if handle is not None:
            handle.cancel()
        self._again.discard(key)
        self._recheck.discard(key)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait([task])
        self._busy.pop(key, None)

    async def _run(self, key: str) -> None:
        while True:
            self._again.discard(key)
            try:
                await self.push(key)
            except Exception:
                _LOG.exception("%s %s: the push failed", self._label, key)
            if key not in self._again:
                return

    # ------------------------------------------------------------- steps

    def _config(self, key: str) -> RemoteConfig | None:
        """The remote of ``key`` with push on, or ``None``. A URL that
        ``check_url`` refuses counts as no remote, with an error log."""
        try:
            config = self._remote(key)
            if config is None or not config.push:
                return None
            check_url(config.url, local="file" in self._options.protocols)
        except RemoteUrlError as err:
            _LOG.error("%s %s: the remote is refused: %s", self._label, key, err)
            return None
        except Exception:
            _LOG.exception("%s %s: cannot read the remote", self._label, key)
            return None
        return config

    def revision(self, key: str) -> Revision:
        """The remote of now."""
        return Revision(self._number(key), self._remote(key))

    @contextlib.asynccontextmanager
    async def holding(
        self, key: str, revision: Revision, checked: int | None = None
    ) -> AsyncIterator[None]:
        """The one door to the refs of a repository and to its remote. Inside, the
        remote is the one of ``revision`` and cannot change. No step on the network runs
        inside. ``checked``: the generation of the gate before the public check of a
        push. Raise ``RemoteChangedError`` or ``_OldCheckError``."""
        async with GIT_WRITES.write(), self._service.lock(key):
            if self.revision(key) != revision:
                raise RemoteChangedError
            if checked is not None and checked != GIT_WRITES.generation:
                raise _OldCheckError
            yield

    async def _transmit(  # noqa: PLR0913 - one push
        self,
        key: str,
        revision: Revision,
        secret: PushSecret,
        checked: int,
        *refspecs: str,
        lease: str | None = None,
        config: Sequence[str] = (),
    ) -> None:
        """The one start of ``git push``. The caller made each check, the public one at
        the generation ``checked``. Raise ``GitError`` with no secret in it,
        ``RemoteChangedError`` or ``_OldCheckError``."""
        git = self._service.git(key)
        try:
            with credential(secret, self._scratch(), git.git_dir / KNOWN_HOSTS) as cred:
                await git.push(
                    revision.url,
                    *refspecs,
                    lease=lease,
                    env=cred.env,
                    config=(*self._options.config, *config),
                    protocols=self._options.protocols,
                    guard=lambda: self.holding(key, revision, checked),
                )
        except (GitError, OSError) as err:
            code = getattr(err, "code", "git_failed")
            raise GitError(redact(str(err), secret), code) from None

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._busy.get(key)
        if lock is None:
            lock = self._busy[key] = asyncio.Lock()
        return lock

    async def state(self, key: str) -> PushState | None:
        """The stored state, or ``None`` with no repository."""
        git_dir = self._service.git(key).git_dir
        if not git_dir.is_dir():
            return None
        return await asyncio.to_thread(load_state, git_dir)

    async def _save(self, git_dir: Path, state: PushState) -> None:
        await asyncio.to_thread(store_state, git_dir, state)

    async def check(self, key: str) -> PushState | None:
        """Run the public check of the remote of ``key`` and store the
        result. Return the new state, or ``None`` with no remote."""
        config = self._config(key)
        git_dir = self._service.git(key).git_dir
        if config is None or not git_dir.is_dir():
            return None
        async with self._lock(key):
            state = await self._for_url(git_dir, config)
            state, _fresh = await self._checked(key, git_dir, config, state)
            await self._save(git_dir, state)
            return state

    async def _for_url(self, git_dir: Path, config: RemoteConfig) -> PushState:
        """The stored state, or a new state for a new URL."""
        state = await asyncio.to_thread(load_state, git_dir)
        if state.url != config.url:
            return PushState(url=config.url)
        return state

    async def _checked(
        self, key: str, git_dir: Path, config: RemoteConfig, state: PushState
    ) -> tuple[PushState, bool]:
        """``state`` with the result of a new public check. False: the check has no
        result, and the state keeps the old one for the page. No push may use it."""
        now = self._clock().isoformat()
        if not self._options.public_check:
            return state.but(visibility="private", checked_at=now), True
        git = self._service.git(key)
        try:
            with credential(None, self._scratch(), git_dir / KNOWN_HOSTS) as cred:
                public = await git.ls_remote(
                    anonymous_url(config.url),
                    env=cred.env,
                    config=self._options.config,
                    protocols=self._options.protocols,
                )
        except GitError as err:
            _LOG.warning(
                "%s %s: the public check of the remote failed: %s",
                self._label,
                key,
                err,
            )
            return state, False
        visibility = "public" if public else "private"
        changed = state.changed_at
        if state.visibility is not None and state.visibility != visibility:
            changed = now
            _LOG.warning(
                "%s %s: the remote is %s now; it was %s",
                self._label,
                key,
                visibility,
                state.visibility,
            )
        elif state.visibility is None and public:
            _LOG.warning("%s %s: the remote is public", self._label, key)
        warn = state.warn_at
        if not public or not config.allow_public:
            warn = None
        elif state.visibility == "private":
            warn = now
        return state.but(
            visibility=visibility, checked_at=now, changed_at=changed, warn_at=warn
        ), True

    def _scratch(self) -> Path:
        return self._service.root / SCRATCH_DIR

    async def push(self, key: str) -> PushState | None:
        """One push attempt of ``key``. Return the new state, or
        ``None`` with no remote or no repository."""
        git_dir = self._service.git(key).git_dir
        async with self._lock(key):
            # The wait can be long, so read the remote after it.
            config = self._config(key)
            if config is None or not self._pushes(key) or not git_dir.is_dir():
                return None
            revision = self.revision(key)
            state = await self._for_url(git_dir, config)
            asked = key in self._recheck
            self._recheck.discard(key)
            retry = _time(state.retry_at)
            now = self._clock()
            if retry is not None and now < retry and not asked:
                # The timer of the retry can be gone (an app restart) or
                # early: a new one runs the push at the retry time.
                self._schedule_retry(key, (retry - now).total_seconds())
                return state
            if state.visibility is None or (asked and state.visibility == "public"):
                state, _fresh = await self._checked(key, git_dir, config, state)
            state = await self._attempt(key, git_dir, revision, config, state)
            await self._save(git_dir, state)
            return state

    async def send(
        self,
        key: str,
        revision: Revision,
        *refspecs: str,
        lease: str | None = None,
        config: Sequence[str] = (),
    ) -> None:
        """One push that another part asks for, with the rules of ``push``. Raise
        ``PushDeniedError``, ``GitError`` or ``RemoteChangedError``."""
        while True:
            secret, checked = await self.permit(key, revision)
            with contextlib.suppress(_OldCheckError):
                return await self._transmit(
                    key,
                    revision,
                    secret,
                    checked,
                    *refspecs,
                    lease=lease,
                    config=config,
                )

    async def permit(self, key: str, revision: Revision) -> tuple[PushSecret, int]:
        """The secret for one push, when the rules of ``push`` allow it: the switch of
        the operator and the public check. Also the generation of the gate before the
        check, for ``holding``. Raise ``PushDeniedError``."""
        config = self._config(key)
        if self.revision(key) != revision:
            raise PushDeniedError(REMOTE_CHANGED)
        if config is None:
            raise PushDeniedError(PUSH_OFF)
        try:
            found = self._secret(key)
            secret = await found if inspect.isawaitable(found) else found
        except Exception as err:
            text = f"{SECRET_FAILED}: {_secret_error(err)}"
            raise PushDeniedError(text) from None
        if secret is None:
            raise PushDeniedError(NO_SECRET)
        # The last step before the push: the owner of the remote can make it public at
        # each time.
        git_dir = self._service.git(key).git_dir
        async with self._lock(key):
            state = await self._for_url(git_dir, config)
            checked = GIT_WRITES.generation
            state, fresh = await self._checked(key, git_dir, config, state)
            await self._save(git_dir, state)
        if self.revision(key) != revision:
            raise PushDeniedError(REMOTE_CHANGED)
        if not fresh:
            raise PushDeniedError(PUBLIC_CHECK_FAILED)
        if state.visibility == "public" and not config.allow_public:
            raise PushDeniedError(PUBLIC_REMOTE)
        return secret, checked

    async def record(self, key: str, config: RemoteConfig, commit: str) -> None:
        """Another part pushed ``commit`` as ``main`` to the remote ``config``. The
        state of another remote does not change."""
        if self.revision(key).url != config.url:
            return
        git_dir = self._service.git(key).git_dir
        now = self._clock().isoformat()
        async with self._lock(key):
            state = await self._for_url(git_dir, config)
            self._cancel_retry(key)
            await self._save(
                git_dir,
                state.but(
                    pushed=commit,
                    pushed_at=now,
                    attempt_at=now,
                    error=None,
                    failures=0,
                    retry_at=None,
                ),
            )

    async def _gate(
        self, key: str, config: RemoteConfig, state: PushState
    ) -> PushSecret | PushState:
        """The push secret of ``key`` when the push may run, else the
        new state: a public remote with no ``allow_public``, no result of
        the public check (fail closed), a failed secret source or no
        secret."""
        if state.visibility == "public" and not config.allow_public:
            # An operator who allows it later knows that it is public.
            return state.but(error=PUBLIC_REMOTE, retry_at=None, warn_at=None)
        if state.visibility is None:
            return self._failed(key, state, PUBLIC_CHECK_FAILED, self._clock())
        try:
            found = self._secret(key)
            secret = await found if inspect.isawaitable(found) else found
        except Exception as err:
            text = f"{SECRET_FAILED}: {_secret_error(err)}"
            return self._failed(key, state, text, self._clock())
        if secret is None:
            return state.but(error=NO_SECRET, retry_at=None)
        return secret

    async def _attempt(
        self,
        key: str,
        git_dir: Path,
        revision: Revision,
        config: RemoteConfig,
        state: PushState,
    ) -> PushState:
        secret = await self._gate(key, config, state)
        if isinstance(secret, PushState):
            return secret
        git = self._service.git(key)
        # Wait for a sync to end. The network step runs
        # without the lock.
        async with self._service.lock(key):
            head = await git.head()
        if head is None or (head == state.pushed and state.error is None):
            return state
        while True:
            checked = GIT_WRITES.generation
            state, allowed = await self._may_send(key, git_dir, config, state)
            if not allowed:
                return state
            now = self._clock()
            try:
                # ``head`` and not the branch: a copy can move it now. The next push
                # sends the rest.
                await self._transmit(
                    key, revision, secret, checked, f"{head}:{git.ref}"
                )
                break
            except _OldCheckError:
                continue
            except RemoteChangedError:
                # The change starts a new push, when there is one to make.
                _LOG.info("%s %s: the remote changed; no push", self._label, key)
                return state
            except GitError as err:
                return self._failed(key, state, str(err), now)
        self._cancel_retry(key)
        _LOG.info("%s %s: pushed %s to the remote", self._label, key, head[:12])
        return state.but(
            pushed=head,
            pushed_at=now.isoformat(),
            attempt_at=now.isoformat(),
            error=None,
            failures=0,
            retry_at=None,
        )

    async def _may_send(
        self, key: str, git_dir: Path, config: RemoteConfig, state: PushState
    ) -> tuple[PushState, bool]:
        """The public check directly before a push: the owner of the remote can make it
        public at each time. No result is a refusal."""
        state, fresh = await self._checked(key, git_dir, config, state)
        if not fresh:
            now = self._clock()
            return self._failed(key, state, PUBLIC_CHECK_FAILED, now), False
        if state.visibility == "public" and not config.allow_public:
            return state.but(error=PUBLIC_REMOTE, retry_at=None, warn_at=None), False
        return state, True

    def _failed(
        self, key: str, state: PushState, text: str, now: datetime
    ) -> PushState:
        failures = state.failures + 1
        delay = min(
            self._options.base_delay * 2 ** (failures - 1), self._options.max_delay
        )
        retry = now + timedelta(seconds=delay)
        _LOG.warning(
            "%s %s: the push failed (%d in a row), next try at %s: %s",
            self._label,
            key,
            failures,
            retry.isoformat(),
            text,
        )
        self._schedule_retry(key, delay)
        return state.but(
            attempt_at=now.isoformat(),
            error=text[:ERROR_CHARS],
            failures=failures,
            retry_at=retry.isoformat(),
        )

    def _schedule_retry(self, key: str, delay: float) -> None:
        self._cancel_retry(key)
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            self._timers[key] = loop.call_later(delay, self.nudge, key)

    def _cancel_retry(self, key: str) -> None:
        handle = self._timers.pop(key, None)
        if handle is not None:
            handle.cancel()
