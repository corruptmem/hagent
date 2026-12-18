"""The metered chat model of a model reference (moved from
``pipeline/turns/component.py`` in TASK-255.3)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hagent_app.agents.definition import ModelRef
    from hagent_app.providers import ProvidersComponent
    from hagent_app.providers.chat import MeteredModel


def provider_chat_model(
    providers: ProvidersComponent,
    ref: ModelRef,
    agent_id: str,
    cache_lifetime: str | None,
) -> MeteredModel:
    """The metered chat model of ``ref``, with its reasoning effort.

    Each model factory of the app uses it, so that each call sends the
    effort of its model reference.
    """
    return providers.chat_model(
        ref.provider,
        ref.model,
        agent_id=agent_id,
        cache_lifetime=cache_lifetime,
        reasoning_effort=ref.reasoning_effort,
    )
