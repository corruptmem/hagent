"""The agents component: it owns ``AgentService`` and the agents routes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.api import AgentsApi, CopyAgent, CreateAgent, agent_json
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.agents.service import AgentKinds, AgentService
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvents

if TYPE_CHECKING:
    from hagent_app.app import AppContext


_LOG = logging.getLogger(__name__)


class DefinitionChecker:
    """The checks of a definition against outside data: the settings of a
    harness. An effort cap has no check: a cap for a model that the app does
    not know or not allow has no effect, and must block no save (TASK-247).

    It holds only the checks. The router gets this object, not the agents
    component, so that it leads to no definition writer (task-31.2 review
    N1).
    """

    __slots__ = ("kind_checks",)

    def __init__(self) -> None:
        # The checks of one harness against its own settings, by kind: for
        # example the limits of a machine (TASK-210.30).
        self.kind_checks: dict[
            str, Callable[[AgentDefinition], list[dict[str, Any]]]
        ] = {}

    def __call__(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """The errors of the checks, or an empty list."""
        kind_check = self.kind_checks.get(definition.kind)
        return [] if kind_check is None else kind_check(definition)


class AgentsComponent:
    """Agent definitions, versions and their management API routes."""

    name = "agents"

    def __init__(
        self,
        events: ChangeEvents,
        *,
        default_budget: Callable[[str], float | None] | None = None,
    ) -> None:
        """``default_budget`` takes the kind of an agent, and gives the
        default agent budget of that harness (task-20, TASK-208.4)."""
        self._events = events
        self._service: AgentService | None = None
        self.definition_check = DefinitionChecker()
        self._api = AgentsApi(self.service, default_budget)
        # The kind of each agent (TASK-208.4): the settings read the harness
        # settings of an agent with it.
        self.kinds = AgentKinds()

    def bind_harness_runs(self, runs: Callable[[str], bool]) -> None:
        """Tell "check again" whether a runtime of a kind is bound
        (TASK-210.10)."""
        self._api.harness_runs = runs

    def bind_new_agents(
        self,
        kind: str,
        create: CreateAgent,
        copy: CopyAgent,
    ) -> None:
        """The harness ``kind`` adds its own parts to each new agent
        (TASK-261.2)."""
        self._api.creators[kind] = create
        self._api.copiers[kind] = copy

    def bind_definition_sync(
        self, kind: str, sync: Callable[[str], Awaitable[None]]
    ) -> None:
        """Publish a harness's definition files before a management save answers."""
        self._api.definition_sync[kind] = sync

    def service(self) -> AgentService:
        """The running service. Raise ``ApiError`` 503 before start."""
        if self._service is None:
            raise ApiError(503, "not_ready", "the agents component is not running")
        return self._service

    def new_agent_defaults(self, kind: str | None = None) -> dict[str, Any]:
        """The definition data of a new agent of ``kind``, as ``GET
        api/agents/defaults``."""
        return self._api.new_agent_defaults(kind)

    def agent_json(self, agent: Agent) -> dict[str, Any]:
        """The JSON form of an agent, as ``GET api/agents/{id}``."""
        return agent_json(agent)

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return self._api.routes()

    async def start(self, ctx: AppContext) -> None:
        """Bind the service to the database."""
        self._api.config = ctx.config
        self._service = AgentService(
            ctx.db,
            self._events,
            self.definition_check,
            kinds=self.kinds,
        )
        await self.kinds.load(ctx.db)
        # A stored agent that the app cannot run stays in the database. The app
        # does not load it, and it says so once.
        unsupported = await self._service.unsupported_agents()
        if old := [a for a in unsupported if a.reason == "kind"]:
            _LOG.warning(
                "%d stored agents have a kind that no harness takes; the app "
                "does not load them: %s",
                len(old),
                ", ".join(f"{a.name} ({a.kind}, {a.id})" for a in old),
            )
        if bad := [a for a in unsupported if a.reason == "definition"]:
            _LOG.warning(
                "%d stored agents have a definition that this release cannot "
                "read, so they do not load; restore an earlier version or delete "
                "them in the agents list: %s",
                len(bad),
                "; ".join(f"{a.name} ({a.id}): {a.problem}" for a in bad),
            )

    async def stop(self) -> None:
        """Release the service."""
        self._service = None
