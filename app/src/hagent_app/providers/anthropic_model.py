"""The chat model of the direct Anthropic provider (TASK-195).

The provider ``anthropic`` is the Anthropic Messages API, with the key of
the ``KeySource``. Pydantic AI ``AnthropicModel`` sends the requests. It
also supplies on-demand compaction: a **compaction request** is a request
of the conversation with the ``compaction`` parameter (beta
``compact-2026-09-04``). The model then writes a summary of the
conversation in place of a reply. The response holds one
``CompactionPart``. Later requests send the part back in place of the
messages before it. Pydantic AI sets the profile flag
``supports_compaction_on_demand`` for the Claude models that accept the
parameter (Claude Opus, Sonnet and Haiku 5.5, among others). So the
app-side check ``supports_native_compaction`` is true for these models,
and ``NativeCompaction`` and the cache expiry compaction (TASK-99) apply
to them. An ``anthropic/*`` model through OpenRouter has no such flag: the
OpenRouter chat API cannot carry the parameter, so those models keep the
reset.

``AnthropicChatModel`` adds two things to ``AnthropicModel``:

- A compaction request has the read timeout ``compaction_timeout``, as for
  ``HagentResponsesModel`` (``chat.py``). Pydantic AI sends it with the
  timeout of the SDK client. The model gives the call a copy of the
  client with ``compaction_timeout``. A context variable holds the copy,
  so a concurrent request of the model keeps the normal client.
- An error after the first event of a stream (for example a stream that
  stops with no events after it) gets the request ID of the stream
  (TASK-91), as for the other chat models. Pydantic AI reads the first
  event before ``_process_streamed_response``. An error in that event is
  a ``ModelHTTPError`` with the response headers, and
  ``errors.request_id_of`` reads the ``request-id`` there.

The SDK client does not retry (``max_retries=0``): the runtime retries
around the meter (``retry.py``).
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

import httpx2
from anthropic import AsyncAnthropic
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.anthropic._request_params import (
    _MIN_TOKENS_AFTER_THINKING_BUDGET,
    default_max_tokens,
)
from pydantic_ai.profiles.anthropic import (
    ANTHROPIC_THINKING_BUDGET_MAP,
    anthropic_model_profile,
)
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.settings import ModelSettings

from hagent_app.providers.errors import attach_request_id, request_id_of

# The SDK client of a running compaction (``AnthropicChatModel``).
_compaction_client: ContextVar[AsyncAnthropic | None] = ContextVar(
    "hagent_anthropic_compaction_client", default=None
)


class AnthropicChatModel(AnthropicModel):
    """``AnthropicModel`` with a compaction timeout. See the module
    docstring."""

    def __init__(
        self,
        model_name: str,
        *,
        provider: AnthropicProvider,
        settings: ModelSettings | None = None,
        compaction_timeout: httpx2.Timeout | None = None,
    ) -> None:
        super().__init__(model_name, provider=provider, settings=settings)
        # The timeout of a compaction request, or None for the client
        # timeout.
        self.compaction_timeout = compaction_timeout

    @property
    def client(self) -> Any:
        """The SDK client: the compaction copy while a compaction runs."""
        return _compaction_client.get() or super().client

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        """On-demand compaction with ``compaction_timeout``."""
        base = super().client
        if self.compaction_timeout is None or not isinstance(base, AsyncAnthropic):
            return await super().compact_messages(
                request_context, instructions=instructions
            )
        token = _compaction_client.set(
            base.with_options(timeout=self.compaction_timeout)
        )
        try:
            return await super().compact_messages(
                request_context, instructions=instructions
            )
        finally:
            _compaction_client.reset(token)

    async def _process_streamed_response(
        self, response: Any, *args: Any, **kwargs: Any
    ) -> Any:
        """Attach the request ID to an error after the first event (module
        docstring)."""
        try:
            return await super()._process_streamed_response(response, *args, **kwargs)
        except Exception as err:
            # A ``PeekableAsyncStream`` around the SDK stream: the SDK
            # stream has the HTTP response.
            raw = getattr(getattr(response, "source", None), "response", None)
            attach_request_id(err, request_id_of(getattr(raw, "headers", None)))
            raise


def output_limit(model: str, limit: int, effort: str | None = None) -> int:
    """The ``max_tokens`` that a request of ``model`` sends for ``limit``
    and the reasoning effort ``effort``. The meter reserves the same value.

    - Pydantic AI cuts a ``max_tokens`` above the maximum output of the
      profile (``anthropic_max_output_tokens``) to that maximum. The app
      cuts it first.
    - A model with no known maximum (Claude 3 and Claude 4.0 and 4.1)
      gets the value that Pydantic AI sends when the settings have no
      ``max_tokens`` (``default_max_tokens``). ``limit`` can be above the
      maximum of such a model, and the API refuses that with 400.
    - A model without adaptive thinking gets extended thinking with
      ``budget_tokens`` for an effort. The API refuses a ``max_tokens``
      that is not above the budget, so the value is at least the budget
      plus the room of Pydantic AI for the reply."""
    profile: dict[str, Any] = dict(anthropic_model_profile(model) or {})
    thinking: dict[str, object] = {}
    budget = 0
    adaptive = profile.get("anthropic_supports_adaptive_thinking", False)
    if effort is not None and profile.get("supports_thinking") and not adaptive:
        budget = ANTHROPIC_THINKING_BUDGET_MAP.get(effort, 0)  # type: ignore[call-overload]
        thinking = {"type": "enabled", "budget_tokens": budget}
    found = profile.get("anthropic_max_output_tokens")
    maximum = found if isinstance(found, int) and found > 0 else None
    if maximum is not None:
        value = min(limit, maximum)
    else:
        # ty: the profile is a plain dict with the AnthropicModelProfile keys.
        value = min(limit, default_max_tokens(thinking, profile))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    if budget:
        value = max(value, budget + _MIN_TOKENS_AFTER_THINKING_BUDGET)
    return value if maximum is None else min(value, maximum)


def build_anthropic_model(  # noqa: PLR0913
    model: str,
    *,
    api_key: str,
    base_url: str,
    http_client: httpx2.AsyncClient | None,
    settings: ModelSettings | None,
    timeout: httpx2.Timeout | None,
    compaction_timeout: httpx2.Timeout | None,
) -> AnthropicChatModel:
    """Create the chat model of the ``anthropic`` provider."""
    options: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
    client = AsyncAnthropic(
        api_key=api_key,
        base_url=base_url,
        http_client=http_client,
        max_retries=0,
        **options,
    )
    return AnthropicChatModel(
        model,
        provider=AnthropicProvider(anthropic_client=client),
        settings=settings,
        compaction_timeout=compaction_timeout,
    )
