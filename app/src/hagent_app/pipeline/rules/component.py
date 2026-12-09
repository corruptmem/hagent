"""The rules component: the rule store, the rule engine and the HA clock."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hagent_app.pipeline.models import ModelAccess
from hagent_app.pipeline.rules.config import RulesConfig
from hagent_app.pipeline.rules.stage import ForkStarter, RuleEngine, SubAgentRunner
from hagent_app.pipeline.rules.store import AgentStateStores, RuleStore
from hagent_app.pipeline.rules.templates import TemplateClock
from hagent_app.providers.retry import RetryPolicy

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.pipeline.stage import RuleOutcome, RuleRequest
    from hagent_app.providers.decisions import DecisionClient
    from hagent_app.tools import ToolsComponent

_LOG = logging.getLogger(__name__)


class RulesUnavailableError(RuntimeError):
    """The rules component has not started."""


class DecisionSource(Protocol):
    """Gives the decision client: ``ProvidersComponent``, or a wrapper that
    records the answers (task-14, ``backtest.RecordingDecisionSource``)."""

    @property
    def decisions(self) -> DecisionClient:
        """The decision client."""
        ...


class RulesComponent:
    """Owns the rule store and the rule engine (design section 10).

    ``default_components`` sets ``scheduler.state_store.rules`` to
    ``agent_state`` (the kind ``rule`` of the self tools), ``PipelineHarness.rules``
    to this component and ``turns.history.rules`` to ``store``. List it after
    ``tools`` and before ``router``: the router runs queued invocations as
    soon as it starts.
    """

    name = "rules"

    def __init__(self, tools: ToolsComponent, providers: DecisionSource) -> None:
        self._tools = tools
        self._providers = providers
        self.store = RuleStore()
        self.agent_state = AgentStateStores({"rule": self.store})
        # The model calls of model-call handlers (ADR 2026-11-22).
        # ``default_components`` sets its model factory, decision client,
        # turn history and skill library.
        self.models = ModelAccess()
        # Runs the sub-agent handlers (task-51.5): ``SubAgentService``.
        self.sub_agents: SubAgentRunner | None = None
        # Starts the forks of fork handlers (task-58): the router.
        self.forks: ForkStarter | None = None
        self._engine: RuleEngine | None = None
        self._clock = TemplateClock()
        self._ctx: AppContext | None = None

    @property
    def engine(self) -> RuleEngine:
        """The running rule engine. Raise before start."""
        if self._engine is None:
            msg = "the rules component is not running"
            raise RulesUnavailableError(msg)
        return self._engine

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        """The ``RuleStage`` of the router."""
        return await self.engine.try_rules(request)

    def clock(self) -> TemplateClock:
        """The clock of the templates, with HA's time zone when known."""
        return self._clock

    async def start(self, ctx: AppContext) -> None:
        """Bind the store and build the engine."""
        config = ctx.config.section("rules", RulesConfig)
        self._ctx = ctx
        self.store.bind(ctx.db)
        self._engine = RuleEngine(
            self.store,
            ctx.db,
            self._tools.executor,
            lambda: self._providers.decisions,
            clock=self.clock,
            retry=RetryPolicy(
                attempts=config.decision_retry_attempts,
                base_delay=config.decision_retry_base_delay,
                max_delay=config.decision_retry_max_delay,
            ),
            render_seconds=config.render_seconds,
            cache_entries=config.cache_entries,
            models=self.models,
        )
        self._engine.sub_agents = self.sub_agents
        self._engine.forks = self.forks
        ctx.ha.add_connect_listener(self._load_time_zone)
        if ctx.ha.connected:
            await self._load_time_zone()

    async def _load_time_zone(self) -> None:
        """Read HA's time zone for ``now()``. Keep the last one on failure."""
        ctx = self._ctx
        if ctx is None:
            return
        try:
            config = await ctx.ha.command({"type": "get_config"})
            name = config.get("time_zone") if isinstance(config, dict) else None
            if isinstance(name, str):
                self._clock = TemplateClock(ZoneInfo(name))
        except ZoneInfoNotFoundError, ValueError:
            _LOG.warning("HA reports an unknown time zone")
        except Exception:
            _LOG.warning("cannot read the HA time zone", exc_info=True)

    async def stop(self) -> None:
        """Release the database."""
        self._engine = None
        self.store.bind(None)
        self._ctx = None
