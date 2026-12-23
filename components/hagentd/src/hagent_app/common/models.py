"""The chat model factory that the tools use."""

from __future__ import annotations

from typing import Protocol

from pydantic_ai.models import Model

from hagent_app.agents.definition import ModelRef


class ModelFactory(Protocol):
    """Builds the chat model for a model reference and an agent ID. The
    factory sends the ``reasoning_effort`` of ``ref``."""

    def __call__(self, ref: ModelRef, agent_id: str, /) -> Model: ...
