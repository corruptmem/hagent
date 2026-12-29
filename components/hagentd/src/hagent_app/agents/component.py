"""The agents component: it owns ``AgentService`` and the agents routes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.api import AgentsApi, CopyAgent, CreateAgent, agent_json
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.agents.service import AgentKinds, AgentService
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvents
from hagent_app.providers.allowed_models import definition_errors, unknown_errors

if TYPE_CHECKING:
    from hagent_app.app import AppContext


_LOG = logging.getLogger(__name__)


class DefinitionChecker:
    """The checks of a definition against outside data: the known and the
    allowed models.

    It holds only the checks. The router gets this object, not the agents
    component, so that it leads to no definition writer (task-31.2 review
    N1).
    """

    __slots__ = ("_allowed", "_known", "kind_checks")

    def __init__(
        self,
        allowed_models: Callable[[str], Sequence[str]] | None = None,
        model_known: Callable[[str, str], bool] | None = None,
    ) -> None:
        self._allowed = allowed_models
        self._known = model_known
        # The checks of one harness against its own settings, by kind: for
        # example the limits of a machine (TASK-210.30).
        self.kind_checks: dict[
            str, Callable[[AgentDefinition], list[dict[str, Any]]]
        ] = {}

    def __call__(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """The errors of the checks, or an empty list. ``allowed_models``
        gives the list of allowed models of the harness of a kind (TASK-109,
        TASK-208.4).
        ``model_known`` refuses a model that the app does not know
        (``model_unknown``, TASK-157)."""
        errors: list[dict[str, Any]] = []
        if self._known is not None:
            errors += unknown_errors(self._known, definition)
        if self._allowed is not None:
            errors += definition_errors(self._allowed(definition.kind), definition)
        kind_check = self.kind_checks.get(definition.kind)
        if kind_check is not None:
            errors += kind_check(definition)
        return errors


class AgentsComponent:
    """Agent definitions, versions and their management API routes."""

    name = "agents"

    def __init__(
        self,
        events: ChangeEvents,
        *,
        default_budget: Callable[[str], float | None] | None = None,
        allowed_models: Callable[[str], Sequence[str]] | None = None,
        model_known: Callable[[str, str], bool] | None = None,
    ) -> None:
        """Each settings callable takes the kind of an agent, and gives the
        harness setting of that harness (TASK-208.4).

        ``default_budget`` gives the default agent budget (task-20).

        ``allowed_models`` gives the list of allowed models (TASK-109). A
        save refuses a model that the list does not allow. A new agent gets a
        model of the list.

        ``model_known`` tells whether the app knows a model (TASK-157). A
        save refuses a model that it does not know (``model_unknown``).
        """
        self._events = events
        self._service: AgentService | None = None
        self.definition_check = DefinitionChecker(allowed_models, model_known)
        self._api = AgentsApi(self.service, default_budget, allowed_models)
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
        # TASK-255.3: a stored agent of a removed kind stays
        # in the database. The app does not load it, and it says so once.
        unsupported = await self._service.unsupported_agents()
        if unsupported:
            _LOG.warning(
                "%d stored agents have a kind that no harness takes; the app "
                "does not load them: %s",
                len(unsupported),
                ", ".join(f"{a['name']} ({a['kind']}, {a['id']})" for a in unsupported),
            )

    async def stop(self) -> None:
        """Release the service."""
        self._service = None
