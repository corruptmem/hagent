"""The knowledge component: stores, the search index and the embedder.

``default_components()`` creates the component before the app starts and
gives ``component.tools_store`` and ``component.entity_search`` to
``ToolsComponent``. Both forward to the running service. Before the start,
the knowledge tools return ``unavailable``, and ``ha.find_entities`` uses its
own word match.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.knowledge import vectors
from hagent_app.knowledge.config import KnowledgeConfig
from hagent_app.knowledge.context import (
    DEFAULT_INDEX_ENTRIES,
    DEFAULT_MAIN_FILE_MAX_CHARS,
    TurnContext,
    build_turn_context,
)
from hagent_app.knowledge.embedder import EmbeddingModel
from hagent_app.knowledge.entities import EntityCatalog
from hagent_app.knowledge.history import HistoryIndex
from hagent_app.knowledge.index import SearchIndex
from hagent_app.knowledge.prune import StorePrune
from hagent_app.knowledge.service import KnowledgeService
from hagent_app.knowledge.type_models import Confirm, EmbeddingCosts, TypeModels
from hagent_app.knowledge.type_stores import AgentTypeStores
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.embeddings import EmbeddingClient
from hagent_app.storage import Database
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.registry import RegistryHandle, RegistrySnapshot

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.providers import ProvidersComponent

_LOG = logging.getLogger(__name__)


class KnowledgeComponent:
    """Owns ``KnowledgeService``, ``HistoryIndex`` and ``EntityCatalog``."""

    name = "knowledge"

    def __init__(
        self,
        events: ChangeEvents | None = None,
        *,
        providers: ProvidersComponent | None = None,
        registry: RegistryHandle | None = None,
        embedding_client: EmbeddingClient | None = None,
        embedding_costs: EmbeddingCosts | None = None,
    ) -> None:
        self._events = events
        self._providers = providers
        # Only the registry, never the tools component (review N1).
        self._registry = registry
        self._client_override = embedding_client
        self._costs = embedding_costs if embedding_costs is not None else providers
        self._unsubscribe: Callable[[], None] | None = None
        self._db: Database | None = None
        self._service: KnowledgeService | None = None
        self.config = KnowledgeConfig()
        self.index: SearchIndex | None = None
        self.models: TypeModels | None = None
        self.history: HistoryIndex | None = None
        self.catalog: EntityCatalog | None = None
        self.tools_store = _ToolsStore(self)
        self.entity_search = _EntitySearch(self)
        self.history_index = _TurnIndex(self)
        # The background prune of deleted stores (TASK-221).
        self.store_prune = StorePrune(events)

    def service(self) -> KnowledgeService:
        """The running service. Raise ``ApiError`` 503 before start."""
        if self._service is None:
            raise ApiError(503, "not_ready", "the knowledge component is not running")
        return self._service

    def running_service(self) -> KnowledgeService | None:
        """The running service, or ``None``."""
        return self._service

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        from hagent_app.knowledge.api import KnowledgeApi  # noqa: PLC0415

        return KnowledgeApi(self).routes()

    def _client(self) -> EmbeddingClient | None:
        if self._client_override is not None:
            return self._client_override
        if self._providers is None:
            return None
        try:
            return self._providers.embeddings
        except RuntimeError:
            return None

    async def start(self, ctx: AppContext) -> None:
        """Load sqlite-vec, start the embedders and build the entity catalogue."""
        self.config = config = ctx.config.section("knowledge", KnowledgeConfig)
        self._db = ctx.db
        index = SearchIndex(ctx.db, max_distance=config.max_vector_distance)
        if config.load_sqlite_vec:
            index.vector_reason = await ctx.db.run(vectors.load)
        else:
            index.vector_reason = "sqlite-vec is turned off in the options"
        models = TypeModels(
            ctx.db,
            index,
            self._client,
            config=config,
            costs=lambda: self._costs,
            option_budget_usd=ctx.config.section(
                "providers", ProvidersConfig
            ).installation_daily_budget_usd,
        )
        await models.start()
        self.index, self.models = index, models
        self.history = HistoryIndex(ctx.db, index, models.wake)
        self.catalog = EntityCatalog(ctx.db, index, ctx.states, models.wake)
        self._service = KnowledgeService(
            ctx.db,
            index,
            events=self._events,
            on_change=models.wake,
            default_size_limit=config.default_size_limit,
        )
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_event)
        registry = self._registry.registry if self._registry is not None else None
        if registry is not None:
            registry.add_reload_listener(self._on_reload)
            last = registry.last()
            if last is not None:
                await self._on_reload(last)
        self.store_prune.start(ctx.db)

    async def stop(self) -> None:
        """Stop the store prune and the embedders."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        await self.store_prune.stop()
        if self.models is not None:
            await self.models.stop()
        self._service = None

    def _on_event(self, event: ChangeEvent) -> None:
        """The first agent of a type starts the vectors of the entity
        catalogue and of the reference store for that type."""
        if self.models is None:
            return
        if event.topic == "agents" and event.action == "created":
            self.models.wake()
        elif event.topic == "settings":
            # A new key or a higher budget can end the reason of a failure.
            self.models.retry_now()

    async def _on_reload(self, snapshot: RegistrySnapshot) -> None:
        if self.catalog is None:
            return
        try:
            await self.catalog.rebuild(snapshot)
        except Exception:
            _LOG.exception("cannot build the entity catalogue")

    async def turn_context(
        self,
        definition: AgentDefinition,
        index_entries: int = DEFAULT_INDEX_ENTRIES,
        main_file_max_chars: int = DEFAULT_MAIN_FILE_MAX_CHARS,
    ) -> TurnContext:
        """The knowledge part of an agent turn (design sections 9.5, 13.4)."""
        return await build_turn_context(
            self.service(),
            definition,
            index_entries=index_entries,
            main_file_max_chars=main_file_max_chars,
        )

    # ---------------------------------------------------------- settings

    def type_models(self) -> TypeModels:
        """The embedding models. Raise ``ApiError`` 503 before start."""
        if self.models is None:
            raise ApiError(503, "not_ready", "the knowledge component is not running")
        return self.models

    async def set_embedding_model(
        self, kind: str, model: EmbeddingModel | None, *, confirm: Confirm
    ) -> None:
        """Change the embedding model of an agent type (``TypeModels.change``)."""
        await self.type_models().change(kind, model, confirm=confirm)
        if self._events is not None:
            self._events.publish("knowledge", "settings_changed", kind, {})

    async def change_store(  # noqa: PLR0913 - keyword-only options
        self,
        store_id: str,
        *,
        kind: str | None,
        confirm: Confirm,
        name: str | None,
        description: str | None,
        size_limit: int | None,
    ) -> dict[str, Any]:
        """Change a store for the operator. The move to another agent type
        needs a confirmation when texts need a vector of the model of that
        type. A refusal changes nothing."""
        service = self.service()
        changes: dict[str, Any] = {
            "kind": kind,
            "name": name,
            "description": description,
            "size_limit": size_limit,
        }
        if kind is not None and (await service.store(store_id))["agent_kind"] != kind:
            # Before the estimate: no question about a change that fails.
            await service.check_update(store_id, **changes)
            await self.type_models().confirm_store(store_id, kind, confirm=confirm)
        return await service.update_store(store_id, **changes)

    async def status(self, kind: str) -> dict[str, Any]:
        """The state of the index of an agent type, for the UI."""
        embedder = self.type_models().embedders[kind]
        index = self.index
        assert index is not None  # noqa: S101 - set with the models
        model = embedder.model
        reason = index.vector_reason
        if reason is None and model is None:
            reason = "no embedding model is set"
        if reason is None and embedder.search_error:
            reason = f"the embedding provider failed: {embedder.search_error}"
        in_use = embedder.search_model
        missing = [] if model is None else await embedder.missing(model)
        skipped = embedder.budget_skipped if model is not None else ()
        return {
            "kind": kind,
            "search_mode": "hybrid" if reason is None else "keyword",
            "fallback_reason": reason,
            "sqlite_vec": index.vectors_loaded,
            "embedding": model.to_data() if model else None,
            "search_embedding": in_use.to_data() if in_use else None,
            "pending_embeddings": sum(p.texts for p in missing),
            "last_error": embedder.last_error,
            "budget_skipped_agents": list(skipped),
            "budget_skipped_texts": [
                {"agent_id": p.agent_id, "texts": p.texts}
                for p in missing
                if p.agent_id in skipped
            ],
            "entity_catalog": self.catalog.size if self.catalog else 0,
        }


def _running(component: KnowledgeComponent) -> KnowledgeService:
    service = component.running_service()
    if service is None:
        msg = "knowledge stores are not available yet"
        raise ToolUnavailableError(msg)
    return service


class _ToolsStore:
    """The ``KnowledgeStores`` that the tool executor gets at build time."""

    def __init__(self, component: KnowledgeComponent) -> None:
        self._component = component

    def for_kind(self, kind: str) -> AgentTypeStores:
        return _running(self._component).for_kind(kind)


class _EntitySearch:
    """The ``EntitySearch`` that the tool executor gets at build time."""

    def __init__(self, component: KnowledgeComponent) -> None:
        self._component = component

    async def rank_entities(
        self,
        query: str,
        entity_ids: Sequence[str],
        limit: int,
        *,
        kind: str,
        agent_id: str | None = None,
    ) -> list[str]:
        catalog = self._component.catalog
        if catalog is None:
            msg = "the entity catalogue is not running"
            raise RuntimeError(msg)
        return await catalog.rank_entities(
            query, entity_ids, limit, kind=kind, agent_id=agent_id
        )


def _history(component: KnowledgeComponent) -> HistoryIndex:
    history = component.history
    if history is None:
        msg = "the history index is not running"
        raise ToolUnavailableError(msg)
    return history


class _TurnIndex:
    """The ``HistoryIndex`` of ``pipeline/turns/history.py`` that ``TurnHistory`` gets
    at build time. It forwards to the running history index."""

    def __init__(self, component: KnowledgeComponent) -> None:
        self._component = component

    async def index_history(self, agent_id: str, record: Mapping[str, Any]) -> None:
        await _history(self._component).index_history(agent_id, record)

    async def index_conversation(
        self, agent_id: str, conversation_id: str, record: Mapping[str, Any]
    ) -> None:
        await _history(self._component).index_conversation(
            agent_id, conversation_id, record
        )

    async def index_record(  # noqa: PLR0913
        self,
        agent_id: str,
        record_id: str,
        text: str,
        *,
        kind: str,
        source: str | None = None,
        conversation_id: str | None = None,
        at: str | None = None,
    ) -> None:
        await _history(self._component).index_record(
            agent_id,
            record_id,
            text,
            kind=kind,
            source=source,
            conversation_id=conversation_id,
            at=at,
        )

    async def search_history(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        *,
        charge_agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return await _history(self._component).search_history(
            agent_id, query, filters, limit, charge_agent_id=charge_agent_id
        )
