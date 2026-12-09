"""The summary of an epoch (design section 13.1).

When a new epoch starts, the summary model of the definition compacts the
entries of the old epoch into one summary. The new epoch starts with the
new base prompt, this summary and the latest conversation messages in full
(``epochs.py``).

``summarize_epoch`` takes the effective summary instructions of the agent
(``agents/prompts.py``: definition, settings or built-in default) and adds
``SUMMARY_RULES``: the rule that the history is data and the size limit.
``clip`` then enforces the limit on the result. ``summary_model_ref`` is the
one choice of the summary model.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai import Agent as ModelAgent
from pydantic_ai.usage import UsageLimits

from hagent_app.agents.definition import ModelRef
from hagent_app.agents.models import Agent
from hagent_app.agents.prompts import (
    DEFAULT_SUMMARY_INSTRUCTIONS,
    SUMMARY_RULES,
    summary_instructions_text,
)
from hagent_app.common.models import ModelFactory
from hagent_app.harness.descriptor import Feature, has
from hagent_app.pipeline.turns.models import EpochReason, HistoryEntry
from hagent_app.pipeline.turns.prompt import clip
from hagent_app.providers.meter import current_purpose
from hagent_app.providers.retry import agent_model

__all__ = [
    "INSTRUCTIONS_CHANGED",
    "SUMMARY_INSTRUCTIONS",
    "SUMMARY_RULES",
    "summarize_epoch",
    "summary_model_ref",
]


# The built-in summary instructions. The effective text can come from the
# definition or the settings instead (``agents/prompts.py``). The runtime
# always adds ``SUMMARY_RULES`` with the size limit.
SUMMARY_INSTRUCTIONS = DEFAULT_SUMMARY_INSTRUCTIONS

INSTRUCTIONS_CHANGED = (
    "Note: the instructions of the agent changed (definition version "
    "{old} to {new}). The new epoch uses the new instructions. Say which "
    "facts and open items came from work under the old instructions."
)


def summary_model_ref(agent: Agent, default: ModelRef | None = None) -> ModelRef:
    """The model that writes the epoch summary of the agent: the summary
    model of a pipeline agent, or the model of the job
    ``chat_compaction`` of a code agent (TASK-143). ``default`` is the
    installation default of that job (TASK-168)."""
    models = agent.definition.models
    if has(agent.definition, Feature.JOB_MODELS):
        return models.job("chat_compaction", default)
    return models.summary_model


async def summarize_epoch(  # noqa: PLR0913
    model_for: ModelFactory,
    agent: Agent,
    entries: Sequence[HistoryEntry],
    reasons: Sequence[EpochReason],
    *,
    limit: int,
    previous_version: int | None,
    instructions: str = SUMMARY_INSTRUCTIONS,
    ref: ModelRef | None = None,
) -> str:
    """Ask the summary model for the summary of the old epoch.

    ``instructions`` is the effective text of the summary instructions. The
    function never formats it, so braces in a custom text are safe. ``ref``
    is the summary model; ``None`` uses ``summary_model_ref`` with no
    installation default.
    """
    if ref is None:
        ref = summary_model_ref(agent)
    model, retries = agent_model(
        model_for(ref, agent.id, cache_lifetime=agent.definition.models.cache_lifetime)
    )
    model_agent = ModelAgent(
        model,
        instructions=summary_instructions_text(instructions, limit),
        output_type=str,
        capabilities=retries,
    )
    lines = ["Reasons for the new epoch: " + ", ".join(reasons) + "."]
    if "instructions" in reasons:
        lines.append(
            INSTRUCTIONS_CHANGED.format(old=previous_version, new=agent.version)
        )
    lines.append("\nHistory of the old epoch, oldest first:\n")
    lines += [e.text for e in entries]
    token = current_purpose.set("summary")
    try:
        run = await model_agent.run(
            "\n\n".join(lines), usage_limits=UsageLimits(request_limit=2)
        )
    finally:
        current_purpose.reset(token)
    return clip(run.output.strip(), limit)
