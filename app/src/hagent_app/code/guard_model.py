"""The judge model of the guarded paths (TASK-109): the summary model of
the agent, with the meter purpose ``guard_judge`` and the retries of the
summary model."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hagent_app.code.capabilities import PurposeModel
from hagent_app.code.guard import PURPOSE
from hagent_app.providers.retry import agent_model, retrying_like

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from hagent_app.agents.models import Agent
    from hagent_app.turns.summaries import ModelFactory


def judge_model(model_for: ModelFactory, agent: Agent) -> Model:
    """The judge model of ``agent``."""
    definition = agent.definition
    summary = model_for(
        definition.models.summary_model,
        agent.id,
        cache_lifetime=definition.models.cache_lifetime,
    )
    plain, _ = agent_model(summary)
    return retrying_like(summary, PurposeModel(plain, PURPOSE))
