"""The models of the default agent: the model APIs of the channel."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

import httpx2
from opentelemetry import propagate
from pydantic_ai.exceptions import ModelHTTPError, ModelQuotaExceededError
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
from pydantic_ai.models.openai import (
    OpenAIChatModel,
    OpenAIResponsesModel,
    OpenAIResponsesModelSettings,
)
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings, ThinkingLevel, merge_model_settings

from hagent_agent.settings import Settings

# The prefixes of the model keys. They decide the API of a model.
OPENAI = "openai/"
ANTHROPIC = "anthropic/"
OPENROUTER = "openrouter/"
# The thinking budget of an older Anthropic model for each effort, and the
# smallest one that Anthropic takes.
MIN_THINKING_TOKENS = 1024
THINKING_TOKENS = {"minimal": 1024, "low": 2048, "medium": 10_000, "high": 16_384}
# The HTTP statuses of a call that fails again in the same way.
REFUSED = frozenset({400, 401, 403, 404, 413, 422})
PAYMENT_REQUIRED = 402
# The start of the message of an HTTP 402 of the app. Each other 402 comes
# from the provider: its account has no credit.
BUDGET_SPENT = "daily budget of "
# The start of the message that the channel sends in place of an HTTP 401 or
# 403 of the provider (section 5.1), also in an older app. The status of this
# reply is 502.
KEY_REFUSED = "the provider refused the key "


class NoModelError(Exception):
    """The agent has no model for a run. The text names the cause."""


class BlockedError(Exception):
    """No model call works now. With a spent budget or no callable chat model,
    a new try is useless until ``state`` changes. ``refused`` is true when the
    provider or the channel refused the first call of the run
    (``call_refused``), with the HTTP status ``status``. The operator can
    repair that outside ``state``, for example with a new key. ``budget`` is
    true when the app refused the call for a spent budget of hagent, and
    ``paid`` when an earlier call of the run worked."""

    def __init__(  # noqa: PLR0913 - the facts of one refusal
        self,
        cause: str,
        state: CallState,
        *,
        refused: bool = False,
        budget: bool = False,
        paid: bool = False,
        status: int | None = None,
    ) -> None:
        super().__init__(cause)
        self.state = state
        self.refused = refused
        self.budget = budget
        self.paid = paid
        self.status = status


@dataclass(frozen=True, slots=True)
class CallState:
    """What decides if a model call can work. ``day_ends`` changes when a new
    budget day starts. ``spent`` is true while a budget stops the calls: the one
    of the agent, or the one of all machine agents. An older app does not tell
    it (``None``). It is no part of the comparison: the state before a refused
    call still says that the budget is free."""

    model: str
    effort: str | None
    problem: str | None
    daily_usd: float | None
    day_ends: str | None
    spent: bool | None = field(default=None, compare=False)


def call_state(settings: Settings, facts: Mapping[str, Any]) -> CallState:
    """The state in ``facts`` (``GET /self``)."""
    problem = None
    try:
        model = model_key(settings, facts)
    except NoModelError as err:
        model, problem = "", str(err)
    budget = facts.get("budget")
    budget = budget if isinstance(budget, Mapping) else {}
    return CallState(
        model,
        reasoning_effort(settings, facts),
        problem,
        budget.get("daily_usd"),
        budget.get("day_ends"),
        budget.get("spent"),
    )


def budget_spent(err: BaseException) -> bool:
    """True when the app refused the call for a spent budget of hagent."""
    return (
        isinstance(err, ModelHTTPError)
        and err.status_code == PAYMENT_REQUIRED
        and error_text(err).startswith(BUDGET_SPENT)
    )


def call_refused(err: BaseException) -> bool:
    """True when the same model call fails again: for example HTTP 400, 401,
    403 or 404, or a provider account with no credit or quota. Not a spent
    budget of hagent, a timeout (408), a rate limit (429) or a server error
    (5xx)."""
    if not isinstance(err, ModelHTTPError) or budget_spent(err):
        return False
    return (
        err.status_code in REFUSED
        or err.status_code == PAYMENT_REQUIRED
        or isinstance(err, ModelQuotaExceededError)
        or error_text(err).startswith(KEY_REFUSED)
    )


def error_text(err: ModelHTTPError) -> str:
    """The message of the provider or the channel, or an empty text."""
    body = err.body
    inner = body.get("error", body) if isinstance(body, Mapping) else None
    text = inner.get("message") if isinstance(inner, Mapping) else None
    return str(text or "")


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


def reasoning_effort(settings: Settings, facts: Mapping[str, Any]) -> str | None:
    """The reasoning effort that the operator set for the chat model, or
    ``None`` for the default of the provider. ``HAGENT_AGENT_MODEL`` is
    another model, so it gets none."""
    chat = facts.get("chat_model")
    effort = chat.get("reasoning_effort") if isinstance(chat, Mapping) else None
    return effort if isinstance(effort, str) and not settings.model else None


def effort_settings(
    key: str, model: Model, effort: str | None, settings: Settings
) -> ModelSettings | None:
    """The settings that send ``effort`` with each call of ``model``. Pydantic
    AI writes ``thinking`` for the API, and drops it for an OpenAI model with
    no reasoning."""
    if effort is None:
        return None
    if key.startswith(OPENROUTER):
        # ``OpenAIChatModel`` finds no profile for such a key. This is the form
        # that the code harness sends, also for each model. OpenRouter decides
        # what a model does with it. Some models refuse a forced tool call with
        # reasoning, so the result of an invocation forces none.
        level = "low" if effort == "minimal" else effort
        reasoning = {"effort": level, "enabled": True}
        return ModelSettings(extra_body={"reasoning": reasoning, "tool_choice": "auto"})
    if isinstance(model, AnthropicModel) and not model.profile.get(
        "anthropic_supports_adaptive_thinking"
    ):
        # An older model gets a token budget for its thinking. Anthropic refuses
        # a budget that is not below the output limit.
        budget = min(THINKING_TOKENS.get(effort, 0), settings.max_tokens // 2)
        if budget < MIN_THINKING_TOKENS:
            return None
        return AnthropicModelSettings(
            anthropic_thinking={"type": "enabled", "budget_tokens": budget}
        )
    return ModelSettings(thinking=cast("ThinkingLevel", effort))


def run_settings(
    key: str, model: Model, effort: str | None, settings: Settings, *, alone: bool
) -> ModelSettings | None:
    """The settings of one run. A run that is ``alone`` (an invocation) has no
    history, and no later run reads its prompt. So its cache is only for its own
    calls, and it gets the short lifetime with the cheaper write."""
    found = effort_settings(key, model, effort, settings)
    if alone and isinstance(model, AnthropicModel) and settings.cache != "off":
        return merge_model_settings(found, ModelSettings(cache="5m"))
    return found


def _plain(key: str, prefix: str) -> str:
    """The model ID of ``key`` with no provider prefix. Pydantic AI finds the
    profile of a model by this ID. The channel sends such an ID to the
    provider of the API (section 5.1). An ID with a slash of its own keeps
    the prefix: the channel would read its first part as a provider."""
    ident = key.removeprefix(prefix)
    return key if "/" in ident else ident


def build_model(key: str, settings: Settings, http: httpx2.AsyncClient) -> Model:
    """The Pydantic AI model of ``key`` on the channel. The API key is a
    dummy value: the channel adds the key of the app."""
    if key.startswith(ANTHROPIC):
        return AnthropicModel(
            _plain(key, ANTHROPIC),
            provider=AnthropicProvider(
                base_url=settings.anthropic_base_url, api_key="hagent", http_client=http
            ),
            # The marks of the prompt cache: after the tools, after the
            # instructions and on the last block. An OpenAI model caches with no
            # mark, and this setting would change its requests.
            settings=ModelSettings(
                max_tokens=settings.max_tokens,
                cache=False if settings.cache == "off" else settings.cache,
            ),
        )
    provider = OpenAIProvider(
        base_url=settings.openai_base_url, api_key="hagent", http_client=http
    )
    if key.startswith(OPENAI):
        # Newer OpenAI models refuse function tools in chat completions. Only
        # with a profile, Pydantic AI asks for the encrypted reasoning.
        return OpenAIResponsesModel(
            _plain(key, OPENAI),
            provider=provider,
            # The history in the machine is the only copy of the chat.
            settings=OpenAIResponsesModelSettings(openai_store=False),
        )
    return OpenAIChatModel(key, provider=provider)
