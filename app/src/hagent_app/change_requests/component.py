"""The change requests component (design-code-first 7.3).

It owns ``ChangeRequestService`` and its routes. At start it binds the
intake to each agent commit (``RepoService.after_commit``) and runs one
intake on ``main`` of each code agent, so a request of a commit before an
app stop is not lost. The notices go to the approvers through the approval
notifier, with no action buttons: the operator decides in the management
UI. The decisions go to the wake service of the code component. The
environment service applies an approved package request (TASK-66.9.2).

With the setting ``code_agents`` off, the intake reads nothing and the
routes refuse.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from hagent_app.change_requests.api import RequestsApi
from hagent_app.change_requests.service import (
    TOPIC,
    ChangeRequestService,
    RequestDecisions,
)

if TYPE_CHECKING:
    from aiohttp import web

    from hagent_app.agents.component import AgentsComponent
    from hagent_app.app import AppContext
    from hagent_app.approvals.component import ApprovalsComponent
    from hagent_app.code.component import CodeComponent
    from hagent_app.envs.component import EnvsComponent
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.repos.component import ReposComponent

_LOG = logging.getLogger(__name__)


class RequestsComponent:
    """The change requests of code agents."""

    name = "change_requests"

    def __init__(  # noqa: PLR0913 - one argument for each part of the app
        self,
        events: ChangeEvents | None,
        *,
        code_agents: Callable[[], bool],
        agents: AgentsComponent,
        repos: ReposComponent,
        approvals: ApprovalsComponent | None = None,
        code: CodeComponent | None = None,
        envs: EnvsComponent | None = None,
    ) -> None:
        self._events = events
        self._code_agents = code_agents
        self._agents = agents
        self._repos = repos
        self._approvals = approvals
        self._code = code
        self._envs = envs
        self._service: ChangeRequestService | None = None
        self._decisions: RequestDecisions | None = None
        self._scan: asyncio.Task[Any] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._unsubscribe: Callable[[], None] | None = None

    @property
    def service(self) -> ChangeRequestService | None:
        """The running service, or ``None`` before start."""
        return self._service

    @property
    def decisions(self) -> RequestDecisions | None:
        """The running decisions, or ``None`` before start."""
        return self._decisions

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return RequestsApi(
            lambda: self._service, lambda: self._decisions, self._code_agents
        ).routes()

    async def start(self, ctx: AppContext) -> None:
        """Build the services and bind the intake to the agent commits."""
        repos = self._repos.service
        if repos is None:
            _LOG.warning("no repository service: change requests do not run")
            return
        approvals = self._approvals

        # A closure over the approvals component only: the agent tools
        # reach the intake through the commit hook, so the intake must not
        # lead to this component, which holds the agents component.
        async def notify(tag: str, title: str, message: str) -> None:
            service = approvals.service_or_none() if approvals is not None else None
            if service is not None:
                await service.notice(tag, title, message)

        self._service = ChangeRequestService(
            ctx.db,
            repos,
            enabled=self._code_agents,
            check=self._agents.definition_check,
            notify=notify,
            events=self._events,
        )
        code = self._code
        self._decisions = RequestDecisions(
            self._service,
            self._agents.service(),
            waker=lambda: None if code is None else code.waker,
            envs=self._envs.service if self._envs is not None else None,
        )
        repos.after_commit = self._service.intake
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_event)
        self._scan = asyncio.create_task(self._first_scan())

    def _on_event(self, event: ChangeEvent) -> None:
        """A new pending package request applies without approval
        (operator policy, TASK-66.9.2)."""
        if (
            event.topic != TOPIC
            or event.action != "created"
            or event.data.get("kind") != "packages"
            or event.data.get("status") != "pending"
        ):
            return
        decisions = self._decisions
        if decisions is None:
            return
        task = asyncio.get_running_loop().create_task(decisions.auto_apply(event.id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def scan(self) -> int:
        """Reject the package requests that an app stop left ``applying``,
        bring the client wheel of the app into each agent environment
        (TASK-93), then run the intake on ``main`` of each code agent.
        Return the count of new entries."""
        service = self._service
        decisions = self._decisions
        if service is None or decisions is None or not service.enabled():
            return 0
        await decisions.interrupted()
        await decisions.update_clients()
        count = await service.scan()
        # A package request that an app stop left pending.
        for request_id in await service.pending_packages():
            await decisions.auto_apply(request_id)
        return count

    async def _first_scan(self) -> None:
        try:
            await self.scan()
        except Exception:
            _LOG.exception("the first scan of change requests failed")

    async def idle(self) -> None:
        """Wait for the first scan, the started changes and the package
        changes. For tests."""
        if self._scan is not None:
            await asyncio.gather(self._scan, return_exceptions=True)
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)
        if self._decisions is not None:
            await self._decisions.idle()
        if self._service is not None:
            await self._service.idle()

    async def stop(self) -> None:
        """Unbind the intake and stop the first scan."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
        if self._scan is not None:
            self._scan.cancel()
            await asyncio.gather(self._scan, return_exceptions=True)
            self._scan = None
        repos = self._repos.service
        if repos is not None and self._service is not None:
            repos.after_commit = None
        if self._decisions is not None:
            await self._decisions.close()
        if self._service is not None:
            await self._service.close()
        self._service = None
        self._decisions = None
