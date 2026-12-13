"""The repos component: it keeps the repository of each code agent.

It listens to the ``agents`` change events. A created or updated code agent
gets a sync (``RepoService.sync``): the first sync makes the repository, and
each later sync renders the protected files from the current definition.
At start it syncs each live code agent, so a change that a crash
interrupted completes.

A pipeline agent never reaches git or the repository root. With no code
agent, the component does nothing.

``routes`` serves the read-only repository viewer (``repos/api.py``).

**Maintenance** (TASK-66.20): a timer checks each code agent once an hour
(``tick_seconds``). A repository that is due (``RepoService.repack_due``)
gets a repack, one repository at a time. The quiet hour is the local hour
``REPACK_HOUR``. An agent whose repository lock is held (a turn runs) waits
for the next tick. A failed repack is logged, and the pass goes on with the
next agent. Above the git size warning (setting ``repo_git_warning_mb``),
the pass at the quiet hour logs a warning, once a day.

**Push** (TASK-66.11): ``pusher`` (``repos/push.py``) pushes ``main`` of
each code agent with a remote after each commit (``RepoService.on_commit``),
and each maintenance pass runs ``RemotePusher.maintain`` (the daily public
check and a nudge). ``remote`` and ``push_secret`` give the remote and the
secret of an agent. ``remote`` reads the field ``remote`` of the agent
definition (TASK-66.11.1): the component keeps it for each code agent at
start and after each agent change, and a new or changed remote gets a
push at once. ``push_secret`` defaults to ``None`` (no push). The app sets
it to the installation token of the GitHub App (``github/component.py``).

**Size warning** (TASK-66.21): each pass, and one pass at start, measure
the git directory of each code agent (``size_warning``). A change of the
warning calls ``on_size_change`` with the agent ID: the link sends the
snapshot, and the integration raises or clears an HA repair issue.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.agents.service import AgentReader
from hagent_app.harness.descriptor import Feature, has
from hagent_app.repos.api import RepoApi
from hagent_app.repos.push import PushOptions, RemotePusher, SecretSource
from hagent_app.repos.remote import RemoteConfig
from hagent_app.repos.service import ROOT_DIR, RepoService
from hagent_app.sandbox.service import SandboxUids
from hagent_app.settings.model import DEFAULT_REPO_GIT_WARNING_MB

if TYPE_CHECKING:
    from collections.abc import Callable

    from aiohttp import web

    from hagent_app.agents.models import Agent
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvent, ChangeEvents

_LOG = logging.getLogger(__name__)
_SYNC_ACTIONS = frozenset({"created", "updated"})
# The time between two maintenance passes.
TICK_SECONDS = 3600.0
# The local hour of the daily repack.
REPACK_HOUR = 3
MIB = 1024 * 1024


class ReposComponent:
    """The agent repositories of code agents."""

    name = "repos"

    def __init__(
        self,
        events: ChangeEvents | None,
        *,
        git_warning_mb: Callable[[], int] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._events = events
        # The remote and the push secret of an agent (TASK-66.11). The
        # remote comes from the definition (``_remotes``). The app sets the
        # secret source; the default gives none: no agent pushes.
        self._remotes: dict[str, RemoteConfig] = {}
        self.remote: Callable[[str], RemoteConfig | None] = self._remotes.get
        self.push_secret: SecretSource = lambda _id: None
        self.push_options = PushOptions()
        self._pusher: RemotePusher | None = None
        # Code agents are always on (TASK-82.1).
        self._code_agents: Callable[[], bool] = lambda: True
        self._git_warning_mb = git_warning_mb or (lambda: DEFAULT_REPO_GIT_WARNING_MB)
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._service: RepoService | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._maintainer: asyncio.Task[None] | None = None
        # The time between two maintenance passes. Tests make it short.
        self.tick_seconds = TICK_SECONDS
        # The git size warning of each code agent (TASK-66.21): the last
        # measure, and the callback for a change.
        self._warnings: dict[str, dict[str, Any] | None] = {}
        self.on_size_change: Callable[[str], None] | None = None

    def routes(self) -> list[web.RouteDef]:
        """The read-only repository routes of code agents."""
        return RepoApi(
            lambda: self._service,
            self._code_agents,
            lambda: self._git_warning_mb() * MIB,
        ).routes()

    @property
    def service(self) -> RepoService | None:
        """The running service, or ``None`` before start."""
        return self._service

    @property
    def pusher(self) -> RemotePusher | None:
        """The running pusher, or ``None`` before start."""
        return self._pusher

    async def start(self, ctx: AppContext) -> None:
        """Build the service, listen for changes and sync each code agent."""
        # As root, the files of the tree belong to the outer UID of the
        # agent (design-code-first 5.1). Else they keep the app UID.
        owner = SandboxUids(ctx.db).uid_for if os.geteuid() == 0 else None
        self._service = RepoService(ctx.db, ctx.config.data_dir / ROOT_DIR, owner=owner)
        self._pusher = RemotePusher(
            self._service,
            # Late bound: a test sets the sources after the start.
            remote=lambda agent_id: self.remote(agent_id),  # noqa: PLW0108
            secret=lambda agent_id: self.push_secret(agent_id),  # noqa: PLW0108
            options=self.push_options,
        )
        self._service.on_commit = self._pusher.nudge
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        agents = await AgentReader(ctx.db).list_agents()
        for agent in agents:
            self._remember(agent.id, agent)
            if has(agent.definition, Feature.REPOSITORY):
                self._schedule(agent.id)
        self.start_timer()

    def start_timer(self) -> None:
        """Start the maintenance timer (``tick_seconds``)."""
        if self._maintainer is None:
            self._maintainer = asyncio.create_task(self._maintain())

    async def stop_timer(self) -> None:
        """Stop the maintenance timer and wait for it."""
        if self._maintainer is not None:
            self._maintainer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._maintainer
            self._maintainer = None

    async def stop(self) -> None:
        """Stop the timer, stop listening and wait for the running syncs."""
        await self.stop_timer()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for task in list(self._tasks):
            await asyncio.gather(task, return_exceptions=True)
        if self._pusher is not None:
            await self._pusher.stop()
            self._pusher = None
        self._service = None

    async def idle(self) -> None:
        """Wait until no sync runs. For tests."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # A gather of done tasks does not yield, and the done callbacks
            # that remove the tasks run only on the next loop step.
            await asyncio.sleep(0)

    def _remember(self, agent_id: str, agent: Agent | None) -> bool:
        """Keep the remote of ``agent`` (``None``: a removed agent). Return
        ``True`` when it changed."""
        config = None
        if agent is not None and has(agent.definition, Feature.REPOSITORY):
            remote = agent.definition.remote
            if remote is not None:
                config = RemoteConfig(remote.url, remote.push, remote.allow_public)
        old = self._remotes.pop(agent_id, None)
        if config is not None:
            self._remotes[agent_id] = config
        return old != config

    def _on_change(self, event: ChangeEvent) -> None:
        if event.topic == "agents" and event.action == "deleted":
            self._remotes.pop(event.id, None)
            return
        if event.topic != "agents" or event.action not in _SYNC_ACTIONS:
            return
        self._schedule(event.id)

    def _schedule(self, agent_id: str) -> None:
        if self._service is None:
            return
        task = asyncio.get_running_loop().create_task(self._sync(agent_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _sync(self, agent_id: str) -> None:
        service = self._service
        if service is None:
            return
        try:
            agent = await AgentReader(service.database).get(agent_id)
            changed = self._remember(agent_id, agent)
            await service.sync(agent_id)
        except Exception:
            _LOG.exception("cannot sync the repository of agent %s", agent_id)
            return
        # A new or changed remote gets a push now, not at the next commit.
        if changed and self._pusher is not None and agent_id in self._remotes:
            self._pusher.nudge(agent_id)

    async def _maintain(self) -> None:
        """Measure the sizes, then run one maintenance pass each
        ``tick_seconds``."""
        try:
            await self.measure()
        except Exception:
            _LOG.exception("the size measure of the repositories failed")
        while True:
            await asyncio.sleep(self.tick_seconds)
            try:
                await self.maintain()
            except Exception:
                _LOG.exception("the maintenance pass of the repositories failed")

    def size_warning(self, agent_id: str) -> dict[str, Any] | Literal["unknown"] | None:
        """The git size warning of ``agent_id`` (TASK-66.21): ``git_mb`` and
        ``warning_mb`` above ``repo_git_warning_mb``, ``None`` at or below
        it, ``"unknown"`` before the first measure."""
        return self._warnings.get(agent_id, "unknown")

    async def measure(self) -> None:
        """Measure the git directory of each code agent, and report each
        change of its size warning (``on_size_change``)."""
        service = self._service
        if service is None or not self._code_agents():
            return
        limit = self._git_warning_mb() * MIB
        found: dict[str, dict[str, Any] | None] = {}
        for agent in await AgentReader(service.database).list_agents():
            if has(agent.definition, Feature.REPOSITORY):
                await self._measure_one(service, agent.id, limit, found)
        old, self._warnings = self._warnings, found
        if self.on_size_change is None:
            return
        for agent_id in sorted(set(old) | set(found)):
            if old.get(agent_id, "unknown") != found.get(agent_id, "unknown"):
                self.on_size_change(agent_id)

    @staticmethod
    async def _measure_one(
        service: RepoService,
        agent_id: str,
        limit: int,
        found: dict[str, dict[str, Any] | None],
    ) -> None:
        if not service.paths(agent_id).git_dir.exists():
            return
        try:
            size = await service.git_size(agent_id)
        except OSError:
            _LOG.warning("code agent %s: cannot measure the git directory", agent_id)
            return
        found[agent_id] = (
            {"git_mb": size // MIB, "warning_mb": limit // MIB}
            if size > limit
            else None
        )

    async def maintain(self) -> list[str]:
        """One maintenance pass over the code agents. Return the IDs of the
        agents whose repository got a repack that worked."""
        service = self._service
        if service is None or not self._code_agents():
            return []
        now = self._clock()
        quiet = now.hour == REPACK_HOUR
        done: list[str] = []
        for agent in await AgentReader(service.database).list_agents():
            if not has(agent.definition, Feature.REPOSITORY):
                continue
            try:
                if await self._maintain_one(service, agent.id, now, quiet=quiet):
                    done.append(agent.id)
            except Exception:
                _LOG.exception(
                    "code agent %s: the repack of the git directory failed", agent.id
                )
            if self._pusher is not None:
                try:
                    await self._pusher.maintain(agent.id)
                except Exception:
                    _LOG.exception("code agent %s: the push pass failed", agent.id)
        # After the repacks: a repack can bring a size below the limit.
        await self.measure()
        if quiet:
            for agent_id, warning in sorted(self._warnings.items()):
                if warning is not None:
                    _LOG.warning(
                        "code agent %s: the git directory holds %d MiB, above "
                        "the warning limit of %d MiB (repo_git_warning_mb)",
                        agent_id,
                        warning["git_mb"],
                        warning["warning_mb"],
                    )
        return done

    async def _maintain_one(
        self, service: RepoService, agent_id: str, now: datetime, *, quiet: bool
    ) -> bool:
        if service.lock(agent_id).locked():
            _LOG.info(
                "code agent %s: the repository is busy; the repack waits", agent_id
            )
            return False
        # The brain repository first (TASK-200): it gets the commits of
        # each turn. A failure is logged: the repack of main still runs.
        try:
            behind = self._pusher is not None and await self._pusher.brain_behind(
                agent_id
            )
            await service.maintain_brain(agent_id, now, quiet=quiet, behind=behind)
        except Exception:
            _LOG.exception(
                "code agent %s: the repack of the brain repository failed", agent_id
            )
        if not await service.repack_due(agent_id, now, quiet=quiet):
            return False
        return await service.repack(agent_id) is not None
