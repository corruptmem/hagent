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
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING

from hagent_app.agents.service import AgentReader
from hagent_app.repos.api import RepoApi
from hagent_app.repos.service import ROOT_DIR, RepoService
from hagent_app.sandbox.service import SandboxUids

if TYPE_CHECKING:
    from collections.abc import Callable

    from aiohttp import web

    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvent, ChangeEvents

_LOG = logging.getLogger(__name__)
_SYNC_ACTIONS = frozenset({"created", "updated"})


class ReposComponent:
    """The agent repositories of code agents."""

    name = "repos"

    def __init__(
        self,
        events: ChangeEvents | None,
        *,
        code_agents: Callable[[], bool] | None = None,
    ) -> None:
        self._events = events
        self._code_agents = code_agents or (lambda: False)
        self._service: RepoService | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def routes(self) -> list[web.RouteDef]:
        """The read-only repository routes of code agents."""
        return RepoApi(lambda: self._service, self._code_agents).routes()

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
            if agent.definition.kind == "code":
                self._schedule(agent.id)

    async def stop(self) -> None:
        """Stop listening and wait for the running syncs."""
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
