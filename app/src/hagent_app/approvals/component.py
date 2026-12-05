"""The approvals component: the approval gate, the answer listener and routes.

Plug it in, in ``default_components()``, before the tools component
starts::

    approvals = ApprovalsComponent(http.events)
    http.add_routes(approvals.routes())
    tools.approval = approvals.gate

``approvals.notifier`` replaces the app-side notifier, for example with a
sender in HA Core (task-17). Set it before the app starts.

``settings`` (task-20) supplies the approvers, the notify-service
overrides and the time limit from the management UI. When the user set no
approval settings, the component reads the ``approvals`` option section.
A change in the settings takes effect for the next request.

When HA connects and when the approval settings change, the component
checks the notify targets of the approvers (``check_delivery``, TASK-138).
A problem then shows before a request needs the phone. While a problem
stays, the component checks again every ``RECHECK_SECONDS``, so that the
problem clears after the operator fixed it in HA. A check waits for the end
of an HA outage and its grace time (TASK-136): while HA starts, its states
and its notify services are not complete, and a check would report a false
problem.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents import AgentReader
from hagent_app.approvals.api import ApprovalsApi
from hagent_app.approvals.config import ApprovalsConfig
from hagent_app.approvals.notifier import MobileAppNotifier, Notifier
from hagent_app.approvals.service import ACTION_EVENT, ApprovalService
from hagent_app.ha.client import HAError, Subscription
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.tools.base import ApprovalOutcome, Prepared, ToolContext

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.settings import SettingsComponent

_LOG = logging.getLogger(__name__)

# The interval of the checks while a delivery problem stays (TASK-138).
RECHECK_SECONDS = 300.0
# The longest wait of a check for the end of an HA outage. The next
# connect starts a new check.
CURRENT_WAIT_SECONDS = 900.0


class ApprovalsUnavailableError(RuntimeError):
    """The approvals component has not started."""


class _Gate:
    """The ``ApprovalGate`` for the tool executor. It fails closed."""

    def __init__(self, component: ApprovalsComponent) -> None:
        self._component = component

    async def request(
        self, ctx: ToolContext, tool: str, prepared: Prepared
    ) -> ApprovalOutcome:
        service = self._component.service_or_none()
        if service is None:
            return ApprovalOutcome(
                False, "approval_unavailable", "the approvals component is not running"
            )
        if ctx.approved_request is not None:
            return await service.approved(ctx, tool, prepared)
        if ctx.deferred:
            return await service.file_call(ctx, tool, prepared)
        return await service.request(ctx, tool, prepared)


class ApprovalsComponent:
    """Owns the approval service. See the module text."""

    name = "approvals"

    def __init__(
        self,
        events: ChangeEvents | None = None,
        settings: SettingsComponent | None = None,
    ) -> None:
        self._events = events
        self._settings = settings
        self._options: ApprovalsConfig | None = None
        self._unsubscribe_settings: Callable[[], None] | None = None
        self.gate = _Gate(self)
        self.notifier: Notifier | None = None
        self._service: ApprovalService | None = None
        self._ctx: AppContext | None = None
        self._sub: Subscription | None = None
        self._app_user: str | None = None
        self._user_task: asyncio.Task[None] | None = None
        self._trust_any_peer = False
        self._unsubscribe_agents: Callable[[], None] | None = None
        # The delivery checks that run (TASK-138).
        self._checks: set[asyncio.Task[Any]] = set()
        self._recheck: asyncio.Task[None] | None = None
        self.recheck_seconds = RECHECK_SECONDS
        self._api = ApprovalsApi(self.service, lambda: self._trust_any_peer)

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return self._api.routes()

    def trust_any_peer(self) -> bool:
        """True when the API trusts the user header from every allowed peer
        (``dev_trust_user_header``, development only)."""
        return self._trust_any_peer

    def service_or_none(self) -> ApprovalService | None:
        """The running service, or ``None``."""
        return self._service

    def service(self) -> ApprovalService:
        """The running service. Raise before start."""
        if self._service is None:
            msg = "the approvals component is not running"
            raise ApprovalsUnavailableError(msg)
        return self._service

    async def start(self, ctx: AppContext) -> None:
        """Expire old requests, then listen for answers."""
        self._options = ctx.config.section("approvals", ApprovalsConfig)
        config = self._effective()
        notifier = self.notifier or MobileAppNotifier(
            ctx.ha, ctx.states, config.notify_services
        )
        service = ApprovalService(
            ctx.db,
            notifier,
            config,
            app_user=lambda: self._app_user,
            agents=AgentReader(ctx.db),
            events=self._events,
        )
        self._trust_any_peer = config.dev_trust_user_header
        if config.dev_trust_user_header:
            _LOG.warning(
                "approvals.dev_trust_user_header is on: the approvals API "
                "trusts X-Remote-User-Id from every allowed address. Use it "
                "only for local development."
            )
        expired = await service.expire_pending("the app restarted")
        if expired:
            _LOG.warning(
                "expired %d approval requests from before the restart", expired
            )
        self._ctx = ctx
        self._sub = await ctx.ha.subscribe_events(service.on_event, ACTION_EVENT)
        ctx.ha.add_connect_listener(self._on_connect)
        if ctx.ha.connected:
            self._user_task = asyncio.create_task(self._on_connect())
        if self._events is not None:
            self._unsubscribe_agents = self._events.subscribe(self._on_change)
        if self._settings is not None:
            self._unsubscribe_settings = self._settings.subscribe(self._on_settings)
        self._service = service
        self._recheck = asyncio.create_task(self._rechecker(), name="approvals-recheck")

    def _effective(self) -> ApprovalsConfig:
        """The approval settings, or else the option section."""
        options = self._options or ApprovalsConfig()
        stored = self._settings.approvals() if self._settings is not None else None
        if stored is None:
            return options
        return ApprovalsConfig(
            approvers=list(stored.approvers),
            api_approvers=list(stored.api_approvers),
            timeout_seconds=stored.timeout_seconds,
            notify_services={k: list(v) for k, v in stored.notify_services.items()},
            dev_trust_user_header=options.dev_trust_user_header,
        )

    def _on_settings(self, names: frozenset[str]) -> None:
        """Apply a change of the approval settings."""
        service = self._service
        if service is None or "approvals" not in names:
            return
        config = self._effective()
        service.set_config(config)
        if isinstance(service.notifier, MobileAppNotifier):
            service.notifier.set_overrides(config.notify_services)
        self._spawn_check()

    def _spawn_check(self) -> None:
        """Check the notify targets of the approvers in the background."""
        service = self._service
        if service is None:
            return
        task = asyncio.ensure_future(self._check_when_current(service))
        self._checks.add(task)
        task.add_done_callback(self._checks.discard)

    async def _check_when_current(self, service: ApprovalService) -> None:
        """Check the delivery after the HA outage and its grace time."""
        ctx = self._ctx
        if ctx is None:
            return
        states = ctx.states
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(CURRENT_WAIT_SECONDS):
                await states.wait_current()
        recovery = states.last_recovery()
        if recovery is not None:
            delay = (recovery - datetime.now(UTC)).total_seconds()
            if delay > 0:
                await asyncio.sleep(delay)
        if states.current:
            await service.check_delivery()

    async def _rechecker(self) -> None:
        """Check again at an interval while a delivery problem stays."""
        while True:
            await asyncio.sleep(self.recheck_seconds)
            service = self._service
            if service is not None and service.delivery_problems:
                await self._check_when_current(service)

    def _on_change(self, event: ChangeEvent) -> None:
        """End the pending requests of an agent that changed (review M1)."""
        service = self._service
        if service is not None and event.topic == "agents":
            service.on_agent_change(event.id)

    async def stop(self) -> None:
        """Stop listening and expire every pending request."""
        service, self._service = self._service, None
        if self._unsubscribe_agents is not None:
            self._unsubscribe_agents()
            self._unsubscribe_agents = None
        if self._unsubscribe_settings is not None:
            self._unsubscribe_settings()
            self._unsubscribe_settings = None
        ctx, self._ctx = self._ctx, None
        if self._user_task is not None:
            self._user_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._user_task
            self._user_task = None
        tasks = list(self._checks)
        if self._recheck is not None:
            tasks.append(self._recheck)
            self._recheck = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._checks.clear()
        if ctx is not None and self._sub is not None:
            await ctx.ha.unsubscribe(self._sub)
        self._sub = None
        if service is not None:
            await service.close()

    async def _on_connect(self) -> None:
        """Read the HA user of the app's token. Answers from it never count."""
        ctx = self._ctx
        if ctx is None:
            return
        try:
            user: Any = await ctx.ha.command({"type": "auth/current_user"})
        except (HAError, TimeoutError) as err:
            _LOG.warning("cannot read the HA user of the app: %s", err)
            return
        user_id = user.get("id") if isinstance(user, dict) else None
        if isinstance(user_id, str) and user_id:
            self._app_user = user_id
            # The installation check compares this ID with the context user
            # of the app's service calls (README, verification checklist).
            _LOG.info("the app acts as HA user %s", user_id)
        else:
            _LOG.warning("HA returned no user ID for the app's token")
        self._spawn_check()
