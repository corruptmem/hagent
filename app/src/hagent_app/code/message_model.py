"""The model of a chat message (TASK-161).

The operator can choose the model and the reasoning effort of one chat
message. The chat route checks the choice (``chat/component.py``). The
message keeps it under ``model`` in the pending wake:
``{"provider": ..., "model": ..., "reasoning_effort": ...}``. A message
with no choice has no ``model``: the turn uses the chat model of the
definition.

Rules:

- A turn runs on one model. A turn that a chat message with a choice
  starts uses that model and effort for each request of the turn, also for
  the jobs that use the chat model (``with_chat_model``).
- A message joins a running turn only when it has the same choice as the
  turn. Another message waits in the pending wake for the next turn
  (``hold_other_models``). A model switch in a running turn would change
  the prompt cache, the context limit and the meter of the requests that
  are already in flight.
- A new turn takes the choice of the oldest waiting chat message. The
  messages with another choice wait for the turn after it.
- The turn checks the choice again before it starts (``usable``): the
  installation list of allowed models can change while a message waits.
  A choice that is no longer allowed falls back to the chat model of the
  definition. The provider also checks each call.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from typing import Any

from hagent_app.agents.definition import ModelRef
from hagent_app.agents.models import Agent
from hagent_app.chat.queries import MODEL_KEY
from hagent_app.code.wakes import Wake


def message_model(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """The model choice of one chat message, or ``None``."""
    found = message.get(MODEL_KEY)
    if not isinstance(found, Mapping):
        return None
    provider, model = found.get("provider"), found.get("model")
    if not isinstance(provider, str) or not isinstance(model, str):
        return None
    effort = found.get("reasoning_effort")
    return {
        "provider": provider,
        "model": model,
        "reasoning_effort": effort if isinstance(effort, str) else None,
    }


def wake_model(wake: Wake) -> dict[str, Any] | None:
    """The model choice of a turn: the choice of its first chat message.
    Each chat message of a turn has the same choice."""
    for message in wake.chat:
        return message_model(message)
    return None


def hold_other_models(wake: Wake, model: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Take the chat messages with a choice other than ``model`` out of
    ``wake`` and return them. The caller puts them back after the take."""
    held = [m for m in wake.chat if message_model(m) != model]
    if held:
        wake.chat = [m for m in wake.chat if message_model(m) == model]
    return held


def first_model(wake: Wake) -> dict[str, Any] | None:
    """The choice of the oldest chat message of a pending wake, or
    ``None``."""
    if not wake.chat:
        return None
    oldest = min(wake.chat, key=lambda m: str(m.get("at") or ""))
    return message_model(oldest)


def to_ref(model: Mapping[str, Any]) -> ModelRef:
    """The model reference of a choice."""
    return ModelRef.model_validate(
        {
            "provider": model["provider"],
            "model": model["model"],
            "reasoning_effort": model.get("reasoning_effort"),
        }
    )


def with_chat_model(agent: Agent, model: Mapping[str, Any]) -> Agent:
    """A copy of ``agent`` whose chat model is the choice ``model``. A
    choice of the chat model of the agent with no effort keeps the effort of
    the agent: the chip of the chat shows that effort. The chat model of the
    agent is the one of its runtime settings (TASK-82.2), else the one of
    the definition. The copy has the choice in the definition and no chat
    model in its runtime settings, so ``effective`` gives the choice."""
    definition = agent.definition
    ref = to_ref(model)
    chat = agent.effective.models.chat
    if (
        ref.reasoning_effort is None
        and ref.provider == chat.provider
        and ref.model == chat.model
    ):
        ref = chat
    models = definition.models.model_copy(update={"chat": ref})
    runtime = None if agent.runtime is None else agent.runtime.without("models.chat")
    return dataclasses.replace(
        agent,
        definition=definition.model_copy(update={"models": models}),
        runtime=runtime,
    )


def usable(
    model: Mapping[str, Any],
    known: Callable[[str, str], bool] | None,
    allowed: Callable[[str, str], bool] | None,
) -> bool:
    """True when the app knows the model of the choice and the
    installation list of allowed models allows it."""
    provider, name = str(model["provider"]), str(model["model"])
    if known is not None and not known(provider, name):
        return False
    return allowed is None or allowed(provider, name)


__all__ = [
    "MODEL_KEY",
    "first_model",
    "hold_other_models",
    "message_model",
    "to_ref",
    "usable",
    "wake_model",
    "with_chat_model",
]
