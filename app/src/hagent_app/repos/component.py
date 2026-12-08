"""The repos component: it keeps the repository of each code agent.

It listens to the ``agents`` change events. A created or updated code agent
gets a sync (``RepoService.sync``): the first sync makes the repository, and
each later sync renders the protected files from the current definition.
At start it syncs each live code agent, so a change that a crash
interrupted completes.

A pipeline agent never reaches git or the repository root. With no code
agent, the component does nothing.

``routes`` serves the read-only repository viewer (``repos/api.py``). With
the setting ``code_agents`` off, the routes read nothing.

**Maintenance** (TASK-66.20): a timer checks each code agent once an hour
(``tick_seconds``). A repository that is due (``RepoService.repack_due``)
gets a repack, one repository at a time. The quiet hour is the local hour
``REPACK_HOUR``. An agent whose repository lock is held (a turn runs) waits
for the next tick. A failed repack is logged, and the pass goes on with the
next agent. Above the git size warning (setting ``repo_git_warning_mb``),
the pass at the quiet hour logs a warning, once a day. With the setting
``code_agents`` off, the pass does nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from datetime import datetime
from typing import TYPE_CHECKING

from hagent_app.agents.service import AgentReader
from hagent_app.harness.descriptor import Feature, has
from hagent_app.repos.api import RepoApi
from hagent_app.repos.service import ROOT_DIR, RepoService
from hagent_app.sandbox.service import SandboxUids
from hagent_app.settings.model import DEFAULT_REPO_GIT_WARNING_MB

if TYPE_CHECKING:
    from collections.abc import Callable

    from aiohttp import web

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
        code_agents: Callable[[], bool] | None = None,
        git_warning_mb: Callable[[], int] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._events = events
        self._code_agents = code_agents or (lambda: False)
        self._git_warning_mb = git_warning_mb or (lambda: DEFAULT_REPO_GIT_WARNING_MB)
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._service: RepoService | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._maintainer: asyncio.Task[None] | None = None
        # The time between two maintenance passes. Tests make it short.
        self.tick_seconds = TICK_SECONDS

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

    async def start(self, ctx: AppContext) -> None:
        """Build the service, listen for changes and sync each code agent."""
        # As root, the files of the tree belong to the outer UID of the
        # agent (design-code-first 5.1). Else they keep the app UID.
        owner = SandboxUids(ctx.db).uid_for if os.geteuid() == 0 else None
        self._service = RepoService(ctx.db, ctx.config.data_dir / ROOT_DIR, owner=owner)
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        agents = await AgentReader(ctx.db).list_agents()
        for agent in agents:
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
        self._service = None

    async def idle(self) -> None:
        """Wait until no sync runs. For tests."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # A gather of done tasks does not yield, and the done callbacks
            # that remove the tasks run only on the next loop step.
            await asyncio.sleep(0)

    def _on_change(self, event: ChangeEvent) -> None:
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
            await service.sync(agent_id)
        except Exception:
            _LOG.exception("cannot sync the repository of agent %s", agent_id)

    async def _maintain(self) -> None:
        """Run one maintenance pass each ``tick_seconds``."""
        while True:
            await asyncio.sleep(self.tick_seconds)
            try:
                await self.maintain()
            except Exception:
                _LOG.exception("the maintenance pass of the repositories failed")

    async def maintain(self) -> list[str]:
        """One maintenance pass over the code agents. Return the IDs of the
        agents whose repository got a repack that worked."""
        service = self._service
        if service is None or not self._code_agents():
            return []
        now = self._clock()
        quiet = now.hour == REPACK_HOUR
        limit = self._git_warning_mb() * MIB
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
            if not quiet:
                continue
            size = await service.git_size(agent.id)
            if size > limit:
                _LOG.warning(
                    "code agent %s: the git directory holds %d MiB, above the "
                    "warning limit of %d MiB (repo_git_warning_mb)",
                    agent.id,
                    size // MIB,
                    limit // MIB,
                )
        return done

    async def _maintain_one(
        self, service: RepoService, agent_id: str, now: datetime, *, quiet: bool
    ) -> bool:
        if not await service.repack_due(agent_id, now, quiet=quiet):
            return False
        if service.lock(agent_id).locked():
            _LOG.info(
                "code agent %s: the repository is busy; the repack waits", agent_id
            )
            return False
        return await service.repack(agent_id) is not None
