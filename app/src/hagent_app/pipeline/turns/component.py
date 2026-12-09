"""The turns component: the turn runner and the agent history."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from pydantic_ai.models import Model

from hagent_app.agents.definition import DefaultJob, ModelRef
from hagent_app.agents.job_models import no_harness_defaults
from hagent_app.agents.models import Agent
from hagent_app.agents.prompts import PromptSettings
from hagent_app.common.models import ModelFactory
from hagent_app.pipeline.turns.config import TurnsConfig
from hagent_app.pipeline.turns.epochs import EpochChange, ReviewQueue
from hagent_app.pipeline.turns.history import NewEntry, TurnHistory
from hagent_app.pipeline.turns.models import TurnInput, TurnResult
from hagent_app.pipeline.turns.prompt import KnowledgeContextSource
from hagent_app.pipeline.turns.runner import TurnRunner
from hagent_app.tools import StateView, ToolsComponent

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.providers import ProvidersComponent
    from hagent_app.providers.chat import MeteredModel


_LOG = logging.getLogger(__name__)


def provider_chat_model(
    providers: ProvidersComponent,
    ref: ModelRef,
    agent_id: str,
    cache_lifetime: str | None,
) -> MeteredModel:
    """The metered chat model of ``ref``, with its reasoning effort.

    Each model factory of the app uses it, so that chat, review and
    summary calls send the effort of their model reference.
    """
    return providers.chat_model(
        ref.provider,
        ref.model,
        agent_id=agent_id,
        cache_lifetime=cache_lifetime,
        reasoning_effort=ref.reasoning_effort,
    )


class TurnsUnavailableError(RuntimeError):
    """The turns component has not started."""


class TurnsComponent:
    """Owns the turn runner and the turn history.

    The constructor plugs the history into ``ToolsComponent.history``, so
    that ``memory.search`` reads it. Create this component before the app
    starts, and list it after ``tools`` in ``default_components``.

    The router (task-12) calls ``run_turn``. The Inspect screens (task-19)
    read ``history``. ``default_components`` sets ``history.index`` and
    ``knowledge_context`` from the knowledge component (task-11), and
    ``review_queue`` from the router. A turn returns the review after a
    change of instructions in ``TurnResult.follow_ups``, and the router
    submits it. ``start_epoch`` runs outside the router, so it queues the
    review through ``review_queue``.
    """

    name = "turns"

    def __init__(
        self,
        providers: ProvidersComponent,
        tools: ToolsComponent,
        *,
        model_for: ModelFactory | None = None,
    ) -> None:
        self._providers = providers
        self._tools = tools
        self._model_for = model_for
        self.history = TurnHistory()
        tools.history = self.history
        self.knowledge_context: KnowledgeContextSource | None = None
        self.review_queue: ReviewQueue | None = None
        # The stored prompt texts of the settings of a harness (task-26,
        # TASK-208.4), by kind. The epoch summary reads the summary
        # instructions of the agent's own harness through it.
        self.prompt_settings: Callable[[str], PromptSettings | None] | None = None
        # The harness default of each job model (TASK-168,
        # ``agents/job_models.py``), by kind and job: the epoch summary of a
        # code agent (a manual compaction) uses the default of
        # ``chat_compaction`` of the code harness.
        self.job_default: Callable[[str, DefaultJob], ModelRef | None] = (
            no_harness_defaults
        )
        # The ``tool_result_threshold_chars`` setting (task-37).
        self.tool_result_threshold: Callable[[], int | None] | None = None
        self.tool_result_retention: Callable[[], int | None] | None = None
        self._runner: TurnRunner | None = None

    def _chat_model(
        self, ref: ModelRef, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        return provider_chat_model(self._providers, ref, agent_id, cache_lifetime)

    @property
    def runner(self) -> TurnRunner:
        """The running turn runner. Raise before start."""
        if self._runner is None:
            msg = "the turns component is not running"
            raise TurnsUnavailableError(msg)
        return self._runner

    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: StateView | None = None
    ) -> TurnResult:
        """Run one agent turn. See ``TurnRunner.run_turn``."""
        return await self.runner.run_turn(agent, turn, states=states)

    async def add_fork_marker(
        self, agent_id: str, text: str, turn_id: str | None
    ) -> None:
        """Add the marker of an ended fork to the main history (task-58).

        The router calls it when a fork ends. The marker is a turn entry
        with the source ``fork`` and a short text. The fork turn itself
        never goes into the main history.
        """
        await self.history.append_entry(
            agent_id, NewEntry("turn", text, turn_id, "fork", None)
        )

    async def start_epoch(self, agent: Agent) -> EpochChange:
        """Start a new epoch of the agent history now (manual compaction).

        The chat screen (task-23) calls this when the user asks to compact
        the history. The summary model of the definition compacts the
        current epoch. The new epoch starts with the current base prompt,
        that summary and the latest messages of each recent conversation.
        The call waits for a compaction that runs for the same agent. It
        raises ``TurnsUnavailableError`` before start, and the error of the
        summary model if that fails (the history then does not change).
        Return the epoch change, with the new epoch number and the summary.
        """
        change = await self.runner.start_epoch(agent)
        if self.review_queue is not None:
            for follow_up in change.follow_ups:
                await self.review_queue(agent.id, follow_up.data)
        return change

    async def start(self, ctx: AppContext) -> None:
        """Bind the history to the database and build the runner."""
        config = ctx.config.section("turns", TurnsConfig)
        self.history.bind(ctx.db)
        failed = await self.history.fail_running()
        if failed:
            _LOG.info("marked %d turns from the last run as failed", failed)
        self._runner = TurnRunner(
            self._tools.executor,
            self.history,
            self._model_for or self._chat_model,
            config,
            self.knowledge_context,
        )
        self._runner.epochs.prompt_settings = self.prompt_settings
        self._runner.epochs.job_default = self.job_default
        self._runner.tool_result_threshold = self.tool_result_threshold
        self._runner.tool_result_retention = self.tool_result_retention

    async def stop(self) -> None:
        """Stop the background work and release the database."""
        if self._runner is not None:
            await self._runner.close()
            self._runner = None
        self.history.bind(None)
