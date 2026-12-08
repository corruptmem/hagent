"""The envs component: it builds the environment of each code agent.

With the setting ``code_agents`` off, the component does nothing: it runs
no uv, makes no folder and removes no folder. With it on:

- At start it removes half-built folders, then works in the background
  (the start does not wait): it brings the client wheel of the app into
  each agent environment (TASK-93, ``EnvService.update_client``), then
  builds the environment of each live code agent (a failed digest gets one
  more try).
- A created or updated code agent gets a build when it needs one.
- A change of the settings starts the builds when the flag is now on.
- At stop it cancels the builds. The builder then kills uv.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from hagent_app.agents.service import AgentReader
from hagent_app.envs.builder import CACHE_DIR, ENVS_DIR, EnvBuilder
from hagent_app.envs.check import SandboxImportCheck
from hagent_app.envs.service import EnvService
from hagent_app.harness.descriptor import Feature, has

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.sandbox.component import SandboxHandle

_LOG = logging.getLogger(__name__)
_BUILD_ACTIONS = frozenset({"created", "updated"})


class EnvsComponent:
    """The Python environments of code agents."""

    name = "envs"

    def __init__(
        self,
        events: ChangeEvents | None,
        *,
        code_agents: Callable[[], bool],
        sandbox: SandboxHandle | None = None,
        builder: Callable[[AppContext], EnvBuilder] | None = None,
    ) -> None:
        self._events = events
        self._code_agents = code_agents
        self._sandbox = sandbox
        self._builder = builder
        self._service: EnvService | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._ctx: AppContext | None = None
        self._cleaned = False
        # Renders env/ of an agent as operator after a new environment
        # (the repository sync). ``None``: no render.
        self.sync: Callable[[str], Awaitable[object]] | None = None

    @property
    def service(self) -> EnvService | None:
        """The running service, or ``None`` before start."""
        return self._service

    def _make_builder(self, ctx: AppContext) -> EnvBuilder:
        if self._builder is not None:
            return self._builder(ctx)
        handle = self._sandbox
        check = SandboxImportCheck(lambda: handle.sandbox if handle else None)
        data = ctx.config.data_dir
        return EnvBuilder(data / ENVS_DIR, data / CACHE_DIR, check=check)

    async def start(self, ctx: AppContext) -> None:
        """Build the service, listen for changes and start the builds."""
        self._ctx = ctx
        self._service = EnvService(
            ctx.db, self._make_builder(ctx), enabled=self._code_agents
        )
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        await self._start_all(retry=True)

    async def stop(self) -> None:
        """Stop listening and cancel the builds."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            await asyncio.gather(task, return_exceptions=True)
        self._service = None

    async def idle(self) -> None:
        """Wait until no build runs. For tests."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # A gather of done tasks does not yield, and the done callbacks
            # that remove the tasks run only on the next loop step.
            await asyncio.sleep(0)

    async def _start_all(self, *, retry: bool) -> None:
        service = self._service
        if service is None or self._ctx is None or not self._code_agents():
            return
        agents = [
            agent.id
            for agent in await AgentReader(self._ctx.db).list_agents()
            if has(agent.definition, Feature.WORKER)
        ]
        if not self._cleaned:
            self._cleaned = True
            # The cleanup holds the build lock. A build that a later event
            # schedules waits for it.
            removed = await service.cleanup()
            if removed:
                _LOG.info("removed %d half-built environment folders", removed)
            # The agents with recent invocations get their build first: after
            # a restore no agent has an environment (TASK-178). Imported
            # here: the code package imports this package (import cycle).
            from hagent_app.code import records  # noqa: PLC0415

            recent = await self._ctx.db.run(records.recent_agents)
            rank = {agent_id: i for i, agent_id in enumerate(recent)}
            agents.sort(key=lambda agent_id: rank.get(agent_id, len(rank)))
            self._track(
                asyncio.get_running_loop().create_task(self._first(agents, retry=retry))
            )
            return
        for agent_id in agents:
            self._schedule(agent_id, retry=retry)

    async def _first(self, agents: list[str], *, retry: bool) -> None:
        """The first work after start: the client wheel of each agent, then
        the builds."""
        await self.update_clients(agents)
        for agent_id in agents:
            self._schedule(agent_id, retry=retry)

    async def update_clients(self, agents: list[str]) -> dict[str, str]:
        """Bring the client wheel of the app into the environment of each
        agent of ``agents`` (TASK-93, ``EnvService.update_client``). After a
        new environment, render env/ as operator. Return the outcome for
        each agent."""
        service = self._service
        out: dict[str, str] = {}
        if service is None:
            return out
        for agent_id in agents:
            try:
                out[agent_id] = await service.update_client(agent_id)
            except Exception:
                _LOG.exception("code agent %s: the client update failed", agent_id)
                out[agent_id] = "error"
                continue
            if out[agent_id] == "built" and self.sync is not None:
                try:
                    await self.sync(agent_id)
                except Exception:
                    _LOG.exception("code agent %s: cannot render env/", agent_id)
        return out

    def _on_change(self, event: ChangeEvent) -> None:
        if not self._code_agents():
            return
        if event.topic == "agents" and event.action in _BUILD_ACTIONS:
            self._schedule(event.id, retry=False)
        elif event.topic == "settings":
            self._track(
                asyncio.get_running_loop().create_task(self._start_all(retry=False))
            )

    def _schedule(self, agent_id: str, *, retry: bool) -> None:
        if self._service is None:
            return
        self._track(
            asyncio.get_running_loop().create_task(self._build(agent_id, retry=retry))
        )

    def _track(self, task: asyncio.Task[None]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _build(self, agent_id: str, *, retry: bool) -> None:
        service = self._service
        if service is None:
            return
        try:
            await service.build(agent_id, retry=retry)
        except Exception:
            _LOG.exception("cannot build the environment of agent %s", agent_id)
