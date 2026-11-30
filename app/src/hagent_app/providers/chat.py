"""Chat model adapters (design section 16).

Pydantic AI supplies the chat models: ``OpenAIResponsesModel`` for OpenAI
(``HagentResponsesModel`` here adds the ``input_transformations`` of each
response to its provider details) and ``OpenRouterModel`` for OpenRouter
(``OpenRouterChatModel`` in
``breakpoints.py`` moves the conversation cache breakpoint in a turn with
collapsed tool results). ``build_chat_model`` creates one with
the key from the ``KeySource``.

``MeteredModel`` wraps a chat model. Before each model request (also a
streamed request), it reserves the expected cost against the budgets. After
the request, it records the tokens and the cost. One agent run makes several
model requests, so the meter works per request, not per run. The agent turn
(task-10) gives a ``MeteredModel`` to its Pydantic AI agent.

The SDK clients do not retry (``max_retries=0``). The runtime retries a
failed request around ``MeteredModel`` (``router/retry.py``), so that the
meter records each attempt.

``stream`` (TASK-76) makes ``request`` send a streamed request and read it
to the end. The read timeout of the HTTP client (model setting
``timeout``) then applies to the wait for each chunk, not to the whole
reply. A reasoning model can think for minutes before its first output.
OpenRouter sends keep-alive comments in that time. The read timeout limits
each silent gap. The caller still gets one ``ModelResponse``, so the agent graph,
its hooks and the output validators stay on the request path. The meter
records the streamed call as ``request_stream`` does. The model setting
``request_timeout`` (enforced by Pydantic AI) limits the whole request.

The reservation assumes an uncached prompt and the full output limit:
``max_tokens`` from the model settings, or ``chat_max_output_tokens``.

``cache`` is the prompt cache lifetime of the requests (``cache.py``).
``ProvidersComponent.chat_model`` puts the provider-specific cache settings
in the model settings of the wrapped model, and gives the ``CacheUse`` to
``MeteredModel``, so that the meter prices cache writes by lifetime. A
provider default that needs cache markers (Anthropic) counts only for a
request with markers: the unified ``cache`` setting (the ``Caching``
capability), a provider cache setting, or a ``CachePoint`` in the messages.

``reasoning_effort`` is the reasoning effort of the model reference
(``reasoning.py``). ``reasoning_effort_sent`` is true when the requests
carry it. The meter records both for each request.

``MeteredModel.compact_messages`` projects the instruction state of the
history (``prepare_messages``) before the provider compaction. The
instruction state is the ``InstructionBaselinePart`` and
``InstructionDeltaPart`` records of the history. ``NativeCompaction`` gives
the canonical history, and the compaction of ``OpenAIResponsesModel`` and of
``AnthropicModel`` maps it with no projection (Pydantic AI 2.77). The model
then refuses the request (TASK-70). The history stays canonical: only the
copy that goes to the provider is projected.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any, cast

import httpx2
from openai import AsyncOpenAI
from openai.types import responses
from pydantic_ai.messages import (
    CachePoint,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    UserPromptPart,
)
from pydantic_ai.models import (
    Model,
    ModelRequestContext,
    ModelRequestParameters,
    StreamedResponse,
)
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RequestUsage
from pydantic_core import to_json

from hagent_app.providers.breakpoints import OpenRouterChatModel
from hagent_app.providers.cache import CacheUse
from hagent_app.providers.config import KeySource, Provider, ProvidersConfig
from hagent_app.providers.errors import MissingKeyError
from hagent_app.providers.meter import CallSpec, Meter
from hagent_app.providers.prices import TokenUsage

# A conservative estimate of characters per token, for the reservation.
CHARS_PER_TOKEN = 3


class HagentResponsesModel(OpenAIResponsesModel):
    """``OpenAIResponsesModel`` that records the input transformations.

    The Responses API lists in ``input_transformations`` each reasoning item
    of the input that the model did not see, with the reason (for example
    ``prefix_mismatch`` or ``model_mismatch``). Pydantic AI does not map the
    field for OpenAI. This model copies it into the provider details of the
    response, so the trace shows if the carried reasoning of earlier turns
    (task-60) reached the model. An empty list means that no item was
    removed. The override uses the ``_process_provider_details`` hook,
    which Pydantic AI calls for plain and for streamed responses.
    """

    def _process_provider_details(
        self, response: responses.Response
    ) -> dict[str, Any] | None:
        details = dict(super()._process_provider_details(response) or {})
        items = response.input_transformations
        if items is not None:
            details["input_transformations"] = [
                item.model_dump(mode="json") for item in items
            ]
        return details or None


def build_chat_model(  # noqa: PLR0913
    provider: Provider,
    model: str,
    keys: KeySource,
    config: ProvidersConfig,
    http_client: httpx2.AsyncClient | None = None,
    *,
    settings: ModelSettings | None = None,
) -> Model:
    """Create the Pydantic AI chat model for ``provider`` and ``model``.

    ``settings`` become the default model settings of the model.
    """
    key = keys.key(provider)
    if not key:
        msg = f"no API key for {provider}"
        raise MissingKeyError(msg)
    base_url = config.base_url(provider)
    if provider == "openai":
        return HagentResponsesModel(
            model,
            provider=OpenAIProvider(
                openai_client=AsyncOpenAI(
                    base_url=base_url,
                    api_key=key.reveal(),
                    http_client=http_client,
                    max_retries=0,
                )
            ),
            settings=settings,
        )
    client = AsyncOpenAI(
        base_url=base_url, api_key=key.reveal(), http_client=http_client, max_retries=0
    )
    return OpenRouterChatModel(
        model, provider=OpenRouterProvider(openai_client=client), settings=settings
    )


def token_usage(usage: RequestUsage) -> TokenUsage:
    """Convert a Pydantic AI ``RequestUsage`` to ``TokenUsage``."""
    return TokenUsage(
        input_tokens=usage.input_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        output_tokens=usage.output_tokens,
        reasoning_tokens=reasoning_tokens(usage),
    )


def reasoning_tokens(usage: RequestUsage) -> int:
    """The reasoning tokens of a request (part of the output tokens).

    Pydantic AI puts OpenAI ``output_tokens_details.reasoning_tokens`` and
    OpenRouter ``completion_tokens_details.reasoning_tokens`` in
    ``details["reasoning_tokens"]``. Some models fill
    ``output_reasoning_tokens``.
    """
    return usage.output_reasoning_tokens or int(
        usage.details.get("reasoning_tokens", 0)
    )


_CACHE_SETTING_PREFIXES = ("openrouter_cache_", "anthropic_cache")


def has_cache_markers(
    messages: Sequence[ModelMessage], settings: dict[str, Any]
) -> bool:
    """True when a request asks the provider to cache at markers."""
    if settings.get("cache"):
        return True
    if any(
        value and key.startswith(_CACHE_SETTING_PREFIXES)
        for key, value in settings.items()
    ):
        return True
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if (
                isinstance(part, UserPromptPart)
                and not isinstance(part.content, str)
                and any(isinstance(item, CachePoint) for item in part.content)
            ):
                return True
    return False


def reported_cost(response: ModelResponse) -> Decimal | None:
    """The cost that the provider reported (OpenRouter ``usage.cost``)."""
    cost = (response.provider_details or {}).get("cost")
    if isinstance(cost, int | float) and not isinstance(cost, bool):
        return Decimal(str(cost))
    return None


class MeteredModel(WrapperModel):
    """A chat model that reserves and records the cost of each request."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        wrapped: Model,
        meter: Meter,
        *,
        provider: Provider,
        agent_id: str | None,
        max_output_tokens: int,
        cache: CacheUse | None = None,
        reasoning_effort: str | None = None,
        reasoning_effort_sent: bool = False,
        cache_form: str | None = None,
        stream: bool = False,
    ) -> None:
        super().__init__(wrapped)
        # Send each request as a streamed request (module docstring).
        self.stream = stream
        # The request form of the cache table entry (``cache.py``), or None.
        self.cache_form = cache_form
        self.reasoning_effort = reasoning_effort
        self.reasoning_effort_sent = reasoning_effort_sent
        self._meter = meter
        self._vendor: Provider = provider
        self._agent_id = agent_id
        self._max_output_tokens = max_output_tokens
        self.cache = cache

    def _spec(
        self, messages: Sequence[ModelMessage], model_settings: ModelSettings | None
    ) -> CallSpec:
        return CallSpec(
            self._agent_id,
            self._vendor,
            "chat",
            self.wrapped.model_name,
            self._vendor,
            cache=self._cache_for(messages, model_settings),
            reasoning_effort=self.reasoning_effort,
            reasoning_effort_sent=self.reasoning_effort_sent,
        )

    def _cache_for(
        self, messages: Sequence[ModelMessage], model_settings: ModelSettings | None
    ) -> CacheUse | None:
        """The cache lifetime of one request (see the module docstring)."""
        use = self.cache
        if use is None or not use.needs_markers:
            return use
        merged: dict[str, Any] = {**(self.settings or {}), **(model_settings or {})}
        return use if has_cache_markers(messages, merged) else None

    def _estimate(
        self,
        messages: Sequence[ModelMessage],
        model_settings: ModelSettings | None,
        params: ModelRequestParameters,
    ) -> TokenUsage:
        chars = len(ModelMessagesTypeAdapter.dump_json(list(messages)))
        chars += len(to_json([t.__dict__ for t in params.function_tools]))
        merged: dict[str, Any] = {**(self.settings or {}), **(model_settings or {})}
        max_tokens = merged.get("max_tokens") or self._max_output_tokens
        return TokenUsage(
            input_tokens=chars // CHARS_PER_TOKEN + 1, output_tokens=int(max_tokens)
        )

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        if self.stream:
            return await self._request_streamed(
                messages, model_settings, model_request_parameters
            )
        estimate = self._estimate(messages, model_settings, model_request_parameters)
        async with self._meter.call(
            self._spec(messages, model_settings), estimate
        ) as call:
            response = await self.wrapped.request(
                messages, model_settings, model_request_parameters
            )
            call.complete(token_usage(response.usage), reported_cost(response))
        return response

    async def _request_streamed(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        """One metered streamed request, read to the end."""
        async with self.request_stream(
            messages, model_settings, model_request_parameters
        ) as stream:
            async for _event in stream:
                pass
            return stream.get()

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        estimate = self._estimate(messages, model_settings, model_request_parameters)
        async with (
            self._meter.call(self._spec(messages, model_settings), estimate) as call,
            self.wrapped.request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream,
        ):
            try:
                yield stream
            finally:
                # Record what the stream used, also when the caller stops
                # early: the provider bills the tokens that it sent.
                response = stream.get()
                if response.usage.input_tokens == 0:
                    # The stream stopped before its usage event.
                    call.usage_unknown()
                else:
                    call.complete(token_usage(response.usage), reported_cost(response))

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        """Provider-side compaction (Pydantic AI ``NativeCompaction``): one
        metered call, as a request. The meter reserves its cost first and
        records its usage. The purpose is ``current_purpose``. The provider
        gets the projected history, as with a request (module docstring).

        The compaction endpoint does not stream. Its read timeout is the
        ``request_timeout`` setting, so that the per-chunk ``timeout`` of
        the streamed requests does not cut a long compaction."""
        request_context = replace(
            request_context,
            messages=self.wrapped.prepare_messages(
                list(request_context.messages),
                request_context.model_request_parameters,
            ),
            model_settings=self._compaction_settings(request_context.model_settings),
        )
        messages = request_context.messages
        settings = request_context.model_settings
        estimate = self._estimate(
            messages, settings, request_context.model_request_parameters
        )
        async with self._meter.call(self._spec(messages, settings), estimate) as call:
            response = await self.wrapped.compact_messages(
                request_context, instructions=instructions
            )
            call.complete(token_usage(response.usage), reported_cost(response))
        return response

    def _compaction_settings(
        self, model_settings: ModelSettings | None
    ) -> ModelSettings | None:
        merged: dict[str, Any] = {**(self.settings or {}), **(model_settings or {})}
        limit = merged.get("request_timeout")
        if limit is None:
            return model_settings
        return cast("ModelSettings", {**(model_settings or {}), "timeout": limit})

    async def batch_create(self, requests: Sequence[Any]) -> Any:
        """Batch requests bypass the meter, so ``MeteredModel`` refuses them."""
        msg = "batch requests are not metered"
        raise NotImplementedError(msg)
