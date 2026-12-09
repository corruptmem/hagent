"""Chat model adapters (design section 16).

Pydantic AI supplies the chat models: ``OpenAIResponsesModel`` for OpenAI
(``HagentResponsesModel`` here adds the ``input_transformations`` of each
response to its provider details), ``OpenRouterModel`` for OpenRouter
(``OpenRouterChatModel`` in
``breakpoints.py`` moves the conversation cache breakpoint in a turn with
collapsed tool results) and ``AnthropicModel`` for the direct Anthropic
API (``AnthropicChatModel`` in ``anthropic_model.py``, TASK-195).
``build_chat_model`` creates one with the key from the ``KeySource``.

``MeteredModel`` wraps a chat model. Before each model request (also a
streamed request), it reserves the expected cost against the budgets. After
the request, it records the tokens and the cost. One agent run makes several
model requests, so the meter works per request, not per run. The agent turn
(task-10) gives a ``MeteredModel`` to its Pydantic AI agent.

The SDK clients do not retry (``max_retries=0``). The runtime retries a
failed request around ``MeteredModel`` (``providers/retry.py``): an agent
run with the Pydantic AI capability ``RetryOnModelErrors``, a model that a
capability gives to its own agent with ``RetryingModel``. So the meter
records each attempt. The one exception is the summary fallback (below):
it sends a refused request again inside one metered call.

``stream`` (TASK-76) makes ``request`` send a streamed request and read it
to the end. The read timeout of the HTTP client (model setting
``timeout``) then applies to the wait for each chunk, not to the whole
reply. A reasoning model can think for minutes before its first output.
OpenRouter sends keep-alive comments in that time. The read timeout limits
each silent gap. The caller still gets one ``ModelResponse``, so the agent graph,
its hooks and the output validators stay on the request path. The meter
records the streamed call as ``request_stream`` does. The model setting
``request_timeout`` (enforced by Pydantic AI) limits the whole request.

The read timeout is the timeout of the SDK client of the chat model
(``build_chat_model``), with a 10 s connect timeout. The native compaction
(``compact_messages``) does not stream. It uses a copy of the SDK client
with the request limit as its read timeout. ``compact_messages`` limits
the call to the ``request_timeout`` and then raises ``ModelRequestTimeout``,
as Pydantic AI does for a request.

Cost of a stream that fails (``request_stream``):

- The stream has usage (for example in an OpenAI ``response.failed``
  event): the meter records that usage.
- The stream fails before the first chunk of the provider (Pydantic AI
  opens the stream when that chunk arrives): as for an unstreamed request
  that fails. The meter records an estimate for a cancel, a timeout or a
  transport error after the send (``errors.billed_unknown``, TASK-175).
  An HTTP error or a connection that never sent the request costs
  nothing.
- The provider reports an error before any output, with no usage, outside
  an open stream: no cost, as for an unstreamed request that fails with
  an HTTP error.
- Any other end without usage (a read timeout, a cancel, the request
  limit, an error event inside the open stream, an error after output, a
  stream with no usage event): the
  provider can bill the tokens that it got and made, so the meter records
  an estimate (``MeteredCall.usage_unknown``, TASK-169): the input of the
  reservation and the streamed output estimate (``StreamWatch``).
- A request that the provider refuses (``errors.provider_refused``) costs
  nothing, with the cost source ``refused``.

The reservation assumes a cold prompt cache and the full output limit:
``max_tokens`` from the model settings, or ``chat_max_output_tokens``. An
``anthropic`` chat model sends ``max_tokens`` (``anthropic_max_output_tokens``,
and ``compaction_max_output_tokens`` for a compaction), so the reservation
and the request use the same limit (TASK-195). A cold cache gives no
cache read discount. With a prompt cache, the meter prices the input as
cache writes when a cache write costs more than uncached input
(``Meter.estimate``).

The prompt is what the provider gets (TASK-163): the messages without the
instructions that each earlier request of the history keeps, the
instructions of the current request once (or the instructions that a
compaction call gives in their place), and the tool and output tool
definitions. The input is at most the context window of the model,
because the provider refuses a larger request. The window comes from the
catalogue, so a debug log line records each cap.

``cache`` is the prompt cache lifetime of the requests (``cache.py``).
``ProvidersComponent.chat_model`` puts the provider-specific cache settings
in the model settings of the wrapped model, and gives the ``CacheUse`` to
``MeteredModel``, so that the meter prices cache writes by lifetime. A
provider default that needs cache markers (Anthropic) counts only for a
request with markers: the unified ``cache`` setting (the ``Caching``
capability), a provider cache setting, or a ``CachePoint`` in the messages.

Each request gives its shape (``RequestShape``: the model, its messages,
its settings, its request parameters with the tools and the instruction
parts, the instructions of a compaction call and the meter purpose) to the
recorder of ``current_shapes``, before the meter reserves, so an ok and a
refused request each give it. A code agent turn sets the recorder. The
budget check of a held agent (TASK-164) prices the next call from the
shape with ``RequestShape.pusd``. ``reservation`` gives the call spec and
the token estimate of each request, so the real reservation and the check
use the same estimate.

A failed request records the provider request ID (TASK-91,
``errors.provider_request_id``). An HTTP error carries it in its headers.
An error inside an open stream does not, so ``request_stream`` attaches
the request ID of the stream to it (``stream_request_id``). Pydantic AI
reads the first chunk of a stream while it opens the stream. So
``OpenRouterChatModel`` (``breakpoints.py``) and ``HagentResponsesModel``
attach the ID to an error in that chunk.

``reasoning_effort`` is the reasoning effort of the model reference
(``reasoning.py``). ``reasoning_effort_sent`` is true when the requests
carry it. The meter records both for each request.

Stream statistics (TASK-110): the trace must show if a failed call hung
or streamed for a long time. Each call records ``MeteredCall.stream``
(``provider_calls.stream_stats``, JSON):

- A streamed call (``request_stream``) records ``streamed: true``,
  ``events`` (the stream events of Pydantic AI that the call received),
  ``first_event_s`` and ``last_event_s`` (seconds from the call start, or
  null), ``silent_s`` (seconds from the last event, or from the call
  start, to the end of the call), ``parts`` (the parts of the response by
  part kind), ``bytes`` (the UTF-8 bytes of the text, the thinking text
  and the tool call arguments) and ``estimated_output_tokens``
  (``bytes / STREAM_CHARS_PER_TOKEN``). The parts come from the partial
  response of Pydantic AI (``StreamedResponse.get``), also when the stream
  fails. A stream that never opens records 0 events.
- An unstreamed request and a native compaction record
  ``streamed: false``.

The estimate is a lower limit: hidden reasoning tokens send no text. The
event count and the event times come from a per-instance wrapper of the
private ``StreamedResponse._get_event_iterator`` (Pydantic AI 2.77), so
the request deadlines of Pydantic AI stay as they are. A test pins it.
The times use the monotonic clock, not the clock of the meter.

``ProvidersComponent.chat_model`` puts a ``SummaryFallbackModel``
(``reasoning.py``) between ``MeteredModel`` and the provider model. It asks
for a reasoning summary (``detailed`` when an OpenAI request reasons). When
the provider refuses it, it sends the request again with a lower level, in
the same metered call.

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

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx2
from openai import AsyncOpenAI
from openai.types import responses
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRequestTimeout,
)
from pydantic_ai.messages import (
    BaseToolCallPart,
    CachePoint,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ModelResponseStreamEvent,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai.models import (
    Model,
    ModelRequestContext,
    ModelRequestParameters,
    StreamedResponse,
)
from pydantic_ai.models.openai import (
    OpenAIResponsesModel,
    OpenAIResponsesModelSettings,
    OpenAIResponsesStreamedResponse,
)
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.settings import ModelSettings, merge_model_settings
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RequestUsage
from pydantic_core import to_json

from hagent_app.providers.anthropic_model import build_anthropic_model
from hagent_app.providers.breakpoints import OpenRouterChatModel
from hagent_app.providers.cache import CacheUse
from hagent_app.providers.config import KeySource, Provider, ProvidersConfig
from hagent_app.providers.errors import (
    MissingKeyError,
    attach_request_id,
    request_id_of,
)
from hagent_app.providers.meter import CallSpec, Meter, MeteredCall, current_purpose
from hagent_app.providers.prices import PriceTable, TokenUsage

if TYPE_CHECKING:
    from hagent_app.providers.catalogue import ModelCatalogue

_LOG = logging.getLogger(__name__)

# A conservative estimate of characters per token, for the reservation.
CHARS_PER_TOKEN = 3
# Bytes per token, for the estimate of the streamed output (TASK-110).
STREAM_CHARS_PER_TOKEN = 4
# The stream statistics of an unstreamed call.
NOT_STREAMED: dict[str, Any] = {"streamed": False}


# The SDK client of a running compaction (``HagentResponsesModel``).
_compaction_client: ContextVar[AsyncOpenAI | None] = ContextVar(
    "hagent_compaction_client", default=None
)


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

    It also attaches the provider request ID (TASK-91) to an error in the
    first event of a stream, like ``OpenRouterChatModel``. Pydantic AI reads
    that event while it opens the stream, so ``MeteredModel`` gets no stream
    to read the ID from.
    """

    async def _process_streamed_response(
        self,
        response: Any,
        model_settings: OpenAIResponsesModelSettings,
        model_request_parameters: ModelRequestParameters,
        **kwargs: Any,
    ) -> OpenAIResponsesStreamedResponse:
        # ``response`` is an SDK ``AsyncStream`` or a private WebSocket
        # stream type. Only the SDK stream has the HTTP response.
        try:
            return await super()._process_streamed_response(
                response, model_settings, model_request_parameters, **kwargs
            )
        except Exception as err:
            headers = getattr(getattr(response, "response", None), "headers", None)
            attach_request_id(err, request_id_of(headers))
            raise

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

    def __init__(
        self,
        model_name: str,
        *,
        provider: OpenAIProvider,
        settings: ModelSettings | None = None,
        compaction_timeout: httpx2.Timeout | None = None,
    ) -> None:
        super().__init__(model_name, provider=provider, settings=settings)
        # The timeout of a native compaction request, or None for the
        # client timeout.
        self.compaction_timeout = compaction_timeout

    @property
    def client(self) -> AsyncOpenAI:
        """The SDK client: the compaction copy while a compaction runs."""
        return _compaction_client.get() or super().client

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        """Compaction with ``compaction_timeout``.

        Pydantic AI sends the compaction with the timeout of the SDK client
        (no per-request timeout). This method gives the call a copy of the
        client with ``compaction_timeout``. The copy shares the HTTP
        client. A context variable holds it, so a concurrent request of
        this model keeps the normal client.
        """
        if self.compaction_timeout is None:
            return await super().compact_messages(
                request_context, instructions=instructions
            )
        copy = super().client.with_options(timeout=self.compaction_timeout)
        token = _compaction_client.set(copy)
        try:
            return await super().compact_messages(
                request_context, instructions=instructions
            )
        finally:
            _compaction_client.reset(token)


# The connect timeout of the chat requests.
CONNECT_TIMEOUT = 10.0


def build_chat_model(  # noqa: PLR0913
    provider: Provider,
    model: str,
    keys: KeySource,
    config: ProvidersConfig,
    http_client: httpx2.AsyncClient | None = None,
    *,
    settings: ModelSettings | None = None,
    read_timeout: float | None = None,
    compaction_timeout: float | None = None,
) -> Model:
    """Create the Pydantic AI chat model for ``provider`` and ``model``.

    ``settings`` become the default model settings of the model.
    ``read_timeout`` is the read timeout of the SDK client, with a connect
    timeout of ``CONNECT_TIMEOUT``. ``None`` keeps the timeout of
    ``http_client``. ``compaction_timeout`` is the read timeout of a native
    compaction request (OpenAI and Anthropic).
    """
    key = keys.key(provider)
    if not key:
        msg = f"no API key for {provider}"
        raise MissingKeyError(msg)
    base_url = config.base_url(provider)
    if provider == "anthropic":
        return build_anthropic_model(
            model,
            api_key=key.reveal(),
            base_url=base_url,
            http_client=http_client,
            settings=settings,
            timeout=None
            if read_timeout is None
            else httpx2.Timeout(read_timeout, connect=CONNECT_TIMEOUT),
            compaction_timeout=None
            if compaction_timeout is None
            else httpx2.Timeout(compaction_timeout, connect=CONNECT_TIMEOUT),
        )
    timeout: dict[str, Any] = (
        {}
        if read_timeout is None
        else {"timeout": httpx2.Timeout(read_timeout, connect=CONNECT_TIMEOUT)}
    )
    client = AsyncOpenAI(
        base_url=base_url,
        api_key=key.reveal(),
        http_client=http_client,
        max_retries=0,
        **timeout,
    )
    if provider == "openai":
        return HagentResponsesModel(
            model,
            provider=OpenAIProvider(openai_client=client),
            settings=settings,
            compaction_timeout=None
            if compaction_timeout is None
            else httpx2.Timeout(compaction_timeout, connect=CONNECT_TIMEOUT),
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


def upstream_of(response: ModelResponse) -> str | None:
    """The upstream provider that served an OpenRouter response (TASK-198).

    OpenRouter names it in the ``provider`` field of the chat completion
    and of each stream chunk, as a display name (for example
    ``"Anthropic"`` or ``"Amazon Bedrock"``), not as a routing slug.
    Pydantic AI gives it as ``provider_details["downstream_provider"]``.
    Other providers give ``None``."""
    value = (response.provider_details or {}).get("downstream_provider")
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True, slots=True)
class RequestShape:
    """One chat request as the meter sees it (TASK-164). ``instructions``
    are the instructions of a compaction call (``compact_messages``), else
    ``None``. ``purpose`` is the meter purpose of the call
    (``current_purpose``)."""

    model: MeteredModel
    messages: Sequence[ModelMessage]
    settings: ModelSettings | None
    params: ModelRequestParameters
    instructions: str | None
    purpose: str | None

    @property
    def agent_id(self) -> str | None:
        """The agent that the request belongs to (the payer of the model)."""
        return self.model.agent_id

    def prompt(self) -> ModelRequest | None:
        """The newest request of the messages with a user prompt or a
        system prompt, with those parts only, or ``None``. For the first
        request of a turn it is the turn prompt."""
        return _newest_prompt(self.messages)

    def pusd(
        self,
        messages: Sequence[ModelMessage],
        model: MeteredModel | None = None,
        max_input_tokens: int | None = None,
    ) -> int:
        """The reservation in pico-USD of this request with ``messages`` in
        place of its own messages, on ``model`` (else its own model), with
        the same settings, tools and instructions. ``max_input_tokens``
        caps the input estimate. Raise ``PriceUnknownError`` as
        ``Meter.estimate`` does."""
        model = self.model if model is None else model
        spec, usage = model.reservation(
            messages, self.settings, self.params, self.instructions
        )
        if max_input_tokens is not None and usage.input_tokens > max_input_tokens:
            usage = replace(usage, input_tokens=max_input_tokens)
        return model.meter.estimate(spec, usage)[0]


# The recorder of the request shapes of the current code agent turn
# (TASK-164), or ``None``. The conversation runner sets it for each turn.
current_shapes: ContextVar[Callable[[RequestShape], None] | None] = ContextVar(
    "current_shapes", default=None
)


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
        compaction_max_output_tokens: int | None = None,
        cache: CacheUse | None = None,
        reasoning_effort: str | None = None,
        reasoning_effort_sent: bool = False,
        cache_form: str | None = None,
        stream: bool = False,
        catalogue: ModelCatalogue | None = None,
    ) -> None:
        super().__init__(wrapped)
        # The model catalogue: the context window of a model that the
        # profile does not know (TASK-156).
        self.catalogue = catalogue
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
        # The ``max_tokens`` of an on-demand compaction request, or None
        # for the ``max_tokens`` of the model (TASK-195).
        self._compaction_max_output_tokens = compaction_max_output_tokens
        self.cache = cache

    @property
    def agent_id(self) -> str | None:
        """The agent that pays for the calls, or ``None``."""
        return self._agent_id

    @property
    def context_window(self) -> int | None:
        """The context window of the profile (genai-prices). Else the
        catalogue window of the model or its twin (TASK-156), or ``None``."""
        window = super().context_window
        if window is not None and window > 0:
            return window
        if self.catalogue is None:
            return None
        return self.catalogue.context_window(self._vendor, self.wrapped.model_name)

    @property
    def meter(self) -> Meter:
        """The meter of the requests."""
        return self._meter

    @property
    def price_table(self) -> PriceTable:
        """The price table of the meter."""
        return self._meter.prices

    @property
    def price_provider(self) -> str:
        """The provider name of the price table for this model."""
        return self._vendor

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
        instructions: str | None = None,
    ) -> TokenUsage:
        """The token usage to reserve for one call (module docstring).

        ``instructions`` replaces the instructions of the request when it
        is not ``None``: a compaction call can override them."""
        # Each request of the history keeps its own copy of the
        # instructions, but the provider gets only the instructions of the
        # current request (TASK-163).
        sent = [
            replace(m, instructions=None)
            if isinstance(m, ModelRequest) and m.instructions is not None
            else m
            for m in messages
        ]
        chars = len(ModelMessagesTypeAdapter.dump_json(sent))
        if instructions is None:
            chars += sum(len(t) for t in _sent_instructions(messages, params))
        else:
            chars += len(instructions)
        tools = [*params.function_tools, *params.output_tools]
        chars += len(to_json([t.__dict__ for t in tools]))
        input_tokens = chars // CHARS_PER_TOKEN + 1
        window = self.context_window
        if window is not None and 0 < window < input_tokens:
            # The provider refuses a larger request, so it never bills more.
            # The window comes from the catalogue, so log the cap.
            _LOG.debug(
                "reservation input capped at the context window of %s:"
                " %d estimated tokens, window %d",
                self.wrapped.model_name,
                input_tokens,
                window,
            )
            input_tokens = window
        merged: dict[str, Any] = {**(self.settings or {}), **(model_settings or {})}
        max_tokens = merged.get("max_tokens") or self._max_output_tokens
        return TokenUsage(input_tokens=input_tokens, output_tokens=int(max_tokens))

    def reservation(
        self,
        messages: Sequence[ModelMessage],
        model_settings: ModelSettings | None,
        params: ModelRequestParameters,
        instructions: str | None = None,
    ) -> tuple[CallSpec, TokenUsage]:
        """The call spec and the token estimate that the meter reserves for
        one request. Each request and the budget check of a held agent
        (``RequestShape``) use it, so both give the same amount."""
        return (
            self._spec(messages, model_settings),
            self._estimate(messages, model_settings, params, instructions),
        )

    @asynccontextmanager
    async def _call(
        self,
        messages: Sequence[ModelMessage],
        model_settings: ModelSettings | None,
        params: ModelRequestParameters,
        instructions: str | None = None,
    ) -> AsyncIterator[MeteredCall]:
        """``Meter.call`` for one request. The recorder of
        ``current_shapes`` gets the shape of the request first, so a refused
        request gives it too."""
        record = current_shapes.get()
        if record is not None:
            record(
                RequestShape(
                    self,
                    list(messages),
                    model_settings,
                    params,
                    instructions,
                    current_purpose.get(),
                )
            )
        spec, estimate = self.reservation(
            messages, model_settings, params, instructions
        )
        async with self._meter.call(spec, estimate) as call:
            yield call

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
        async with self._call(
            messages, model_settings, model_request_parameters
        ) as call:
            call.stream = dict(NOT_STREAMED)
            response = await self.wrapped.request(
                messages, model_settings, model_request_parameters
            )
            call.complete(token_usage(response.usage), reported_cost(response))
            call.upstream = upstream_of(response)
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
        async with self._call(
            messages, model_settings, model_request_parameters
        ) as call:
            watch = StreamWatch(time.monotonic())
            opened: StreamedResponse | None = None
            try:
                async with self.wrapped.request_stream(
                    messages, model_settings, model_request_parameters, run_context
                ) as stream:
                    opened = stream
                    watch.attach(stream)
                    try:
                        yield stream
                    except BaseException as err:
                        if isinstance(err, Exception):
                            attach_request_id(err, stream_request_id(stream))
                        _record_failed_stream(call, stream.get(), err)
                        raise
                    # Record what the stream used, also when the caller stops
                    # early: the provider bills the tokens that it sent.
                    response = stream.get()
                    call.upstream = upstream_of(response)
                    if response.usage.input_tokens == 0:
                        # The stream stopped before its usage event.
                        call.usage_unknown()
                    else:
                        call.complete(
                            token_usage(response.usage), reported_cost(response)
                        )
            finally:
                call.stream = watch.stats(None if opened is None else opened.get())

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        """Provider-side compaction (Pydantic AI ``NativeCompaction``): one
        metered call, as a request. The meter reserves its cost first and
        records its usage. The purpose is ``current_purpose``. The provider
        gets the projected history, as with a request (module docstring).

        The compaction endpoint does not stream. The ``request_timeout``
        deadline limits the call, as Pydantic AI does for a request
        (``NativeCompaction`` calls this method directly). The read
        timeout is the ``compaction_timeout`` of ``HagentResponsesModel``
        or ``AnthropicChatModel``.

        With ``compaction_max_output_tokens`` (Anthropic, TASK-195), the
        request sends that ``max_tokens`` in place of the one of the chat
        model, and the meter reserves it."""
        settings = request_context.model_settings
        if self._compaction_max_output_tokens is not None:
            settings = merge_model_settings(
                settings, {"max_tokens": self._compaction_max_output_tokens}
            )
        request_context = replace(
            request_context,
            messages=self.wrapped.prepare_messages(
                list(request_context.messages),
                request_context.model_request_parameters,
            ),
            model_settings=settings,
        )
        messages = request_context.messages
        settings = request_context.model_settings
        merged = merge_model_settings(self.wrapped.settings, settings) or {}
        limit = merged.get("request_timeout")
        try:
            async with asyncio.timeout(limit):
                async with self._call(
                    messages,
                    settings,
                    request_context.model_request_parameters,
                    instructions,
                ) as call:
                    call.stream = dict(NOT_STREAMED)
                    response = await self.wrapped.compact_messages(
                        request_context, instructions=instructions
                    )
                    call.complete(token_usage(response.usage), reported_cost(response))
        except TimeoutError as err:
            if limit is None:
                raise
            raise ModelRequestTimeout(self.wrapped.model_name, limit) from err
        return response

    async def batch_create(self, requests: Sequence[Any]) -> Any:
        """Batch requests bypass the meter, so ``MeteredModel`` refuses them."""
        msg = "batch requests are not metered"
        raise NotImplementedError(msg)


@dataclass(slots=True)
class StreamWatch:
    """The event count and event times of one streamed call (TASK-110).

    ``started`` and the event times are ``time.monotonic`` values."""

    started: float
    events: int = 0
    first_event: float | None = None
    last_event: float | None = None

    def attach(self, stream: StreamedResponse) -> None:
        """Count the events of ``stream`` (module docstring).

        Pydantic AI calls ``_get_event_iterator`` when the consumer starts
        to iterate the stream. The wrapper sees each event that the
        provider stream gives, before the deadlines and the event
        processing of Pydantic AI."""
        events = stream._get_event_iterator

        async def counted() -> AsyncIterator[ModelResponseStreamEvent]:
            async for event in events():
                now = time.monotonic()
                if self.first_event is None:
                    self.first_event = now
                self.last_event = now
                self.events += 1
                yield event

        stream._get_event_iterator = counted  # type: ignore[method-assign]

    def stats(self, response: ModelResponse | None) -> dict[str, Any]:
        """The stream statistics at the end of the call."""
        now = time.monotonic()
        parts: dict[str, int] = {}
        size = 0
        for part in [] if response is None else response.parts:
            parts[part.part_kind] = parts.get(part.part_kind, 0) + 1
            size += len(_part_text(part).encode())
        return {
            "streamed": True,
            "events": self.events,
            "first_event_s": self._offset(self.first_event),
            "last_event_s": self._offset(self.last_event),
            "silent_s": round(now - (self.last_event or self.started), 3),
            "parts": parts,
            "bytes": size,
            "estimated_output_tokens": -(-size // STREAM_CHARS_PER_TOKEN),
        }

    def _offset(self, value: float | None) -> float | None:
        return None if value is None else round(value - self.started, 3)


def _sent_instructions(
    messages: Sequence[ModelMessage], params: ModelRequestParameters
) -> list[str]:
    """The instruction texts that go to the provider with the request.

    The parameters of the request carry them (``instruction_parts``). A
    direct ``request`` call has none: then the newest request of the
    history with instructions gives them. Pydantic AI looks at the last two
    requests only, so this fallback counts at most what Pydantic AI
    sends."""
    if params.instruction_parts is not None:
        return [part.content for part in params.instruction_parts]
    for message in reversed(messages):
        if isinstance(message, ModelRequest) and message.instructions is not None:
            return [message.instructions]
    return []


def _newest_prompt(messages: Sequence[ModelMessage]) -> ModelRequest | None:
    """The newest request with a user prompt, with its user prompt and
    system prompt parts only, or ``None``."""
    for message in reversed(messages):
        if isinstance(message, ModelRequest) and any(
            isinstance(p, UserPromptPart) for p in message.parts
        ):
            parts = [
                p
                for p in message.parts
                if isinstance(p, UserPromptPart | SystemPromptPart)
            ]
            return replace(message, parts=parts)
    return None


def _part_text(part: Any) -> str:
    """The output text of a response part: no signatures, no encrypted
    reasoning."""
    if isinstance(part, TextPart | ThinkingPart):
        return part.content
    if isinstance(part, BaseToolCallPart):
        return part.args_as_json_str()
    return ""


def stream_request_id(stream: StreamedResponse) -> str | None:
    """The provider request ID of an open stream, or ``None``.

    Pydantic AI gives an error inside an open stream no headers (Pydantic AI
    2.77). The OpenAI SDK stream keeps the HTTP response of the stream, with
    its headers. The streamed responses of ``OpenAIResponsesModel`` and of
    ``OpenRouterModel`` hold the SDK stream in ``_response.source``, a
    private field. A test pins that shape. Another shape gives ``None``.
    """
    source = getattr(getattr(stream, "_response", None), "source", None)
    return request_id_of(getattr(getattr(source, "response", None), "headers", None))


def _record_failed_stream(
    call: MeteredCall, response: ModelResponse, err: BaseException
) -> None:
    """Record a stream that ended with ``err`` (module docstring)."""
    call.upstream = upstream_of(response)
    if response.usage.input_tokens:
        call.complete(token_usage(response.usage), reported_cost(response))
    elif (
        isinstance(err, ModelAPIError)
        and not isinstance(err, ModelConnectionError | ModelRequestTimeout)
        and not getattr(err, "in_stream", False)
        and not response.parts
    ):
        # The provider refused the request before any output: no cost.
        return
    else:
        # An error event inside the open stream (``in_stream``) counts
        # too: the provider read the input, and it can have reasoned with
        # no visible output (TASK-175).
        call.usage_unknown()
