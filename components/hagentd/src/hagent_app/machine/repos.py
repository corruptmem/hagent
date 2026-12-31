"""The git repositories that a machine registers, and their push
(TASK-241.7, design-machine section 21).

The machine registers a repository through the channel
(``PUT /self/repos/{name}`` with ``{path}``). The app then keeps a mirror of
its ``main`` (``mirror.py``) and pushes the mirror to the remote that the
operator set in the definition (``machine.repos.<name>.remote``) with the
push machinery of ``repos/push.py`` (TASK-66.11). The push
secret never enters the machine.

Rules:

- The name is a slug (``MACHINE_REPO_NAME``). A machine has at most
  ``MAX_MACHINE_REPOS`` repositories (a runaway limit).
- The body of a registration holds only ``path``: the machine cannot set or
  change a remote.
- The registration checks through SFTP that the path holds a ``.git``
  folder (``mirror.read_tip``). Each sync checks it again.
- One sync of a repository runs at a time. Each sync is a task of its own
  (``nudge``). At most ``AGENT_SYNCS`` syncs of one agent and
  ``ALL_SYNCS`` syncs of all agents run at a time, so a slow machine cannot
  hold the syncs of the other agents. A nudge during a sync never spins: the
  task waits for the lock, or the running task syncs once more.
- The poll (``POLL_SECONDS``) nudges each registered repository. The sync
  reads the ref files and copies on a change. ``POST
  /self/repos/{name}/sync`` asks for a sync now. A sync after a failure
  waits for ``retry_at`` of the mirror state.
- The maintenance pass of the push (the public check) has its own timer
  (``MAINTAIN_SECONDS``). It never waits for a sync.
- The machine sees only the code of a sync error and a fixed text. The
  text of git can name paths of the app; it stays in the management view
  and the log.
- The pusher key of a repository is ``<agent ID>/<name>``.
- The **way** of a repository says how ``main`` gets to the app: ``copy`` is all of the
  above, and ``origin`` is the git push of the agent (``origin.py``, TASK-299.1). One
  lock (``_sync_lock``) serves both, so ``main`` has one writer at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import re
import shutil
import sqlite3
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from hagent_app.agents.definition import MACHINE_REPO_NAME, MAX_MACHINE_REPOS
from hagent_app.agents.store import enabled, find_agent
from hagent_app.common.threads import run_to_end
from hagent_app.machine.browse import BrowseError, Reader
from hagent_app.machine.client_dir import CHANNEL_URL
from hagent_app.machine.mirror import Mirror, MirrorError, MirrorState, read_tip
from hagent_app.machine.origin import OriginError, Origins, OriginState, Way
from hagent_app.machine.origin_news import NewsDesk, OriginNews
from hagent_app.machine.releases import TemplateReleases
from hagent_app.repos.git import Git
from hagent_app.repos.push import PushOptions, RemoteChangedError, RemotePusher
from hagent_app.repos.remote import (
    PublicRemote,
    PushSecret,
    PushState,
    RemoteConfig,
    load_state,
)
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.agents.definition import MachineRepoSettings
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

NAME = re.compile(MACHINE_REPO_NAME)
MAX_PATH = 4096
# The time between two reads of the ref files of each repository.
POLL_SECONDS = 60.0
# The time between two maintenance passes of the push (the public check).
MAINTAIN_SECONDS = 3600.0
# The time limit of the check of a registration.
CHECK_SECONDS = 15.0
# The syncs that run at a time: of one agent, and of all agents. Both stay
# below the read places of ``MachineFiles`` (``BrowseLimits``), so a sync
# does not get ``busy`` from the other syncs.
AGENT_SYNCS = 1
ALL_SYNCS = 2
# The fixed text of each sync error code for the machine (``_channel_view``).
_CHANNEL_TEXT = {
    "no_repository": "the path holds no git repository",
    "git_file": "the .git entry is a file; register the folder of the git directory",
    "unsupported_repository": "shallow, reftable and SHA-256 repositories are"
    " not supported",
    "unsupported_head": "HEAD must name refs/heads/main",
    "bad_repository": "the repository has a file that git does not expect",
    "too_large": "the repository is above a limit of the app",
    "changed": "the repository changed during the copy; the app tries again",
    "git_failed": "git refused the copied objects",
    "timeout": "the sync took longer than its limit",
    "read_failed": "the app could not read a file of the machine",
    "no_access": "the app may not read a file of the machine",
    "no_path": "the repository has no path; register it again with its path",
    "busy": "too many reads of the machine run now; the app tries again",
}
_NO_PATH = _CHANNEL_TEXT["no_path"]
_OTHER_TEXT = "the sync failed"
_WAY_COPY = "hagent copies this repository from the machine"
_NO_COPY = "hagent has no copy of this repository yet; try again in a minute"

type Connect = Callable[[str], AbstractAsyncContextManager[Reader]]
type SecretFor = Callable[[str], Awaitable[PushSecret | None]]


class RepoError(Exception):
    """A call that the app refuses. ``code`` is a channel code
    (design-machine section 4.2)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Registration:
    name: str
    # Empty: the machine gave no path, so the app never reads its files.
    path: str
    created_at: str
    updated_at: str


def check_name(name: object) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        msg = "the name takes a-z, 0-9, _ and -, at most 64 characters"
        raise RepoError("bad_request", msg)
    return name


def check_path(path: object) -> str:
    """An absolute path with no ``..`` part."""
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or "\0" in path
        or len(path.encode()) > MAX_PATH
    ):
        msg = "path must be an absolute path"
        raise RepoError("bad_request", msg)
    parts = [p for p in path.split("/") if p not in {"", "."}]
    if ".." in parts:
        msg = "path must not have a part '..'"
        raise RepoError("bad_request", msg)
    return "/" + "/".join(parts)


def _now() -> datetime:
    return datetime.now(UTC)


def _time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


# ------------------------------------------------------------------ rows


def _row(row: sqlite3.Row) -> Registration:
    return Registration(row["name"], row["path"], row["created_at"], row["updated_at"])


def list_repos(conn: sqlite3.Connection, agent_id: str) -> list[Registration]:
    rows = conn.execute(
        "SELECT * FROM machine_repos WHERE agent_id = ? ORDER BY name", (agent_id,)
    ).fetchall()
    return [_row(r) for r in rows]


def all_repos(conn: sqlite3.Connection) -> list[tuple[str, Registration]]:
    rows = conn.execute(
        "SELECT * FROM machine_repos ORDER BY agent_id, name"
    ).fetchall()
    return [(r["agent_id"], _row(r)) for r in rows]


def get_repo(conn: sqlite3.Connection, agent_id: str, name: str) -> Registration | None:
    row = conn.execute(
        "SELECT * FROM machine_repos WHERE agent_id = ? AND name = ?",
        (agent_id, name),
    ).fetchone()
    return None if row is None else _row(row)


def put_repo(
    conn: sqlite3.Connection, agent_id: str, name: str, path: str | None, now: str
) -> tuple[Registration, bool]:
    """Insert or change a registration. Return it and whether it is new. With no
    ``path``, an old registration keeps its path: only the operator ends a copy.
    Raise ``RepoError`` above ``MAX_MACHINE_REPOS``."""
    with transaction(conn):
        old = get_repo(conn, agent_id, name)
        if path is None:
            path = "" if old is None else old.path
        if old is None:
            (count,) = conn.execute(
                "SELECT count(*) FROM machine_repos WHERE agent_id = ?", (agent_id,)
            ).fetchone()
            if count >= MAX_MACHINE_REPOS:
                msg = f"a machine has at most {MAX_MACHINE_REPOS} repositories"
                raise RepoError("too_large", msg)
            conn.execute(
                "INSERT INTO machine_repos (agent_id, name, path, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?)",
                (agent_id, name, path, now, now),
            )
            return Registration(name, path, now, now), True
        if old.path == path:
            return old, False
        conn.execute(
            "UPDATE machine_repos SET path = ?, updated_at = ?"
            " WHERE agent_id = ? AND name = ?",
            (path, now, agent_id, name),
        )
        return Registration(name, path, old.created_at, now), False


def delete_repo(conn: sqlite3.Connection, agent_id: str, name: str) -> bool:
    with transaction(conn):
        cursor = conn.execute(
            "DELETE FROM machine_repos WHERE agent_id = ? AND name = ?",
            (agent_id, name),
        )
        return cursor.rowcount > 0


# ---------------------------------------------------------------- pusher


def key_of(agent_id: str, name: str) -> str:
    return f"{agent_id}/{name}"


def _split(key: str) -> tuple[str, str]:
    agent_id, _, name = key.partition("/")
    return agent_id, name


class _Source:
    """The mirrors as a push source of ``RemotePusher`` (``PushSource``)."""

    def __init__(self, mirror: Mirror, locks: Callable[[str], asyncio.Lock]) -> None:
        self._mirror = mirror
        self._locks = locks

    @property
    def root(self) -> Path:
        return self._mirror.root

    def git(self, key: str) -> Git:
        paths = self._mirror.paths(*_split(key))
        return Git(paths.mirror, paths.home)

    def lock(self, key: str) -> asyncio.Lock:
        return self._locks(key)


# --------------------------------------------------------------- service


async def _no_secret(_url: str) -> PushSecret | None:
    return None


class MachineRepos:
    """The registered repositories of the machines, their mirrors and their
    push. ``connect`` opens a read connection to the machine of an agent
    (``MachineFiles.reader``). ``secret_for`` gives the push secret of a
    remote URL (the GitHub App, ``GitHubComponent.push_secret_for``)."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        db: Database,
        mirror: Mirror,
        connect: Connect,
        *,
        secret_for: Callable[[], SecretFor] = lambda: _no_secret,
        push_options: PushOptions | None = None,
        poll_seconds: float = POLL_SECONDS,
        maintain_seconds: float = MAINTAIN_SECONDS,
        clock: Callable[[], datetime] = _now,
        resting: Callable[[], bool] = lambda: False,
        news: NewsDesk | None = None,
    ) -> None:
        self._db = db
        self.mirror = mirror
        self._connect = connect
        self._secret_for = secret_for
        self._poll_seconds = poll_seconds
        self._maintain_seconds = maintain_seconds
        self._clock = clock
        # The maintenance mode is on: no fetch that nobody asked for.
        self._resting = resting
        self._remotes: dict[str, dict[str, RemoteConfig]] = {}
        # The number of the changes of the remote or of the way of each key.
        self._changes: Counter[str] = Counter()
        # The keys whose change waits for the ref lock.
        self._changing: set[str] = set()
        # The repositories with the way ``origin`` of each agent whose definition the
        # app read. Before that, no origin works: the app does not know the remote yet.
        self._origin_names: dict[str, frozenset[str]] = {}
        self._ref_locks: dict[str, asyncio.Lock] = {}
        self._registrations: WeakValueDictionary[str, asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._sync_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()
        # The operator asked for a fetch of these origins.
        self._fetch_now: set[str] = set()
        self._agent_slots: dict[str, asyncio.Semaphore] = {}
        self._all_slots = asyncio.Semaphore(ALL_SYNCS)
        self.pusher = RemotePusher(
            _Source(mirror, self._ref_lock),
            remote=self._remote_of,
            secret=self._secret_of,
            options=push_options,
            clock=clock,
            label="repository",
            pushes=lambda key: not self._is_origin(key),
            number=lambda key: self._changes.get(key, 0),
        )
        self.origins = Origins(
            mirror,
            secret=self._secret_of,
            pusher=self.pusher,
            changing=lambda key: key in self._changing,
            options=push_options,
            clock=clock,
        )
        # The app sets it after its start (``component.py``).
        self.releases: TemplateReleases | None = None
        self.news = None if news is None else OriginNews(self.origins, news)

    # -------------------------------------------------------- remotes

    async def set_remotes(
        self, agent_id: str, repos: Mapping[str, MachineRepoSettings]
    ) -> None:
        """Keep the remotes and the ways of the definition of ``agent_id``. A new or
        changed remote gets a push now, or a fetch with the way ``origin``. The change
        waits for the ref lock of each changed repository, never for the network. So no
        ref moves and no push starts at the same time (``RemotePusher.holding``). One
        call of an agent runs at a time."""
        found = {
            name: RemoteConfig(s.remote.url, s.remote.push, s.remote.allow_public)
            for name, s in repos.items()
            if s.remote is not None
        }
        old = self._remotes.get(agent_id, {})
        ways = frozenset(name for name, s in repos.items() if s.way == "origin")
        before = self._origin_names.get(agent_id)
        keys = sorted(
            key_of(agent_id, name)
            for name in {*old, *found, *ways, *(before or ())}
            if old.get(name) != found.get(name)
            or (name in ways) != (name in (before or ()))
        )
        self._changing.update(keys)
        try:
            async with contextlib.AsyncExitStack() as held:
                for key in keys:
                    await held.enter_async_context(self._ref_lock(key))
                if found:
                    self._remotes[agent_id] = found
                else:
                    self._remotes.pop(agent_id, None)
                self._origin_names[agent_id] = ways
                self._changes.update(keys)
        finally:
            self._changing.difference_update(keys)
        for name, config in found.items():
            if old.get(name) != config:
                self.pusher.nudge(key_of(agent_id, name))
        # At the start of the app: each origin waited for this.
        changed = ways ^ (before or frozenset())
        changed |= {n for n in ways if old.get(n) != found.get(n)}
        for name in changed:
            self.nudge(agent_id, name)

    def _is_origin(self, key: str) -> bool:
        """The operator chose the way ``origin``."""
        agent_id, name = _split(key)
        return name in self._origin_names.get(agent_id, frozenset())

    def way(self, agent_id: str, reg: Registration) -> Way:
        """How ``main`` gets to the app. With no choice of the operator it is ``copy``,
        but a repository with no path and no remote has nothing to copy. With a remote,
        only the operator opens the origin: it shows each branch of the remote."""
        key = key_of(agent_id, reg.name)
        if self._is_origin(key) or (not reg.path and self._remote_of(key) is None):
            return "origin"
        return "copy"

    @contextlib.asynccontextmanager
    async def origin(self, agent_id: str, name: str) -> AsyncIterator[str]:
        """The key of a repository that is a git origin, with its lock. Raise
        ``RepoError``."""
        async with self.store(agent_id, name) as (key, way):
            if way == "copy":
                raise RepoError("way_copy", _WAY_COPY)
            yield key

    @contextlib.asynccontextmanager
    async def store(self, agent_id: str, name: str) -> AsyncIterator[tuple[str, Way]]:
        """The key and the way of a repository, with its lock. With the way ``copy``,
        hagent has a copy already. Raise ``RepoError``."""
        await self.registered(agent_id, name)
        key = key_of(agent_id, name)
        async with self._sync_lock(key):
            # The wait can be long.
            way = self.way(agent_id, await self.registered(agent_id, name))
            if way == "copy" and self.mirror.state(agent_id, name).commit is None:
                raise RepoError("not_ready", _NO_COPY)
            yield key, way

    async def agent_on(self, agent_id: str) -> bool:
        return await self._db.run(lambda c: enabled(c, agent_id))

    async def registered(self, agent_id: str, name: str) -> Registration:
        found = (
            await self._db.run(lambda c: get_repo(c, agent_id, name))
            if NAME.fullmatch(name)
            else None
        )
        if found is None:
            raise RepoError("not_found", "you registered no repository with this name")
        if agent_id not in self._origin_names:
            raise RepoError("not_ready", "the app is starting; try again")
        return found

    def _remote_of(self, key: str) -> RemoteConfig | None:
        agent_id, name = _split(key)
        return self._remotes.get(agent_id, {}).get(name)

    async def _secret_of(self, key: str) -> PushSecret | None:
        config = self._remote_of(key)
        if config is None:
            return None
        return await self._secret_for()(config.url)

    def _ref_lock(self, key: str) -> asyncio.Lock:
        return self._ref_locks.setdefault(key, asyncio.Lock())

    def _registration_lock(self, key: str) -> asyncio.Lock:
        """Serialize changes to one registration independently of mirror work."""
        return self._registrations.setdefault(key, asyncio.Lock())

    def _sync_lock(self, key: str) -> asyncio.Lock:
        return self._sync_locks.setdefault(key, asyncio.Lock())

    async def forget(self, agent_id: str) -> None:
        """The agent is gone (its rows went with it): drop its remotes, stop
        its syncs and pushes, then delete its mirrors. The delete runs under
        each sync lock and ref lock of the agent, so no running step writes
        the folder again."""
        for name in self._remotes.pop(agent_id, {}):
            self._changes[key_of(agent_id, name)] += 1
        self._origin_names.pop(agent_id, None)
        prefix = key_of(agent_id, "")
        keys = {
            k
            for k in (*self._tasks, *self._sync_locks, *self._ref_locks)
            if k.startswith(prefix)
        }
        tasks = [t for k in keys if (t := self._tasks.pop(k, None)) is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        for key in keys:
            await self.pusher.forget(key)
        async with contextlib.AsyncExitStack() as held:
            for key in sorted(keys):
                await held.enter_async_context(self._sync_lock(key))
                await held.enter_async_context(self._ref_lock(key))
            await asyncio.to_thread(self.mirror.remove_agent, agent_id)
        for key in keys:
            self._sync_locks.pop(key, None)
            self._ref_locks.pop(key, None)
            self._again.discard(key)
            self.origins.forget(key)
        self._agent_slots.pop(agent_id, None)

    async def sweep(self) -> None:
        """At start: delete each mirror folder that has no registration (an
        agent deleted while a sync ran, or before this check existed)."""
        found = await self._db.run(all_repos)
        known = {key_of(agent_id, reg.name) for agent_id, reg in found}
        for key in await asyncio.to_thread(self.mirror.folders):
            if key in known:
                continue
            agent_id, name = _split(key)
            async with self._sync_lock(key):
                again = await self._db.run(
                    functools.partial(get_repo, agent_id=agent_id, name=name)
                )
                if again is None:
                    _LOG.info("machine repository %s: no registration; removed", key)
                    await asyncio.to_thread(self.mirror.remove, agent_id, name)
            self._sync_locks.pop(key, None)
        await asyncio.to_thread(self.mirror.remove_empty)

    # -------------------------------------------------------- channel

    async def register(
        self, agent_id: str, name: object, body: object
    ) -> tuple[dict[str, Any], bool]:
        """``PUT /self/repos/{name}``. Raise ``RepoError``."""
        name = check_name(name)
        if not isinstance(body, dict) or not set(body) <= {"path"}:
            msg = (
                "the body takes only {path}; the operator sets the remote of a "
                "repository in the management UI"
            )
            raise RepoError("bad_request", msg)
        path = None
        if "path" in body:
            path = check_path(body["path"])
            await self._check(agent_id, path)
        now = self._clock().isoformat()
        async with self._registration_lock(key_of(agent_id, name)):
            found, new = await self._db.run(
                lambda c: put_repo(c, agent_id, name, path, now)
            )
            self.nudge(agent_id, name)
        return self._channel_view(agent_id, found), new

    async def _check(self, agent_id: str, path: str) -> None:
        try:
            async with (
                asyncio.timeout(CHECK_SECONDS),
                self._connect(agent_id) as reader,
            ):
                await read_tip(reader, path.encode(), self.mirror.limits)
        except MirrorError as err:
            raise RepoError("bad_request", f"{err.code}: {err.message}") from None
        except BrowseError as err:
            raise RepoError("upstream_error", err.message) from None
        except TimeoutError:
            msg = "the check of the repository took too long"
            raise RepoError("upstream_error", msg) from None

    async def unregister(self, agent_id: str, name: object) -> None:
        """``DELETE /self/repos/{name}``: the registration and its mirror
        go. The push state goes with the mirror."""
        name = check_name(name)
        key = key_of(agent_id, name)
        if await self._db.run(lambda c: get_repo(c, agent_id, name)) is None:
            raise RepoError("not_found", "no repository with this name")
        async with self._sync_lock(key), self._registration_lock(key):
            removed = await self._db.run(lambda c: delete_repo(c, agent_id, name))
            if not removed:
                raise RepoError("not_found", "no repository with this name")
            task = self._tasks.pop(key, None)
            if task is not None:
                task.cancel()
                await asyncio.wait([task])
            self._again.discard(key)
            await self.pusher.forget(key)
            async with self._ref_lock(key):
                await asyncio.to_thread(self.mirror.remove, agent_id, name)
            if key not in self._changing:
                self._ref_locks.pop(key, None)
            self.origins.forget(key)

    async def channel_list(self, agent_id: str) -> list[dict[str, Any]]:
        found = await self._db.run(lambda c: list_repos(c, agent_id))
        return [self._channel_view(agent_id, r) for r in found]

    async def channel_get(self, agent_id: str, name: object) -> dict[str, Any]:
        name = check_name(name)
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            raise RepoError("not_found", "no repository with this name")
        return self._channel_view(agent_id, found)

    def _channel_view(self, agent_id: str, reg: Registration) -> dict[str, Any]:
        """The view of the machine: the mirror state, not the remote."""
        state = self.mirror.state(agent_id, reg.name)
        way = self.way(agent_id, reg)
        error = channel_error(state.error)
        if way == "origin":
            fault = self.origins.state(key_of(agent_id, reg.name)).error
            error = None if fault is None else OriginError.of(fault)
        return {
            "name": reg.name,
            "path": reg.path or None,
            "way": way,
            "origin": origin_url(reg.name) if way == "origin" else None,
            "mirrored": state.commit,
            "mirrored_at": state.mirrored_at,
            "diverged": state.diverged,
            "error": error,
        }

    async def ask_sync(self, agent_id: str, name: object) -> dict[str, Any]:
        """``POST /self/repos/{name}/sync``: a sync soon (a nudge)."""
        name = check_name(name)
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            raise RepoError("not_found", "no repository with this name")
        self.nudge(agent_id, name)
        return {"name": name, "queued": True}

    # ----------------------------------------------------------- sync

    def nudge(self, agent_id: str, name: str) -> None:
        """Start a sync of the repository soon. It must not block. A nudge
        while the task of the repository runs asks it for one more sync."""
        key = key_of(agent_id, name)
        task = self._tasks.get(key)
        if task is not None and not task.done():
            self._again.add(key)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._run(agent_id, name))
        self._tasks[key] = task
        task.add_done_callback(lambda done: self._done(key, done))

    def _done(self, key: str, task: asyncio.Task[None]) -> None:
        if self._tasks.get(key) is task:
            del self._tasks[key]

    def _agent_slot(self, agent_id: str) -> asyncio.Semaphore:
        return self._agent_slots.setdefault(agent_id, asyncio.Semaphore(AGENT_SYNCS))

    async def _run(self, agent_id: str, name: str) -> None:
        """The syncs of one nudge. It waits for the lock and the slots (it
        never spins). A nudge that comes before the sync starts is part of
        this sync; one that comes during it gives one more sync."""
        key = key_of(agent_id, name)
        while True:
            try:
                if not await self._sync_origin(agent_id, name):
                    async with (
                        self._sync_lock(key),
                        self._agent_slot(agent_id),
                        self._all_slots,
                    ):
                        self._again.discard(key)
                        await self._sync(agent_id, name)
            except Exception:
                _LOG.exception("machine repository %s: the sync failed", key)
            for step in (self._offer, self._tell):
                try:
                    await step(agent_id, name)
                except RepoError:
                    # The registration went, or the app starts.
                    pass
                except (OriginError, MirrorError) as err:
                    _LOG.warning("machine repository %s: no news: %s", key, err)
                except Exception:
                    _LOG.exception("machine repository %s: the news failed", key)
            if key not in self._again:
                return

    async def _offer(self, agent_id: str, name: str) -> None:
        """Give the agent a newer release of its template as a branch."""
        if self.releases is None or self._resting():
            return
        await self.registered(agent_id, name)
        key = key_of(agent_id, name)
        if (release := await self.releases.newest(agent_id, key)) is not None:
            async with self._sync_lock(key):
                await self.releases.offer(key, self.pusher.revision(key), release)

    async def _tell(self, agent_id: str, name: str) -> None:
        """Tell the agent what other writers changed, when it is time."""
        key = key_of(agent_id, name)
        if self.news is None or self._resting() or not self.news.due(key):
            return
        reg = await self.registered(agent_id, name)
        async with self._sync_lock(key):
            copy = self.way(agent_id, reg) == "copy"
            facts = {
                "repository": name,
                "path": reg.path or None,
                "origin": origin_url(name),
            }
            await self.news.look(
                agent_id, key, self.pusher.revision(key), facts, copy=copy
            )

    async def _sync_origin(self, agent_id: str, name: str) -> bool:
        """The sync of a repository with the way ``origin``: a fetch from the remote
        when it is time. False: the way is ``copy``. It takes no place of the copies:
        a git command of the agent must not wait for the copies of other machines."""
        key = key_of(agent_id, name)
        revision = self.pusher.revision(key)
        now = False
        try:
            async with self.origin(agent_id, name):
                self._again.discard(key)
                path = self.mirror.paths(agent_id, name).quarantine
                await run_to_end(functools.partial(_rmtree, path))
                now = key in self._fetch_now
                self._fetch_now.discard(key)
                if now:
                    await self.origins.refresh(key, revision, again=True)
                elif not self._resting():
                    await self.origins.idle_refresh(key, revision)
        except OriginError as err:
            if err.code == "remote_changed":
                # Once more, with the remote of now.
                self._again.add(key)
                if now:
                    self._fetch_now.add(key)
        except RepoError as err:
            if err.code == "way_copy" or (
                err.code == "not_ready" and await self._stored_copy(agent_id, name)
            ):
                return False
            self._again.discard(key)
        return True

    async def _stored_copy(self, agent_id: str, name: str) -> bool:
        """The app starts, and ``set_remotes`` did not run yet. A copy can go on. An
        origin waits: the app does not know its remote, and a copy would write over
        its ``main``."""
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        agent = await self._db.run(lambda c: find_agent(c, agent_id))
        if found is None or agent is None or not found.path:
            return False
        settings = agent.definition.machine.repos.get(name)
        return settings is None or settings.way == "copy"

    async def sync(self, agent_id: str, name: str) -> MirrorState | None:
        """One sync of the repository now, unless one runs or its retry
        time is not there. Return the new state, or ``None`` with no sync.
        The poll and the nudges use ``nudge``; this is for tests."""
        lock = self._sync_lock(key_of(agent_id, name))
        if lock.locked():
            return None
        async with lock:
            return await self._sync(agent_id, name)

    async def _sync(  # noqa: PLR0911 - a return for each end
        self, agent_id: str, name: str
    ) -> MirrorState | None:
        """One sync. The caller holds the sync lock of the repository."""
        key = key_of(agent_id, name)
        revision = self.pusher.revision(key)
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            return None
        if self.way(agent_id, found) == "origin":
            return None
        if agent_id in self._origin_names:
            await self.origins.leave(key)
        state = await asyncio.to_thread(self.mirror.state, agent_id, name)
        if not found.path:
            return await self._failed(agent_id, name, f"no_path: {_NO_PATH}")
        retry = _time(state.retry_at)
        if retry is not None and self._clock() < retry:
            return None
        before = state.commit
        try:
            async with (
                asyncio.timeout(self.mirror.limits.sync_seconds),
                self._connect(agent_id) as reader,
            ):
                state = await self.mirror.sync(
                    reader,
                    agent_id,
                    name,
                    found.path.encode(),
                    functools.partial(self.pusher.holding, key, revision),
                )
        except RemoteChangedError:
            # Once more, with the way of now.
            self._again.add(key)
            return None
        except BrowseError as err:
            if err.code == "machine_not_running":
                return None
            state = await self._failed(agent_id, name, f"{err.code}: {err.message}")
        except TimeoutError:
            state = await self._failed(
                agent_id, name, "timeout: the sync took longer than its limit"
            )
        if state.commit is not None and (state.commit != before or state.error is None):
            # The pusher does nothing when the remote has the commit.
            self.pusher.nudge(key)
        return state

    async def _failed(self, agent_id: str, name: str, text: str) -> MirrorState:
        def write() -> MirrorState:
            state = self.mirror.state(agent_id, name)
            state = self.mirror.failed(state, text)
            self.mirror.save(agent_id, name, state)
            return state

        return await asyncio.to_thread(write)

    # ----------------------------------------------------------- poll

    async def run(self) -> None:
        """At start the sweep of old folders. Then two timers: each
        ``poll_seconds`` a nudge of each registered repository, and each
        ``maintain_seconds`` the maintenance pass of the push. The pass
        never waits for a sync."""
        try:
            await self.origins.prepare()
            await self.sweep()
        except Exception:
            _LOG.exception("the sweep of machine repository folders failed")
        async with asyncio.TaskGroup() as group:
            group.create_task(self._poll_loop())
            group.create_task(self._maintain_loop())

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception:
                _LOG.exception("the poll of machine repositories failed")
            await asyncio.sleep(self._poll_seconds)

    async def _maintain_loop(self) -> None:
        while True:
            try:
                await self.maintain()
            except Exception:
                _LOG.exception("the push maintenance of machine repositories failed")
            await asyncio.sleep(self._maintain_seconds)

    async def poll(self) -> None:
        """A nudge of each registered repository. It does not wait for the
        syncs."""
        found = await self._db.run(all_repos)
        for agent_id, reg in found:
            self.nudge(agent_id, reg.name)

    async def maintain(self) -> None:
        """The maintenance pass of the push (the public check) of each
        repository with a remote."""
        found = await self._db.run(all_repos)
        for agent_id, reg in found:
            key = key_of(agent_id, reg.name)
            if self._remote_of(key) is not None:
                await self.pusher.maintain(key)

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        await self.pusher.stop()

    async def idle(self) -> None:
        """Wait until no sync and no push runs. For tests."""
        while any(not t.done() for t in self._tasks.values()):
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        await self.pusher.idle()

    # ------------------------------------------------------ management

    async def view(self, agent_id: str) -> list[dict[str, Any]]:
        """The repositories of an agent for the management UI: the
        registration, the mirror, the remote and the push state."""
        found = await self._db.run(lambda c: list_repos(c, agent_id))
        out: list[dict[str, Any]] = []
        for reg in found:
            key = key_of(agent_id, reg.name)
            state = await asyncio.to_thread(self.mirror.state, agent_id, reg.name)
            remote = self._remote_of(key)
            push = await asyncio.to_thread(self._push_state, agent_id, reg.name)
            out.append(
                {
                    "name": reg.name,
                    "path": reg.path or None,
                    "registered_at": reg.created_at,
                    "way": self.way(agent_id, reg),
                    "origin": _origin_view(
                        reg.name, await asyncio.to_thread(self.origins.state, key)
                    )
                    if self.way(agent_id, reg) == "origin"
                    else None,
                    "mirror": {
                        "commit": state.commit,
                        "mirrored_at": state.mirrored_at,
                        "machine_commit": state.machine_commit,
                        "seen_at": state.seen_at,
                        "diverged": state.diverged,
                        "error": state.error,
                        "retry_at": state.retry_at,
                    },
                    "remote": None
                    if remote is None
                    else {
                        "url": remote.url,
                        "push": remote.push,
                        "allow_public": remote.allow_public,
                    },
                    "push": _push_view(push, remote),
                    "template": await self._template_view(key),
                }
            )
        return out

    async def _template_view(self, key: str) -> dict[str, Any] | None:
        if self.releases is None:
            return None
        try:
            return await self.releases.view(key)
        except MirrorError as err:
            _LOG.warning("machine repository %s: no template: %s", key, err)
            return None

    async def public_remotes(self, agent_id: str) -> list[PublicRemote]:
        """The remotes of an agent that are public, by the last check. Only a
        remote with push on: the app does not check another one."""
        remotes = sorted(self._remotes.get(agent_id, {}).items())
        pushed = [(name, config) for name, config in remotes if config.push]
        if not pushed:
            return []

        def read() -> list[PublicRemote]:
            found: list[PublicRemote] = []
            for name, config in pushed:
                state = self._push_state(agent_id, name)
                if state is None or state.url != config.url:
                    continue
                if state.visibility == "public":
                    found.append(
                        PublicRemote(
                            name,
                            config.url,
                            config.allow_public,
                            state.changed_at,
                            state.warn_at,
                        )
                    )
            return found

        return await asyncio.to_thread(read)

    def _push_state(self, agent_id: str, name: str) -> PushState | None:
        git_dir = self.mirror.paths(agent_id, name).mirror
        if not git_dir.is_dir():
            return None
        return load_state(git_dir)

    async def sync_now(self, agent_id: str, name: str) -> None:
        """The operator asks for a sync now: the retry wait ends, and a public
        remote is checked again. With the way ``origin``, a fetch from the remote. The
        app then also sends ``main`` to a remote that has none."""
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            raise RepoError("not_found", "no repository with this name")
        if self.way(agent_id, found) == "origin":
            self._fetch_now.add(key_of(agent_id, name))
            self.nudge(agent_id, name)
            return

        def clear() -> None:
            state = self.mirror.state(agent_id, name)
            if state.retry_at is not None:
                self.mirror.save(agent_id, name, state.but(retry_at=None))

        await asyncio.to_thread(clear)
        self.pusher.recheck(key_of(agent_id, name))
        self.nudge(agent_id, name)

    async def compare_origin(self, agent_id: str, name: str) -> dict[str, Any]:
        """What a change to the way ``origin`` does to ``main``. It changes nothing.
        Raise ``RepoError`` or ``OriginError``."""
        revision = self.pusher.revision(key_of(agent_id, name))
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            raise RepoError("not_found", "no repository with this name")
        key = key_of(agent_id, name)
        async with self._sync_lock(key):
            return await self.origins.compare(key, revision)

    async def accept_origin(
        self, agent_id: str, name: str, url: str, commit: str, store: str
    ) -> None:
        """The operator agrees that ``commit`` of the remote replaces ``store``, the
        ``main`` of the app. Raise ``RepoError`` or ``OriginError``."""
        revision = self.pusher.revision(key_of(agent_id, name))
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            raise RepoError("not_found", "no repository with this name")
        key = key_of(agent_id, name)
        async with self._sync_lock(key):
            if not await self.origins.accept(key, revision, url, commit, store):
                msg = "main or the remote changed after the check; check it again"
                raise RepoError("conflict", msg)
        self.nudge(agent_id, name)


def origin_url(name: str) -> str:
    """The address of ``origin`` in the machine."""
    return f"{CHANNEL_URL}/git/{name}.git"


def _rmtree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _origin_view(name: str, state: OriginState) -> dict[str, Any]:
    return {
        "address": origin_url(name),
        "fetched_at": state.fetched_at,
        "branches": state.branches,
        "skipped": state.skipped,
        "no_main": state.no_main,
        "beside_main": state.beside_main,
        "other_history": state.other,
        "other_store": state.other_store,
        "replaced": state.replaced,
        "replaced_at": state.replaced_at,
        "error": state.error,
        "retry_at": state.retry_at,
        "push_error": state.push_error,
        "push_error_at": state.push_error_at,
    }


def channel_error(error: str | None) -> str | None:
    """The sync error for the machine: its code and a fixed text."""
    if error is None:
        return None
    code = error.partition(":")[0].strip()
    if code in _CHANNEL_TEXT:
        return f"{code}: {_CHANNEL_TEXT[code]}"
    return f"failed: {_OTHER_TEXT}"


def _push_view(state: PushState | None, remote: RemoteConfig | None) -> dict[str, Any]:
    """The push state for the UI, for the current remote only."""
    if remote is None or state is None or state.url != remote.url:
        return {
            "pushed": None,
            "pushed_at": None,
            "error": None,
            "retry_at": None,
            "visibility": None,
            "checked_at": None,
        }
    return {
        "pushed": state.pushed,
        "pushed_at": state.pushed_at,
        "error": state.error,
        "retry_at": state.retry_at,
        # With push off, no check runs: an old result must not stay.
        "visibility": state.visibility if remote.push else None,
        "checked_at": state.checked_at,
    }
