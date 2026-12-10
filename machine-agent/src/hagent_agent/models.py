"""The models of the default agent: the model APIs of the channel."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx2
from opentelemetry import propagate
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from hagent_agent.settings import Settings


class NoModelError(Exception):
    """The agent has no model for a run. The text names the cause."""


class BlockedError(Exception):
    """No model call works now: the budget is spent, or the agent has no
    callable chat model. A new try is useless until ``state`` changes."""

    def __init__(self, cause: str, state: CallState) -> None:
        super().__init__(cause)
        self.state = state


@dataclass(frozen=True, slots=True)
class CallState:
    """What decides if a model call can work. ``day_ends`` changes when a new
    budget day starts."""

    model: str
    problem: str | None
    daily_usd: float | None
    day_ends: str | None


def call_state(settings: Settings, facts: Mapping[str, Any]) -> CallState:
    """The state in ``facts`` (``GET /self``)."""
    problem = None
    try:
        model = model_key(settings, facts)
    except NoModelError as err:
        model, problem = "", str(err)
    budget = facts.get("budget")
    budget = budget if isinstance(budget, Mapping) else {}
    return CallState(model, problem, budget.get("daily_usd"), budget.get("day_ends"))


async def _send_trace(request: httpx2.Request) -> None:
    """Pydantic AI sends no trace context with a model call. Without it, the
    app cannot show the cost of a turn (design-machine section 5.11.6)."""
    propagate.inject(request.headers)


def model_client() -> httpx2.AsyncClient:
    """The HTTP client of the model calls. It sends the trace context of the
    current span."""
    return httpx2.AsyncClient(
        timeout=httpx2.Timeout(600, connect=5),
        event_hooks={"request": [_send_trace]},
    )


def model_key(settings: Settings, facts: Mapping[str, Any]) -> str:
    """The model key of a run. Raise ``NoModelError`` with the cause.

    ``HAGENT_AGENT_MODEL`` wins. Else the agent uses only the chat model of
    ``GET /self``. It never falls back to another model: the operator chose
    the chat model (TASK-210.12)."""
    if settings.model:
        return settings.model
    chat = facts.get("chat_model")
    key = chat.get("key") if isinstance(chat, Mapping) else None
    if not isinstance(chat, Mapping) or not isinstance(key, str) or not key:
        msg = "the app names no chat model for this agent"
        raise NoModelError(msg)
    if problem := chat.get("problem"):
        msg = f"the chat model {key} is not callable: {problem}"
        raise NoModelError(msg)
    return key


def build_model(key: str, settings: Settings, http: httpx2.AsyncClient) -> Model:
    """The Pydantic AI model of ``key`` on the channel. The API key is a
    dummy value: the channel adds the key of the app."""
    if key.startswith("anthropic/"):
        return AnthropicModel(
            key,
            provider=AnthropicProvider(
                base_url=settings.anthropic_base_url, api_key="hagent", http_client=http
            ),
            settings=ModelSettings(max_tokens=settings.max_tokens),
        )
    return OpenAIChatModel(
        key,
        provider=OpenAIProvider(
            base_url=settings.openai_base_url, api_key="hagent", http_client=http
        ),
    )
