"""The agents component: it owns ``AgentService`` and the agents routes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.api import AgentsApi, InstalledSkills
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.agents.prompts import PromptSettings
from hagent_app.agents.service import AgentKinds, AgentService
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvents
from hagent_app.providers.allowed_models import definition_errors, unknown_errors
from hagent_app.providers.cache import CacheTable, cache_lifetime_errors
from hagent_app.skills_library import SharedNames, check_library, unknown_names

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

    __slots__ = ("_allowed", "_known", "_table", "kind_checks", "shared_skills")

    def __init__(
        self,
        table: CacheTable | None,
        allowed_models: Callable[[str], Sequence[str]] | None = None,
        model_known: Callable[[str, str], bool] | None = None,
    ) -> None:
        self._table = table
        self._allowed = allowed_models
        self._known = model_known
        # The names of the shared skills (the skills component, TASK-230).
        self.shared_skills: SharedNames | None = None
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
        (``model_unknown``, TASK-157). Each library skill must be in the
        skill library (TASK-115) or a shared skill (TASK-230)."""
        errors: list[dict[str, Any]] = []
        names = definition.library_skills or ()
        unknown = set(unknown_names(names, self.shared_skills))
        errors += [
            {
                "loc": ["library_skills", index],
                "msg": f"no skill of the library and no installed skill is {name!r}",
                "type": "unknown_library_skill",
            }
            for index, name in enumerate(names)
            if name in unknown
        ]
        if self._known is not None:
            errors += unknown_errors(self._known, definition)
        if self._allowed is not None:
            errors += definition_errors(self._allowed(definition.kind), definition)
        kind_check = self.kind_checks.get(definition.kind)
        if kind_check is not None:
            errors += kind_check(definition)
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
        default_budget: Callable[[str], float | None] | None = None,
        prompt_settings: Callable[[str], PromptSettings | None] | None = None,
        cache_table: CacheTable | None = None,
        default_cache_lifetime: Callable[[str], str | None] | None = None,
        allowed_models: Callable[[str], Sequence[str]] | None = None,
        library_default: Callable[[str], tuple[str, ...]] | None = None,
        model_known: Callable[[str, str], bool] | None = None,
    ) -> None:
        """Each settings callable takes the kind of an agent, and gives the
        harness setting of that harness (TASK-208.4).

        ``default_budget`` gives the default agent budget (task-20).

        ``prompt_settings`` gives the stored prompt texts (task-26).

        ``cache_table`` is the prompt cache lifetime table (task-29). A save
        refuses a chat-model cache lifetime that the table does not list for
        the model. ``default_cache_lifetime`` gives the settings default.

        ``allowed_models`` gives the list of allowed models (TASK-109). A
        save refuses a model that the list does not allow.

        ``model_known`` tells whether the app knows a model (TASK-157). A
        save refuses a model that it does not know (``model_unknown``).

        ``library_default`` gives the default set of library skills
        (TASK-115). A new code agent with no ``library_skills`` gets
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
        self._library_default = library_default
        # The kind of each agent (TASK-208.4): the settings read the harness
        # settings of an agent with it.
        self.kinds = AgentKinds()

    def use_shared_skills(self, names: SharedNames, listed: InstalledSkills) -> None:
        """Let a code agent select the shared skills (TASK-230)."""
        self.definition_check.shared_skills = names
        self._api.installed_skills = listed

    def bind_harness_runs(self, runs: Callable[[str], bool]) -> None:
        """Tell "check again" whether a runtime of a kind is bound
        (TASK-210.10)."""
        self._api.harness_runs = runs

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
        return self._api.agent_json(agent)

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return self._api.routes()

    async def start(self, ctx: AppContext) -> None:
        """Bind the service to the database. Log an error when the skill
        library lacks the default set (TASK-115): each save of a code agent
        that selects a missing skill then fails."""
        check_library()
        self._api.config = ctx.config
        self._service = AgentService(
            ctx.db,
            self._events,
            self.definition_check,
            library_default=self._library_default,
            shared_skills=self.definition_check.shared_skills,
            kinds=self.kinds,
        )
        await self.kinds.load(ctx.db)
        # TASK-255.3: a stored agent of a removed kind (the pipeline) stays
        # in the database. The app does not load it, and it says so once.
        unsupported = await self._service.unsupported_agents()
        if unsupported:
            _LOG.warning(
                "%d stored agents have a kind that no harness takes; the app "
                "does not load them: %s",
                len(unsupported),
                ", ".join(f"{a['name']} ({a['kind']}, {a['id']})" for a in unsupported),
            )

    def check_definition(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """The errors of the checks against outside data (the cache lifetime
        table). A save and a test invocation with a draft run them."""
        return self.definition_check(definition)

    def _cache_lifetimes(self) -> dict[str, Any]:
        assert self._cache_table is not None  # noqa: S101 - set by the caller
        data = self._cache_table.to_data()
        defaults: dict[str, str | None] = {}
        for kind in DESCRIPTORS.kinds():
            value = None
            if self._default_cache_lifetime is not None:
                try:
                    value = self._default_cache_lifetime(kind)
                except RuntimeError:
                    value = None
            defaults[kind] = value
        # TASK-208.4: the default of each harness. ``default_cache_lifetime``
        # is the default of the default harness.
        data["default_cache_lifetimes"] = defaults
        data["default_cache_lifetime"] = defaults.get(DESCRIPTORS.default_kind() or "")
        return data

    async def stop(self) -> None:
        """Release the service."""
        self._service = None
