"""The branches of the connected programs (TASK-299.2, design-machine section 21.10).

Terms:

- **Branch of a program**: a program pushes ``fix``, and the agent sees
  ``program/<program>/fix`` of its origin. ``<program>`` is the name of the program and
  the start of the ID of its access, so no two programs share it.
- **Store**: the repository of the app behind the origin of the agent
  (``machine/origin.py``). It decides about each branch.
- **View**: a bare repository with what one program sees: ``main`` (with the permission
  ``read``) and its own branches, with their short names. The app makes it from the
  store, and can delete it at each time.

Rules:

- With protocol v2, ``git upload-pack`` gives each object of a repository whose ID the
  client knows, also one that no ref reaches. A push can also name such an object. So a
  program only ever reaches its view, and a view gets only what its refs reach. When
  ``main`` gets another history, or the program loses ``read``, the app makes the view
  again from nothing.
- git checks a push in the view. The app then copies the branch to the store, and says
  ``ok`` only after this. So a stop of the app between the two loses no accepted push.
- A program changes and deletes only its own branches, with force as with any git. It
  never changes ``main``. No branch of a program goes to a remote.
- A branch outlives its access. The agent deletes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import re
import shutil
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Final, Protocol

from hagent_app.common.threads import run_to_end
from hagent_app.machine.mirror import MAIN, MIB, MirrorError
from hagent_app.machine.origin import PROGRAMS, OriginError
from hagent_app.machine.repos import MachineRepos, RepoError, key_of
from hagent_app.outside.access import PROPOSE, READ, Access, Accesses
from hagent_app.outside.push import branch_problem
from hagent_app.outside.service import OutsideError, OutsideService
from hagent_app.repos.store import (
    LOCAL,
    GitStore,
    ServeLimits,
    StoreGit,
    conflict,
    current,
    url_of,
)
from hagent_app.repos.wire import HEADS, ZERO, Push, PushError

_LOG = logging.getLogger(__name__)

# Beside the store of a repository, so a view goes with it.
VIEWS: Final = "programs"
# The folder of the proposals of an older version (TASK-274.4).
OLD_DIR: Final = "machine-proposals"
TIDY_SECONDS: Final = 600.0
# The next look at old proposals that could not move yet.
OLD_SECONDS: Final = 30.0
_HOUR: Final = 3600.0
_OLD_STORE = re.compile(r"([0-9a-f]{32})\.git")
_ENDED: Final = "a person ended or changed the access of this program"
_FAULT: Final = "hagent could not take the push; try again later"
_GONE: Final = "the client went away"
_NO_ROOM: Final = "the connected programs use too much disk space of this agent"
_OFF: Final = "the agent is turned off"
_MOVED: Final = "the branch moved; push again"
_NO_BRANCH: Final = "hagent has no such branch"
_NO_COMMIT: Final = "a branch needs a commit"


@dataclass(frozen=True, slots=True)
class BranchLimits(ServeLimits):
    """The runaway limits of the programs."""

    # The branches of one program in one repository.
    branches: int = 20
    # A view also has ``main``.
    store_bytes: int = 2048 * MIB
    agent_bytes: int = 8192 * MIB


class Machine(Protocol):
    @property
    def repos(self) -> MachineRepos | None: ...


def namespace(access_id: str, program: str) -> str:
    """``program/<program>``: where the agent sees the branches of an access."""
    name = re.sub(r"[^a-z0-9]+", "-", program.lower())[:30].strip("-") or "program"
    return f"{PROGRAMS}/{name}-{access_id[:8]}"


def _names_of_old(name: str, commit: str) -> Iterator[str]:
    """The names for a branch of an older version: its own, when a program can push it
    today, and then safe ones."""
    if branch_problem(name) is None:
        yield name
    safe = re.sub(r"[^A-Za-z0-9_]+", "-", name)[:90].strip("-")
    yield f"{safe}-{commit[:12]}"
    for number in itertools.count(2):
        yield f"{safe}-{commit[:12]}-{number}"


@dataclass(slots=True)
class _Live:
    """The parts of a running app."""

    accesses: Accesses | None
    service: OutsideService | None
    old: Path
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class ProgramBranches:
    """The branches of all programs. ``git_http.py`` calls it."""

    def __init__(self, machine: Machine, limits: BranchLimits | None = None) -> None:
        self._machine = machine
        self.limits = limits or BranchLimits()
        self._live: _Live | None = None
        self._task: asyncio.Task[None] | None = None
        # The folders of old proposals that the log named.
        self._waits: set[Path] = set()
        self._locks: defaultdict[Path, asyncio.Lock] = defaultdict(asyncio.Lock)
        # The end and the git seconds of each push of an access.
        self._spent: dict[str, deque[tuple[float, float]]] = {}

    # -------------------------------------------------------- lifecycle

    async def start(
        self,
        data_dir: Path,
        accesses: Accesses | None,
        service: OutsideService | None,
    ) -> None:
        self._live = _Live(accesses, service, data_dir / OLD_DIR)
        self._task = asyncio.create_task(self._loop(self._live), name="program-views")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait([task])
        self._live = None
        self._spent.clear()

    def accesses_changed(self) -> None:
        """A person changed or ended an access."""
        if self._live is not None:
            self._live.wake.set()

    async def _loop(self, live: _Live) -> None:
        while True:
            live.wake.clear()
            try:
                await self.take_old()
                await self.tidy()
            except Exception:
                _LOG.exception("the upkeep of the branches of the programs failed")
            wait = OLD_SECONDS if live.old.is_dir() else TIDY_SECONDS
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(wait):
                    await live.wake.wait()

    async def tidy(self) -> None:
        """Delete each view that no access needs."""
        repos, live = self._machine.repos, self._live
        if repos is None or live is None or live.accesses is None:
            return
        for path in await asyncio.to_thread(
            lambda: [*repos.mirror.root.glob(f"*/*/{VIEWS}/*.git")]
        ):
            access = live.accesses.live(path.stem)
            if access is None or path.parents[2].name not in access.agents:
                async with self._locks[path]:
                    await run_to_end(shutil.rmtree, path, ignore_errors=True)
                self._locks.pop(path, None)

    async def take_old(self) -> None:
        """Make a branch of each open proposal of an older version. The folder of a
        repository goes only when each commit is in the store. Its table is gone, but
        the refs of its stores are the open proposals."""
        repos, live = self._machine.repos, self._live
        if repos is None or live is None or not live.old.is_dir():
            return
        for folder in await asyncio.to_thread(lambda: [*live.old.glob("*/*")]):
            agent_id, name = folder.parent.name, folder.name
            try:
                async with repos.store(agent_id, name) as (key, _way):
                    for source in sorted(folder.glob("*.git")):
                        if (found := _OLD_STORE.fullmatch(source.name)) is not None:
                            await self._take_old(repos, key, source, found[1])
            except (RepoError, OriginError, MirrorError) as err:
                if folder not in self._waits:
                    self._waits.add(folder)
                    _LOG.warning("old proposals of %s/%s wait: %s", agent_id, name, err)
                continue
            await run_to_end(shutil.rmtree, folder, ignore_errors=True)
        if not await asyncio.to_thread(lambda: [*live.old.glob("[!.]*/*")]):
            await run_to_end(shutil.rmtree, live.old, ignore_errors=True)

    async def _take_old(
        self, repos: MachineRepos, key: str, source: Path, access_id: str
    ) -> None:
        # The old version lent the objects of ``main`` to each step.
        lent = source.with_name("main.git") / "objects"
        await asyncio.to_thread(
            (source / "objects" / "info").mkdir, parents=True, exist_ok=True
        )
        await asyncio.to_thread(
            (source / "objects" / "info" / "alternates").write_text, f"{lent}\n"
        )
        origins, place = repos.origins, self._place(access_id)
        repo = origins.repo(key)
        for ref, commit in (await origins.store.refs(source, HEADS)).items():
            there = (await origins.refs(repo)).heads
            for name in _names_of_old(ref.removeprefix(HEADS), commit):
                branch = f"{place}/{name}"
                now = there.get(branch)
                if now is not None:
                    # From a start that did not end, or the program went on with it.
                    if await self._forward(origins.store, repo, commit, now):
                        break
                elif not any(
                    b.startswith(f"{branch}/") or branch.startswith(f"{b}/")
                    for b in there
                ):
                    if not await origins.take_of_program(
                        key, repos.pusher.revision(key), source, ref, branch, ZERO
                    ):
                        raise MirrorError("git_failed", f"no copy of {ref}")
                    break
            # A later start does not bring back a branch that the agent deleted.
            await origins.store.move(source, [(ref, commit, ZERO)])

    def _place(self, access_id: str) -> str:
        accesses = None if self._live is None else self._live.accesses
        access = None if accesses is None else accesses.live(access_id)
        return namespace(access_id, "" if access is None else access.program)

    # ------------------------------------------------------------ the access

    def owner(self, agent_id: str, branch: str) -> dict[str, str] | None:
        """The names for the message about a branch (``origin_news.py``)."""
        accesses = None if self._live is None else self._live.accesses
        for access in () if accesses is None else accesses.all():
            place = namespace(access.id, access.program)
            if branch.startswith(f"{place}/") and self._may(access.id, agent_id):
                return {"program": access.program, "connected_by": access.person.name}
        return None

    def _may(self, access_id: str, agent_id: str) -> Access | None:
        accesses = None if self._live is None else self._live.accesses
        access = None if accesses is None else accesses.live(access_id)
        if (
            access is None
            or agent_id not in access.agents
            or PROPOSE not in access.permissions
        ):
            return None
        return access

    # ------------------------------------------------------------ the view

    def _repos(self) -> MachineRepos:
        repos = self._machine.repos
        if repos is None or self._live is None:
            raise RepoError("not_ready", "the app is starting or stopping")
        return repos

    def work(self) -> Path:
        """The folder for the bodies of the open requests."""
        return self._repos().origins.work()

    @property
    def git(self) -> GitStore:
        """The git steps on the views."""
        return GitStore(self.limits, self._repos().origins.work_path)

    @asynccontextmanager
    async def view(
        self, access: Access, agent_id: str, name: str
    ) -> AsyncIterator[Path]:
        """The view of a program, as new as the store, with its lock. Raise
        ``RepoError`` or ``MirrorError``."""
        repos = self._repos()
        await repos.registered(agent_id, name)
        path = repos.origins.folder(key_of(agent_id, name)) / VIEWS / f"{access.id}.git"
        async with self._locks[path]:
            await self._follow(repos, access, agent_id, name, path)
            yield path

    async def _follow(
        self, repos: MachineRepos, access: Access, agent_id: str, name: str, path: Path
    ) -> None:
        git, store = self.git, repos.origins.repo(key_of(agent_id, name))
        heads = {}
        if (store / "HEAD").is_file():
            heads = await git.refs(store, HEADS)
        main = heads.get(MAIN)
        if main is None:
            msg = "hagent has no copy of this repository yet; try again in a minute"
            raise RepoError("not_ready", msg)
        place = f"{HEADS}{namespace(access.id, access.program)}/"
        wanted = {
            HEADS + ref.removeprefix(place): commit
            for ref, commit in heads.items()
            if ref.startswith(place)
        }
        specs = [f"+{place}*:{HEADS}*"]
        if READ in access.permissions:
            wanted[MAIN] = main
            specs.append(f"+{MAIN}:{MAIN}")
        there: dict[str, str] = {}
        if await git.whole(path):
            await git.unlock(path)
            there = await git.refs(path, HEADS)
        old = there.get(MAIN)
        if (
            old is not None
            and old != wanted.get(MAIN)
            and (MAIN not in wanted or not await self._forward(git, store, old, main))
        ):
            await git.remove(path)
            there = {}
        whole = await git.whole(path)
        if there == wanted and whole:
            return
        if not whole and not await repos.origins.room_of_view(key_of(agent_id, name)):
            raise RepoError("too_large", _NO_ROOM)
        await git.init(path)
        await git.move(
            path,
            await git.fetch(
                StoreGit(self.limits.git), path, url_of(store), *specs, options=LOCAL
            ),
        )

    @staticmethod
    async def _forward(git: GitStore, store: Path, old: str, new: str) -> bool:
        try:
            return await git.reached(store, old, new)
        except MirrorError:
            # The store dropped the old commit.
            return False

    # ------------------------------------------------------------ a push

    def git_seconds(self, access_id: str) -> float:
        """The time of git for the pushes of an access in the last hour."""
        spent = self._spent.get(access_id)
        while spent and spent[0][0] <= time.monotonic() - _HOUR:
            spent.popleft()
        if not spent:
            self._spent.pop(access_id, None)
            return 0.0
        return sum(seconds for _at, seconds in spent)

    def admit(self, access: Access, push: Push) -> None:
        """Count one push before its upload. Raise ``PushError`` at a limit."""
        if self.git_seconds(access.id) >= self.limits.push_hour_seconds:
            msg = "this program used its time for pushes; try again in an hour"
            raise PushError(msg, push)
        service = None if self._live is None else self._live.service
        if service is not None:
            try:
                service.count(access.id)
            except OutsideError as err:
                raise PushError(err.message, push) from None

    async def push(  # noqa: PLR0913, PLR0917 - one push
        self,
        access: Access,
        agent_id: str,
        name: str,
        push: Push,
        body: IO[bytes],
        size: int,
        *,
        place: Callable[[], AbstractAsyncContextManager[None]],
        gone: Callable[[], bool],
    ) -> str:
        """One checked push. ``body`` starts with the command list. ``place`` gives one
        of the places for a transfer: the push takes it after the lock, so a wait for
        one repository holds none. ``gone`` says if the client went away. Return the
        name of the branch for the agent, or raise ``PushError``."""
        repos, key = self._repos(), key_of(agent_id, name)

        def stop() -> bool:
            return gone() or self._may(access.id, agent_id) is None

        # The upload took time, and the wait for the lock can be long.
        now = self._may(access.id, agent_id)
        if now is None:
            raise PushError(_ENDED, push)
        async with self.view(now, agent_id, name) as view:
            if gone():
                raise PushError(_GONE, push)
            await self._check(repos, key, push, view)
            branch = f"{namespace(access.id, access.program)}/{push.branch}"
            try:
                if push.new != ZERO:
                    if not await self._room(agent_id, name, size):
                        # The view keeps the replaced commits of the program.
                        await self.git.remove(view)
                        await self._follow(repos, now, agent_id, name, view)
                        if not await self._room(agent_id, name, size):
                            raise PushError(_NO_ROOM, push)
                    async with place():
                        await self._receive(
                            repos, access, key, push, body, size, view, stop
                        )
                async with repos.store(agent_id, name):
                    # The last look before the branch of the agent moves.
                    if self._may(access.id, agent_id) is None:
                        raise PushError(_ENDED, push)
                    refused = await self._publish(repos, key, push, view, branch)
            except (MirrorError, OriginError) as err:
                _LOG.warning("a push of %s to %s failed: %s", access.id, key, err)
                raise PushError(_FAULT, push) from None
        if refused is not None:
            raise PushError(refused, push)
        return branch

    async def _room(self, agent_id: str, name: str, size: int) -> bool:
        # The step can drop objects of the store, so it needs the lock: another push
        # writes its objects before its ref. The view and the store get the commits.
        async with self._repos().store(agent_id, name) as (key, _way):
            return await self._repos().origins.room_of_programs(key, 2 * size)

    async def _check(
        self, repos: MachineRepos, key: str, push: Push, view: Path
    ) -> None:
        """The refusals that need no look into the pack."""
        if not await repos.agent_on(key.partition("/")[0]):
            raise PushError(_OFF, push)
        refs = await self.git.refs(view, HEADS)
        if current(refs, push.ref) != push.old:
            raise PushError(_MOVED, push)
        if push.new == ZERO:
            if push.old == ZERO:
                raise PushError(_NO_BRANCH, push)
            return
        other = conflict(push.branch, refs)
        if other is not None:
            msg = f"the branch {other} exists, so git takes no {push.branch}"
            raise PushError(msg, push)
        mine = len(refs.keys() - {MAIN})
        if push.old == ZERO and mine >= self.limits.branches:
            msg = f"this program has {mine} branches, the limit; delete one first"
            raise PushError(msg, push)

    async def _receive(  # noqa: PLR0913, PLR0917 - one push
        self,
        repos: MachineRepos,
        access: Access,
        key: str,
        push: Push,
        body: IO[bytes],
        size: int,
        view: Path,
        stop: Callable[[], bool],
    ) -> None:
        """Let git check the push and write it into the view."""
        git = self.git
        if stop():
            raise PushError(_GONE, push)
        try:
            fault = await git.receive_until(view, body, stop)
        finally:
            if spent := git.take_seconds(view):
                self._spent.setdefault(access.id, deque()).append(
                    (time.monotonic(), spent)
                )
        if current(await git.refs(view, HEADS), push.ref) != push.new:
            raise PushError(_reason(fault), push)
        if not await git.is_commit(view, push.new):
            raise PushError(_NO_COMMIT, push)

    @staticmethod
    async def _publish(
        repos: MachineRepos, key: str, push: Push, view: Path, branch: str
    ) -> str | None:
        """Move the branch of the agent. The caller holds the lock of the repository."""
        revision = repos.pusher.revision(key)
        if push.new == ZERO:
            own = Push(push.old, ZERO, HEADS + branch, push.capabilities)
            return await repos.origins.delete_of_program(key, revision, own)
        done = await repos.origins.take_of_program(
            key, revision, view, push.ref, branch, push.old
        )
        return None if done else _MOVED


def _reason(fault: str | None) -> str:
    if fault == "too_large":
        return "the push needs more memory or disk space than hagent gives it"
    if fault == "gone":
        return "the push stopped"
    if fault == "timeout":
        return "the check of the push took too long"
    if fault not in {None, "git_failed"}:
        return _FAULT
    return "git refused the push: an object is missing or not valid"
