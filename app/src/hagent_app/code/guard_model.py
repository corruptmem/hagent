"""The judge model of the guarded paths (TASK-109).

The model comes from the installation setting ``guard_judge_model``, which
only the operator sets: an agent cannot choose its own judge, also not
through ``[core]``. The calls go to the meter of the agent with the
purpose ``guard_judge``, so the daily budget of the agent applies, and
they get the retries of the app model factory.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hagent_app.code.capabilities import PurposeModel
from hagent_app.code.guard import PURPOSE
from hagent_app.providers.retry import agent_model, retrying_like

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from hagent_app.agents.definition import ModelRef
    from hagent_app.agents.models import Agent
    from hagent_app.turns.summaries import ModelFactory


def judge_model(model_for: ModelFactory, ref: ModelRef, agent: Agent) -> Model:
    """The judge model ``ref`` for the guarded paths of ``agent``. It
    raises when the app cannot build the model, for example a model that
    the allowed models do not allow."""
    built = model_for(ref, agent.id)
    plain, _ = agent_model(built)
    return retrying_like(built, PurposeModel(plain, PURPOSE))
