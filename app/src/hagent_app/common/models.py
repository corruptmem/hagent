"""The chat model factory that the harnesses share."""

from __future__ import annotations

from typing import Protocol

from pydantic_ai.models import Model

from hagent_app.agents.definition import ModelRef


class ModelFactory(Protocol):
    """Builds the chat model for a model reference and an agent ID.

    ``cache_lifetime`` is the prompt cache lifetime of the agent definition
    (``models.cache_lifetime``). The factory sends it only to a model that
    supports it. The factory sends the ``reasoning_effort`` of ``ref``.
    """

    def __call__(
        self, ref: ModelRef, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model: ...
