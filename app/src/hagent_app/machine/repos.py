"""The git repositories that a machine registers, and their push
(TASK-241.7, design-machine section 21).

The machine registers a repository through the channel
(``PUT /self/repos/{name}`` with ``{path}``). The app then keeps a mirror of
its ``main`` (``mirror.py``) and pushes the mirror to the remote that the
operator set in the definition (``machine.repos.<name>.remote``) with the
push machinery of code agents (``repos/push.py``, TASK-66.11). The push
secret never enters the machine.

Rules:

- The name is a slug (``MACHINE_REPO_NAME``). A machine has at most
  ``MAX_MACHINE_REPOS`` repositories (a runaway limit).
- The body of a registration holds only ``path``: the machine cannot set or
  change a remote.
- The registration checks through SFTP that the path holds a ``.git``
  folder (``mirror.read_tip``). Each sync checks it again.
- One sync of a repository runs at a time. The poll (``POLL_SECONDS``)
  reads the ref files of each registered repository of a running machine,
  and syncs on a change. ``POST /self/repos/{name}/sync`` asks for a sync
  now. A sync after a failure waits for ``retry_at`` of the mirror state.
- The pusher key of a repository is ``<agent ID>/<name>``. The push has no
  brain branch.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.agents.definition import MACHINE_REPO_NAME, MAX_MACHINE_REPOS
from hagent_app.machine.browse import BrowseError, Reader
from hagent_app.machine.mirror import Mirror, MirrorError, MirrorState, read_tip
from hagent_app.repos.git import Git
from hagent_app.repos.push import PushOptions, RemotePusher
from hagent_app.repos.remote import PushSecret, PushState, RemoteConfig, load_state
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
    conn: sqlite3.Connection, agent_id: str, name: str, path: str, now: str
) -> tuple[Registration, bool]:
    """Insert or change a registration. Return it and whether it is new.
    Raise ``RepoError`` above ``MAX_MACHINE_REPOS``."""
    with transaction(conn):
        old = get_repo(conn, agent_id, name)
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


@dataclass(frozen=True, slots=True)
class _Paths:
    git_dir: Path
    brain_dir: Path


def key_of(agent_id: str, name: str) -> str:
    return f"{agent_id}/{name}"


def _split(key: str) -> tuple[str, str]:
    agent_id, _, name = key.partition("/")
    return agent_id, name


class _Source:
    """The mirrors as a push source of ``RemotePusher`` (``PushSource``).
    A mirror has no brain branch: ``brain_dir`` never exists."""

    def __init__(self, mirror: Mirror, locks: Callable[[str], asyncio.Lock]) -> None:
        self._mirror = mirror
        self._locks = locks

    @property
    def root(self) -> Path:
        return self._mirror.root

    def paths(self, agent_id: str) -> _Paths:
        paths = self._mirror.paths(*_split(agent_id))
        return _Paths(paths.mirror, paths.folder / "no-brain")

    def git(self, agent_id: str) -> Git:
        paths = self._mirror.paths(*_split(agent_id))
        return Git(paths.mirror, paths.home, paths.home, bare=True)

    def brain_git(self, agent_id: str) -> Git:
        return self.git(agent_id)

    def lock(self, agent_id: str) -> asyncio.Lock:
        return self._locks(agent_id)

    async def brain_head(self, agent_id: str) -> str | None:
        del agent_id
        return None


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
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._db = db
        self.mirror = mirror
        self._connect = connect
        self._secret_for = secret_for
        self._poll_seconds = poll_seconds
        self._clock = clock
        self._remotes: dict[str, dict[str, RemoteConfig]] = {}
        self._ref_locks: dict[str, asyncio.Lock] = {}
        self._sync_locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()
        self._maintained: datetime | None = None
        self.pusher = RemotePusher(
            _Source(mirror, self._ref_lock),
            remote=self._remote_of,
            secret=self._secret_of,
            options=push_options,
            clock=clock,
        )

    # -------------------------------------------------------- remotes

    def set_remotes(
        self, agent_id: str, repos: Mapping[str, MachineRepoSettings]
    ) -> None:
        """Keep the remotes of the definition of ``agent_id``. A new or
        changed remote gets a push now."""
        found = {
            name: RemoteConfig(s.remote.url, s.remote.push, s.remote.allow_public)
            for name, s in repos.items()
            if s.remote is not None
        }
        old = self._remotes.get(agent_id, {})
        if found:
            self._remotes[agent_id] = found
        else:
            self._remotes.pop(agent_id, None)
        for name, config in found.items():
            if old.get(name) != config:
                self.pusher.nudge(key_of(agent_id, name))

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

    def _sync_lock(self, key: str) -> asyncio.Lock:
        return self._sync_locks.setdefault(key, asyncio.Lock())

    async def forget(self, agent_id: str) -> None:
        """The agent is gone: drop its remotes and its mirrors."""
        self._remotes.pop(agent_id, None)
        await asyncio.to_thread(self.mirror.remove_agent, agent_id)

    # -------------------------------------------------------- channel

    async def register(
        self, agent_id: str, name: object, body: object
    ) -> tuple[dict[str, Any], bool]:
        """``PUT /self/repos/{name}``. Raise ``RepoError``."""
        name = check_name(name)
        if not isinstance(body, dict) or set(body) != {"path"}:
            msg = (
                "the body takes only {path}; the operator sets the remote of a "
                "repository in the management UI"
            )
            raise RepoError("bad_request", msg)
        path = check_path(body["path"])
        await self._check(agent_id, path)
        now = self._clock().isoformat()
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
        async with self._sync_lock(key):
            removed = await self._db.run(lambda c: delete_repo(c, agent_id, name))
            if not removed:
                raise RepoError("not_found", "no repository with this name")
            await asyncio.to_thread(self.mirror.remove, agent_id, name)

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
        return {
            "name": reg.name,
            "path": reg.path,
            "mirrored": state.commit,
            "mirrored_at": state.mirrored_at,
            "diverged": state.diverged,
            "error": state.error,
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
        """Start a sync of the repository soon. It must not block."""
        key = key_of(agent_id, name)
        task = self._tasks.get(key)
        if task is not None and not task.done():
            self._again.add(key)
            return
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            self._tasks[key] = loop.create_task(self._run(agent_id, name))

    async def _run(self, agent_id: str, name: str) -> None:
        key = key_of(agent_id, name)
        while True:
            self._again.discard(key)
            try:
                await self.sync(agent_id, name)
            except Exception:
                _LOG.exception("machine repository %s: the sync failed", key)
            if key not in self._again:
                return

    async def sync(self, agent_id: str, name: str) -> MirrorState | None:
        """One sync of the repository, unless one runs or its retry time is
        not there. Return the new state, or ``None`` with no sync."""
        key = key_of(agent_id, name)
        lock = self._sync_lock(key)
        if lock.locked():
            self._again.add(key)
            return None
        async with lock:
            found = await self._db.run(lambda c: get_repo(c, agent_id, name))
            if found is None:
                return None
            state = await asyncio.to_thread(self.mirror.state, agent_id, name)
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
                        self._ref_lock(key),
                    )
            except BrowseError as err:
                if err.code == "machine_not_running":
                    return None
                state = await self._failed(agent_id, name, f"{err.code}: {err.message}")
            except TimeoutError:
                state = await self._failed(
                    agent_id, name, "timeout: the sync took longer than its limit"
                )
            if state.commit is not None and (
                state.commit != before or state.error is None
            ):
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
        """The poll: each ``poll_seconds``, a sync of each registered
        repository, and each hour the maintenance pass of the push."""
        while True:
            try:
                await self.poll()
            except Exception:
                _LOG.exception("the poll of machine repositories failed")
            await asyncio.sleep(self._poll_seconds)

    async def poll(self) -> None:
        found = await self._db.run(all_repos)
        for agent_id, reg in found:
            await self.sync(agent_id, reg.name)
        now = self._clock()
        if (
            self._maintained is None
            or (now - self._maintained).total_seconds() >= MAINTAIN_SECONDS
        ):
            self._maintained = now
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
                    "path": reg.path,
                    "registered_at": reg.created_at,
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
                }
            )
        return out

    def _push_state(self, agent_id: str, name: str) -> PushState | None:
        git_dir = self.mirror.paths(agent_id, name).mirror
        if not git_dir.is_dir():
            return None
        return load_state(git_dir)

    async def sync_now(self, agent_id: str, name: str) -> None:
        """The operator asks for a sync now: the retry wait ends."""
        found = await self._db.run(lambda c: get_repo(c, agent_id, name))
        if found is None:
            raise RepoError("not_found", "no repository with this name")

        def clear() -> None:
            state = self.mirror.state(agent_id, name)
            if state.retry_at is not None:
                self.mirror.save(agent_id, name, state.but(retry_at=None))

        await asyncio.to_thread(clear)
        self.nudge(agent_id, name)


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
        "visibility": state.visibility,
        "checked_at": state.checked_at,
    }
