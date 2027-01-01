"""The models of the default agent: the model APIs of the channel."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

import httpx2
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from opentelemetry import propagate
from pydantic_ai.exceptions import ModelHTTPError, ModelQuotaExceededError
from pydantic_ai.messages import CachePoint, ModelMessage, ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
from pydantic_ai.models.openai import (
    OpenAIChatModel,
    OpenAIResponsesModel,
    OpenAIResponsesModelSettings,
    OpenAIStreamedResponse,
)
from pydantic_ai.profiles.openai import OpenAIModelProfile, openai_model_profile
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import (
    CacheConfig,
    ModelSettings,
    ThinkingLevel,
    merge_model_settings,
)

from agent_cli.settings import Settings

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
# The flag of the app in the error: the call needs more than the whole budget of a day,
# also with the smallest output that the app can give. An older app has no flag.
ABOVE_DAY = "exceeds_daily_budget"
# The code of the same cause in a row of ``allowed_models`` (``GET /self``).
BUDGET_CODE = "budget_spent"
# The start of the message that the channel sends in place of an HTTP 401 or
# 403 of the provider, also in an older app. The status of this
# reply is 502.
KEY_REFUSED = "the provider refused the key "
# The small models of each provider, for the quick check of a room. The groups are
# the version: the highest one wins. ``GET /self`` has the keys but no prices.
SMALL_MODELS = (
    re.compile(r"(?:openrouter/)?openai/gpt-(\d{1,2})(?:\.(\d{1,2}))?-luna"),
    re.compile(r"(?:openrouter/)?anthropic/claude-haiku-(\d{1,2})(?:[.-](\d{1,2}))?"),
)
SMALL_EFFORT = "low"
# The statuses that can be the fault of one model or of the content of one call.
ONE_MODEL = frozenset({400, 403, 404, 413, 422})


class NoModelError(Exception):
    """The agent has no model for a run. The text names the cause."""


class BlockedError(Exception):
    """No model call works now. With a spent budget or no callable chat model,
    a new try is useless until ``state`` changes. ``refused`` is true when the
    provider or the channel refused the first call of the run
    (``call_refused``), with the HTTP status ``status``. The operator can
    repair that outside ``state``, for example with a new key. ``budget`` is
    true when the app refused the call for a spent budget of hagent, and
    ``paid`` when an earlier call of the run worked. ``worked`` is the number of the
    good runs at the refusal: a run that ends well before the item waits is later.
    ``Turns`` sets it."""

    def __init__(  # noqa: PLR0913 - the facts of one refusal
        self,
        cause: str,
        state: CallState,
        *,
        refused: bool = False,
        budget: bool = False,
        paid: bool = False,
        status: int | None = None,
        worked: int | None = None,
    ) -> None:
        super().__init__(cause)
        self.worked = worked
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
    small_model: str
    max_tokens: int
    cache: str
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
        settings.small_model,
        settings.max_tokens,
        settings.cache,
        budget.get("spent"),
    )


def budget_spent(err: BaseException) -> bool:
    """True when the app refused the call for a spent budget of hagent."""
    return (
        isinstance(err, ModelHTTPError)
        and err.status_code == PAYMENT_REQUIRED
        and error_text(err).startswith(BUDGET_SPENT)
    )


def above_budget(err: BaseException | None) -> bool:
    """True when the app refused the call and no day can pay it. A budget that is only
    spent today is another case."""
    return (
        isinstance(err, ModelHTTPError)
        and budget_spent(err)
        and _error(err).get(ABOVE_DAY) is True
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


def _error(err: ModelHTTPError) -> Mapping[str, Any]:
    """The error of the provider or the channel, also in the shape of Anthropic."""
    body = err.body
    inner = body.get("error", body) if isinstance(body, Mapping) else None
    return inner if isinstance(inner, Mapping) else {}


def error_text(err: ModelHTTPError) -> str:
    """The message of the provider or the channel, or an empty text."""
    return str(_error(err).get("message") or "")


def call_cause(err: ModelHTTPError) -> str:
    """Why the call failed, in words of this program or of the app. Never the text of a
    provider: it can quote the prompt."""
    text = error_text(err)
    if budget_spent(err) or text.startswith(KEY_REFUSED):
        return text[:300]
    if err.status_code in {401, 403}:
        return "the model provider refuses the key or the account"
    if err.status_code == 429:  # noqa: PLR2004 - a status of HTTP
        return "the rate limit of the model provider is reached"
    if err.status_code >= 500:  # noqa: PLR2004 - a status of HTTP
        return "the model provider has a fault"
    return "the model provider refuses the call"


async def _send_trace(request: httpx2.Request) -> None:
    """Pydantic AI sends no trace context with a model call. Without it, the
    app cannot show the cost of a turn."""
    propagate.inject(request.headers)


def model_client() -> httpx2.AsyncClient:
    """The HTTP client of the model calls. It sends the trace context of the
    current span."""
    return httpx2.AsyncClient(
        timeout=httpx2.Timeout(600, connect=5),
        event_hooks={"request": [_send_trace]},
    )


def model_key(settings: Settings, facts: Mapping[str, Any]) -> str:
    """Use the local choice or the first offer. Never skip a blocked choice."""
    if settings.effort and settings.effort not in THINKING_TOKENS:
        msg = f"unknown AGENTD_EFFORT: {settings.effort}"
        raise NoModelError(msg)
    if settings.model:
        # The relay also knows priced models outside the catalogue.
        return settings.model
    if "allowed_models" in facts:
        if problem := facts.get("model_problem"):
            raise NoModelError(str(problem))
        offered = facts["allowed_models"]
        if not offered:
            msg = "the app offers no allowed model"
            raise NoModelError(msg)
        first = offered[0]
        # A spent budget does not block the model. ``CallState.spent`` has it. As a
        # problem, each change of it would start work that paid too often again.
        spent = first.get("problem_code") == BUDGET_CODE
        if (problem := first.get("problem")) and not spent:
            msg = f"the model {first['key']} is not callable: {problem}"
            raise NoModelError(msg)
        return str(first["key"])
    # An older app gives the operator's choice separately.
    chat = facts.get("chat_model")
    key = chat.get("key") if isinstance(chat, Mapping) else None
    if not isinstance(chat, Mapping) or not isinstance(key, str) or not key:
        msg = "the app names no chat model for this agent"
        raise NoModelError(msg)
    if problem := chat.get("problem"):
        msg = f"the chat model {key} is not callable: {problem}"
        raise NoModelError(msg)
    return key


def small_model(settings: Settings, facts: Mapping[str, Any]) -> str | None:
    """The model key of the quick check, or ``None`` for no check.

    ``AGENTD_SMALL_MODEL`` wins. Else it is a callable small model of ``GET /self``.
    It has the provider of the chat model, so no other
    company gets the texts of a room."""
    if settings.small_model:
        return None if settings.small_model == "off" else settings.small_model
    try:
        provider = model_key(settings, facts).partition("/")[0]
    except NoModelError:
        return None
    if "allowed_models" in facts:
        keys = [
            str(row["key"])
            for row in facts["allowed_models"]
            if row["callable"] or row.get("problem_code") == BUDGET_CODE
        ]
    else:
        offered = facts.get("models")
        keys = [str(k) for k in offered] if isinstance(offered, list) else []
    for form in SMALL_MODELS:
        found = [
            ((int(match[1]), int(match[2] or 0)), key)
            for key in keys
            if key.startswith(f"{provider}/") and (match := form.fullmatch(key))
        ]
        if found:
            return max(found)[1]
    return None


def all_blocked(err: ModelHTTPError) -> bool:
    """True when a call of another model fails for the same reason: a spent budget,
    a refused key or an account with no credit."""
    return budget_spent(err) or (
        call_refused(err)
        and (
            err.status_code not in ONE_MODEL or error_text(err).startswith(KEY_REFUSED)
        )
    )


def has_cap(facts: Mapping[str, Any], key: str) -> bool:
    """True when the row of ``key`` in ``allowed_models`` has an effort cap."""
    rows = facts.get("allowed_models") or ()
    return any(row["key"] == key and row.get("effort_cap") for row in rows)


def check_settings(
    key: str, model: Model, settings: Settings, *, capped: bool
) -> ModelSettings:
    """The settings of a quick check. No later call has the same start, so
    Anthropic must not write a cache."""
    found = (
        effort_settings(key, model, SMALL_EFFORT, settings, capped=capped)
        or ModelSettings()
    )
    if isinstance(model, AnthropicModel):
        found["max_tokens"] = settings.max_tokens
        found["cache"] = False
    return found


def reasoning_effort(settings: Settings, facts: Mapping[str, Any]) -> str | None:
    """The local effort. With no local model either, the effort that the app saved
    for the offered model: a machine from before TASK-247 then keeps its effort."""
    if settings.effort or settings.model:
        return settings.effort or None
    chat = facts.get("chat_model")
    if not isinstance(chat, Mapping):
        return None
    try:
        key = model_key(settings, facts)
    except NoModelError:
        return None
    effort = chat.get("reasoning_effort")
    return effort if key == chat.get("key") and isinstance(effort, str) else None


def _openrouter_level(key: str, effort: str) -> str:
    """``minimal`` only for a model that is known to have it, else ``low``. The
    effort cap of the app has the same rule."""
    if effort != "minimal":
        return effort
    model = key.removeprefix(OPENROUTER)
    if model.startswith(OPENAI):
        profile = openai_model_profile(model.removeprefix(OPENAI))
        efforts = profile.get("openai_reasoning_efforts")
        if isinstance(efforts, set | frozenset) and effort in efforts:
            return effort
    return "low"


def effort_settings(
    key: str, model: Model, effort: str | None, settings: Settings, *, capped: bool
) -> ModelSettings | None:
    """The settings that send ``effort`` with each call of ``model``. Pydantic
    AI writes ``thinking`` for the API, and drops it for an OpenAI model with
    no reasoning.

    A model with an effort cap (``capped``) needs an explicit effort at or below
    the cap. With no cap, the request stays as it was before the caps (TASK-247)."""
    if effort is None:
        return None
    if key.startswith(OPENROUTER):
        # ``OpenAIChatModel`` finds no profile for such a key. This is the form
        # that the code harness sends, also for each model. OpenRouter decides
        # what a model does with it. Some models refuse a forced tool call with
        # reasoning, so the result of an invocation forces none.
        level = "low" if effort == "minimal" else effort
        if capped:
            level = _openrouter_level(key, effort)
        reasoning = {"effort": level, "enabled": True}
        return ModelSettings(extra_body={"reasoning": reasoning, "tool_choice": "auto"})
    if isinstance(model, AnthropicModel) and not model.profile.get(
        "anthropic_supports_adaptive_thinking"
    ):
        # An older model gets a token budget for its thinking. Anthropic refuses
        # a budget that is not below the output limit.
        budget = min(THINKING_TOKENS.get(effort, 0), settings.max_tokens // 2)
        found = AnthropicModelSettings()
        if capped and model.profile.get("anthropic_supports_effort"):
            # Claude Opus 4.5 takes both. With no effort, its default is high.
            level = "low" if effort == "minimal" else effort
            found["anthropic_effort"] = cast("Any", level)
        if budget >= MIN_THINKING_TOKENS:
            found["anthropic_thinking"] = {"type": "enabled", "budget_tokens": budget}
        return found or None
    return ModelSettings(thinking=cast("ThinkingLevel", effort))


def run_settings(  # noqa: PLR0913 - the facts of one run
    key: str,
    model: Model,
    effort: str | None,
    settings: Settings,
    *,
    alone: bool,
    capped: bool,
) -> ModelSettings | None:
    """The settings of one run. A run that is ``alone`` (an invocation) has no
    history, and no later run reads its prompt. So its cache is only for its own
    calls, and it gets the short lifetime with the cheaper write."""
    found = effort_settings(key, model, effort, settings, capped=capped)
    if isinstance(model, AnthropicModel):
        return merge_model_settings(found, _anthropic_settings(settings, alone=alone))
    return found


def _fixed_part(lifetime: Literal["5m", "1h"]) -> CacheConfig:
    """The cache of the tools and the instructions. The mark of the messages comes from
    ``cache_mark``: the last block of a call is the meter, and no later call has it."""
    return CacheConfig(retention=lifetime, messages=False)


def _anthropic_settings(settings: Settings, *, alone: bool = False) -> ModelSettings:
    cache = settings.cache
    return ModelSettings(
        max_tokens=settings.max_tokens,
        cache=False if cache == "off" else _fixed_part("5m" if alone else cache),
    )


def cache_mark(model: Model, settings: Settings, *, alone: bool) -> CachePoint | None:
    """The mark of the prompt cache at the end of the messages. ``alone`` is as in
    ``run_settings``. Pydantic AI drops it for a model that takes no mark. An OpenAI
    model that takes one (GPT-5.6 and later) needs it: without it, OpenAI writes its
    cache only at the end of the last message, and that is the meter."""
    if not isinstance(model, AnthropicModel):
        return CachePoint()
    if settings.cache == "off":
        return None
    return CachePoint(ttl="5m" if alone else settings.cache)


def _plain(key: str, prefix: str) -> str:
    """The model ID of ``key`` with no provider prefix. Pydantic AI finds the
    profile of a model by this ID. The channel sends such an ID to the
    provider of the API. An ID with a slash of its own keeps
    the prefix: the channel would read its first part as a provider."""
    ident = key.removeprefix(prefix)
    return key if "/" in ident else ident


def _charge(usage: object) -> dict[str, Any]:
    """The cost that OpenRouter puts beside the tokens."""
    cost = getattr(usage, "cost", None)
    return {} if cost is None else {"cost": cost}


class ChargedStream(OpenAIStreamedResponse):
    """Keeps the cost of a streamed call."""

    def _map_chunk_provider_details(
        self, chunk: ChatCompletionChunk
    ) -> dict[str, Any] | None:
        found = super()._map_chunk_provider_details(chunk) or {}
        return {**found, **_charge(chunk.usage)} or None


class OpenRouterProvider(OpenAIProvider):
    """The channel for OpenRouter. With the name of ``OpenAIProvider``, the model of
    OpenAI takes an answer of OpenRouter for its own one. It then sends the foreign IDs
    and the reasoning, and OpenAI refuses the call."""

    @property
    def name(self) -> str:
        return "openrouter"


# Anthropic refuses another ID of a tool call. OpenAI takes at most 64 characters.
_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _named(message: ModelMessage) -> ModelMessage:
    """An answer of OpenRouter that an older program saved with the name of OpenAI."""
    if (
        not isinstance(message, ModelResponse)
        or message.provider_name != "openai"
        or "/" not in (message.model_name or "")
    ):
        return message
    name = "openrouter"
    parts: list[Any] = [
        replace(cast("Any", p), provider_name=name)
        if getattr(p, "provider_name", None) == "openai"
        else p
        for p in message.parts
    ]
    return replace(message, parts=parts, provider_name=name)


def _vendor(name: str | None) -> str:
    """The company in the name of a model of OpenRouter, for example ``anthropic``.
    The rest of the name can differ between a call and its answer."""
    return (name or "").removeprefix(OPENROUTER).partition("/")[0].lstrip("~")


def _same_maker(message: ModelResponse, model: Model) -> bool:
    """True when the API behind ``model`` made the tool calls of ``message``. Behind
    OpenRouter, each vendor has its own API."""
    return message.provider_name == model.system and (
        model.system != "openrouter"
        or _vendor(message.model_name) == _vendor(model.model_name)
    )


def portable(history: Sequence[ModelMessage], model: Model) -> list[ModelMessage]:
    """``history`` for ``model``. A tool call of another provider, or of another vendor
    of OpenRouter, can have an ID that this one refuses, for example
    ``functions.shell:0``. It gets a new ID, always the same one. The own answers of
    the vendor do not change, so its prompt cache stays."""
    found = [_named(m) for m in history]
    new = {
        ident: f"call_{hashlib.sha256(ident.encode()).hexdigest()[:32]}"
        for m in found
        if isinstance(m, ModelResponse) and not _same_maker(m, model)
        for p in m.parts
        if (ident := getattr(p, "tool_call_id", None)) and not _CALL_ID.fullmatch(ident)
    }
    if not new:
        return found

    def part(p: Any) -> Any:
        ident = new.get(getattr(p, "tool_call_id", None) or "")
        return replace(p, tool_call_id=ident) if ident else p

    return [replace(cast("Any", m), parts=[part(p) for p in m.parts]) for m in found]


class ChargedModel(OpenAIChatModel):
    """Keeps the cost of a call in the details of its response."""

    @property
    def streamed_response_cls(self) -> type[OpenAIStreamedResponse]:
        return ChargedStream

    def _process_provider_details(
        self, response: ChatCompletion
    ) -> dict[str, Any] | None:
        found = super()._process_provider_details(response) or {}
        return {**found, **_charge(response.usage)} or None


def build_model(key: str, settings: Settings, http: httpx2.AsyncClient) -> Model:
    """The Pydantic AI model of ``key`` on the channel. The API key is a
    dummy value: the channel adds the key of the app."""
    if key.startswith(ANTHROPIC):
        return AnthropicModel(
            _plain(key, ANTHROPIC),
            provider=AnthropicProvider(
                base_url=settings.anthropic_base_url, api_key="hagent", http_client=http
            ),
            # The marks of the prompt cache after the tools and after the
            # instructions. ``cache_mark`` gives the third one.
            settings=_anthropic_settings(settings),
        )
    openai = key.startswith(OPENAI)
    provider = (OpenAIProvider if openai else OpenRouterProvider)(
        base_url=settings.openai_base_url, api_key="hagent", http_client=http
    )
    if openai:
        # Newer OpenAI models refuse function tools in chat completions. Only
        # with a profile, Pydantic AI asks for the encrypted reasoning.
        return OpenAIResponsesModel(
            _plain(key, OPENAI),
            provider=provider,
            # Pydantic AI sends a label (``phase``) back only to models that it knows.
            # A text has one only when the API gave it, so the API takes it.
            profile=OpenAIModelProfile(openai_supports_phase=True),
            # The history in the machine is the only copy of the chat.
            settings=OpenAIResponsesModelSettings(openai_store=False),
        )
    # OpenRouter passes the mark to an OpenAI model that takes one. Pydantic AI finds no
    # profile for such a key.
    name = key.removeprefix(OPENROUTER)
    profile = openai_model_profile(name.removeprefix(OPENAI))
    takes = name.startswith(OPENAI) and bool(
        profile.get("openai_supports_prompt_cache_breakpoints")
    )
    marks = OpenAIModelProfile(openai_supports_prompt_cache_breakpoints=takes)
    return ChargedModel(key, provider=provider, profile=marks)
