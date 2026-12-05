"""The agents component: it owns ``AgentService`` and the agents routes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.api import AgentsApi
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.agents.prompts import PromptSettings
from hagent_app.agents.service import AgentService
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvents
from hagent_app.providers.allowed_models import definition_errors, unknown_errors
from hagent_app.providers.cache import CacheTable, cache_lifetime_errors
from hagent_app.skills_library import check_library, unknown_names

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)


class DefinitionChecker:
    """The checks of a definition against outside data: the prompt cache
    lifetime table (task-29).

    It holds only the table. The router gets this object, not the agents
    component, so that it leads to no definition writer (task-31.2 review
    N1).
    """

    __slots__ = ("_allowed", "_known", "_table")

    def __init__(
        self,
        table: CacheTable | None,
        allowed_models: Callable[[], Sequence[str]] | None = None,
        model_known: Callable[[str, str], bool] | None = None,
    ) -> None:
        self._table = table
        self._allowed = allowed_models
        self._known = model_known

    def __call__(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """The errors of the checks, or an empty list. ``allowed_models``
        gives the installation list of allowed models (TASK-109).
        ``model_known`` refuses a model that the app does not know
        (``model_unknown``, TASK-157). Each library skill must be in the
        skill library (TASK-115)."""
        errors: list[dict[str, Any]] = []
        names = definition.library_skills or ()
        unknown = set(unknown_names(names))
        errors += [
            {
                "loc": ["library_skills", index],
                "msg": f"the skill library has no skill {name!r}",
                "type": "unknown_library_skill",
            }
            for index, name in enumerate(names)
            if name in unknown
        ]
        if self._known is not None:
            errors += unknown_errors(self._known, definition)
        if self._allowed is not None:
            errors += definition_errors(self._allowed(), definition)
        if self._table is not None:
            chat = definition.models.chat
            errors += cache_lifetime_errors(
                self._table, chat.provider, chat.model, definition.models.cache_lifetime
            )
        return errors


class AgentsComponent:
    """Agent definitions, versions and their management API routes."""

    name = "agents"

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        events: ChangeEvents,
        *,
        default_budget: Callable[[], float | None] | None = None,
        prompt_settings: PromptSettings | None = None,
        cache_table: CacheTable | None = None,
        default_cache_lifetime: Callable[[], str | None] | None = None,
        code_agents: Callable[[], bool] | None = None,
        allowed_models: Callable[[], Sequence[str]] | None = None,
        library_default: Callable[[], tuple[str, ...]] | None = None,
        model_known: Callable[[str, str], bool] | None = None,
    ) -> None:
        """``default_budget`` gives the settings default agent budget (task-20).

        ``prompt_settings`` gives the stored prompt texts of the settings
        (task-26).

        ``cache_table`` is the prompt cache lifetime table (task-29). A save
        refuses a chat-model cache lifetime that the table does not list for
        the model. ``default_cache_lifetime`` gives the settings default.

        ``code_agents`` gives the installation setting ``code_agents``. With
        no value or False, a create or copy of a code agent fails.

        ``allowed_models`` gives the installation list of allowed models
        (TASK-109). A save refuses a model that the list does not allow.

        ``model_known`` tells whether the app knows a model (TASK-157). A
        save refuses a model that it does not know (``model_unknown``).

        ``library_default`` gives the installation default set of library
        skills (TASK-115). A new code agent with no ``library_skills`` gets
        it.
        """
        self._events = events
        self._service: AgentService | None = None
        self._cache_table = cache_table
        self.definition_check = DefinitionChecker(
            cache_table, allowed_models, model_known
        )
        self._api = AgentsApi(
            self.service,
            default_budget,
            prompt_settings,
            cache_lifetimes=self._cache_lifetimes if cache_table else None,
        )
        self._default_cache_lifetime = default_cache_lifetime
        self._code_agents = code_agents
        self._library_default = library_default

    def service(self) -> AgentService:
        """The running service. Raise ``ApiError`` 503 before start."""
        if self._service is None:
            raise ApiError(503, "not_ready", "the agents component is not running")
        return self._service

    def new_agent_defaults(self) -> dict[str, Any]:
        """The definition data of a new agent, as ``GET api/agents/defaults``."""
        return self._api.new_agent_defaults()

    def agent_json(self, agent: Agent) -> dict[str, Any]:
        """The JSON form of an agent, as ``GET api/agents/{id}``."""
        return self._api.agent_json(agent)

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return self._api.routes()

    async def start(self, ctx: AppContext) -> None:
        """Bind the service to the database. Log an error when the skill
        library lacks the default set (TASK-115): each save of a code agent
        that selects a missing skill then fails."""
        check_library()
        self._service = AgentService(
            ctx.db,
            self._events,
            self.definition_check,
            self._code_agents,
            library_default=self._library_default,
        )
        # Design-code-first 18: a code agent has no private store. The
        # migration is a clean-up, not a safety check: a failure rolls back,
        # logs and lets the app start. The next start tries again.
        try:
            await self._service.retire_code_private_stores()
        except Exception:
            _LOG.exception("the migration of the private stores of code agents failed")

    def check_definition(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """The errors of the checks against outside data (the cache lifetime
        table). A save and a test invocation with a draft run them."""
        return self.definition_check(definition)

    def _cache_lifetimes(self) -> dict[str, Any]:
        assert self._cache_table is not None  # noqa: S101 - set by the caller
        data = self._cache_table.to_data()
        default = None
        if self._default_cache_lifetime is not None:
            try:
                default = self._default_cache_lifetime()
            except RuntimeError:
                default = None
        data["default_cache_lifetime"] = default
        return data

    async def stop(self) -> None:
        """Release the service."""
        self._service = None
