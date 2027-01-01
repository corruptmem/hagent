"""The model relay of the machine channel (design-machine section 5.1).

A machine agent calls a model with a stock SDK. The channel gives the
request to ``ModelRelay.prepare`` (steps 1, 2 and the JSON of the provider
request) and then to ``ModelRelay.send`` (steps 3 to 5). Between them, the
channel drops the parsed body. The relay:

1. reads the model key from the body (``<provider>/<model>``, as the
   setting ``allowed_models`` names it) and finds the provider;
2. checks the model with ``ProvidersComponent.check_allowed``: the model
   must be known, and the list of allowed models of the harness of the
   agent must allow it. Then it refuses a field, a tool of the provider or
   media that is not in the closed lists of ``json_fields`` and that the
   definition of the agent does not permit (``provider_tools.py``);
3. reserves the expected cost with ``Meter.call``. The agent pays from its
   own budget and from the budget of its harness. No operator turn skips a
   budget (``current_operator`` is ``None``). The reservation counts a cold
   prompt cache: with cache marks in the request, the whole input at the write
   rate of their longest lifetime (TASK-210.37). When this does not fit the
   rest of a budget, the relay gives the marks 5 minutes, and then removes them;
4. sends the request to the provider with the key of the app, and writes
   the reply to the channel: JSON, or the SSE events of a stream as they
   come. It sends a request again only for an in-flight 402 (below);
5. records the usage and the cost of the reply.

Terms:

- **Family**: the API form of a path: OpenAI chat completions, OpenAI
  responses, OpenAI decisions or Anthropic messages. A refusal and an error use
  the error shape of the family (design-machine section 4).
- **Decision model**: a model that answers typed questions about some values
  with probabilities (``decisions.py``). Only a model of the list of decision
  models can take a decision call. The path has the native form of OpenAI, so the
  decision models of OpenRouter do not work there.
- **Model key**: ``<provider>/<model>``, for example ``openai/gpt-5.2`` or
  ``openrouter/anthropic/claude-sonnet-5.5``. A model ID with no known
  provider prefix goes to the default provider of the family (``openai``
  or ``anthropic``).

In-flight 402 (TASK-186): OpenRouter can refuse a request with HTTP 402 and
the reason ``in_flight_budget_exhausted``. The balance then cannot cover the
other requests that still run, and the same request can work after they end.
No SDK retries a 402, so the relay does, before the agent gets a byte. It
waits for the ``Retry-After`` of the reply plus a random part, else for a
backoff (``retry.RetryPolicy``). It sends the request at most
``in_flight_attempts`` times, and all waits together are at most
``IN_FLIGHT_WAIT_SECONDS``. A ``Retry-After`` or a backoff that does not fit
in the rest of this time ends the retries. The reservation stays during the
waits, so the budgets count the call. The call has one record, with the result
of the last attempt. The relay stops the waits when the program closes its
connection or the maintenance mode starts. After the last attempt, the agent
gets the 402 with ``x-should-retry: false``, so its SDK adds no retries. The
message of the error starts with the reason. Every other HTTP 402 goes to the
agent at once.

Secrets: the relay removes the key of the agent (a dummy) and adds the key
of the app. Only allowlisted headers of the provider reply reach the
agent. A provider reply with HTTP 401 or 403 can echo a part of the key,
so the agent gets a general ``upstream_error`` in its place. Each other
error text goes through ``redact``.

The relay reads the key and the base URL of the provider at each call. A
provider with no key refuses the model (``model_not_allowed``).

Output estimate: a stream that ends with no usage (for example an OpenAI
chat stream without ``stream_options.include_usage``, or a stream that the
machine or the provider cut) settles as an estimate. The relay counts the
UTF-8 bytes of the streamed output (text, thinking text and tool call
arguments) and gives ``estimated_output_tokens`` to the meter in
``MeteredCall.stream``. An Anthropic stream that sent ``message_start``
but no ``message_delta`` has only the input usage, so it also settles as
an estimate.

Error in a stream: a provider can send an error event after the HTTP 200. The
stream goes to the agent as it is. The record of the call then has the error,
with the HTTP status that the same error has before a stream (when its code
gives one), and the usage or the estimate.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol, cast

import httpx2

from hagent_app import json_text
from hagent_app.json_body import CacheMark, Changes, Content, Fields, ModelBody, whole
from hagent_app.json_effort import refusal
from hagent_app.json_fields import (
    SEARCHES_TEXT,
    Finding,
    is_web_search,
    searches_web,
)
from hagent_app.json_media import Family as Family  # noqa: PLC0414 - re-export
from hagent_app.json_searches import SearchCalls
from hagent_app.maintenance.gate import MaintenanceError
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
    first_offers,
    model_allowed,
)
from hagent_app.providers.config import (
    PROVIDERS,
    KeySource,
    Provider,
    ProvidersConfig,
    redact,
)
from hagent_app.providers.effort_cap import has_effort, real_cap
from hagent_app.providers.errors import (
    IN_FLIGHT_REASON,
    QUOTA_CODES,
    BudgetExceededError,
    ErrorReply,
    PriceUnknownError,
    ProviderHTTPError,
    in_flight_exhausted,
    refusal_status,
    retry_after,
)
from hagent_app.providers.meter import (
    CallSpec,
    MeteredCall,
    current_operator,
    harness_kind,
)
from hagent_app.providers.output_limits import most_output, output_limits
from hagent_app.providers.prices import DECISIONS, Rates, TokenUsage
from hagent_app.providers.provider_tools import ProviderAccess, problem
from hagent_app.providers.retry import RetryPolicy

if TYPE_CHECKING:
    from hagent_app.providers.cache import CacheTable
    from hagent_app.providers.catalogue import ModelCatalogue
    from hagent_app.providers.decisions import DecisionModel
    from hagent_app.providers.meter import Meter

_LOG = logging.getLogger(__name__)

ANTHROPIC_VERSION = "2023-06-01"
# The providers of each family. The first one is the default.
FAMILY_PROVIDERS: Mapping[Family, tuple[str, ...]] = {
    "openai_chat": ("openai", "openrouter"),
    "openai_responses": ("openai", "openrouter"),
    "openai_decisions": ("openai",),
    "anthropic_messages": ("anthropic",),
}
# The path of each family below the base URL of the provider.
FAMILY_PATHS: Mapping[Family, str] = {
    "openai_chat": "/chat/completions",
    "openai_responses": "/responses",
    "openai_decisions": "/decisions",
    "anthropic_messages": "/v1/messages",
}
# The reply headers of a provider that reach the agent.
PASS_HEADERS = (
    "content-type",
    "retry-after",
    "retry-after-ms",
    "x-request-id",
    "request-id",
    "openai-processing-ms",
    "x-should-retry",
)
# The reply header that stops the retry of a stock SDK. The relay adds it
# to each error of its own; a provider error passes with its own headers.
NO_RETRY = {"x-should-retry": "false"}
# The values of the header ``anthropic-beta`` that reach the Anthropic API. The
# relay drops each other value. Not here: the values that belong to a refused field
# or tool, for example ``files-api-*``, ``fast-mode-*`` and
# ``compact-*``, and ``context-1m-*``: a prompt above 200,000 tokens had a higher
# price on the models that need this value, and the price table does not have it.
ANTHROPIC_BETAS = frozenset(
    {
        "advanced-tool-use-2025-11-20",
        "cache-diagnosis-2026-04-07",
        "claude-code-20250219",
        "computer-use-2024-10-22",
        "computer-use-2025-01-24",
        "computer-use-2025-11-24",
        "context-management-2025-06-27",
        "dev-full-thinking-2025-05-14",
        "effort-2025-11-24",
        "extended-cache-ttl-2025-04-11",
        "fine-grained-tool-streaming-2025-05-14",
        "inline-tools-2026-09-15",
        "interleaved-thinking-2025-05-14",
        "mid-conversation-output-config-2026-07-01",
        "mid-conversation-system-clear-at-2026-08-21",
        "mid-conversation-tool-changes-2026-07-01",
        "model-context-window-exceeded-2025-08-26",
        "output-128k-2025-02-19",
        "pdfs-2024-09-25",
        "per-turn-control-2026-07-01",
        "prompt-caching-2024-07-31",
        "structured-outputs-2025-11-13",
        "structured-outputs-2025-12-15",
        "task-budgets-2026-03-13",
        "thinking-binding-controls-2026-08-01",
        "thinking-display-updates-2026-08-18",
        "thinking-token-count-2026-05-13",
        "token-efficient-tools-2025-02-19",
        "tool-examples-2025-10-29",
        "tool-search-tool-2025-10-19",
    }
)
# The values for a remote MCP server. They pass only with a permitted server.
MCP_BETAS = frozenset(
    {"mcp-client-2025-11-20", "mcp-client-2026-09-15", "mcp-client-2026-11-21"}
)
CHARS_PER_TOKEN = 3
# The part of a request that the HTTP client gets at a time.
PART_BYTES = 256 * 1024
# Bytes per token, for the estimate of the streamed output.
STREAM_CHARS_PER_TOKEN = 4
# The keys of a stream delta that hold no model output (also signatures).
_DELTA_META = frozenset(
    {
        "type",
        "role",
        "index",
        "id",
        "call_id",
        "item_id",
        "signature",
        "stop_reason",
        "stop_sequence",
    }
)
# The last events of a Responses stream. Each has the usage in ``response``.
_RESPONSE_ENDS = frozenset(
    {"response.completed", "response.incomplete", "response.failed"}
)
# The HTTP status of an error with this code. The agent library of the default
# agent reads an error event in the same way.
_STREAM_STATUSES = {"context_length_exceeded": 400, **dict.fromkeys(QUOTA_CODES, 429)}
MAX_ERROR_BYTES = 64 * 1024
# The transport errors before the request left the app. After each other one, the
# provider can have read the request and done the work.
_UNSENT = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.UnsupportedProtocol,
)
CONNECT_SECONDS = 10.0
# A provider reply with one of these statuses can echo a part of the key.
_AUTH_STATUSES = frozenset({401, 403})
_HTTP_ERROR = 400
_HTTP_PAYMENT_REQUIRED = 402
# The longest time that one call waits for the other requests of the OpenRouter
# account to end (in-flight 402). It is well below the 600 s that the stock SDKs
# wait for an answer.
IN_FLIGHT_WAIT_SECONDS = 120.0
# The wait checks each step that the program is still there.
_PAUSE_STEP_SECONDS = 1.0
_sleep = asyncio.sleep


def _price_row(rates: Rates) -> dict[str, float]:
    return {
        "input": float(rates.input),
        "cache_read": float(rates.cache_read_rate),
        "cache_write": float(rates.cache_write_rate),
        "output": float(rates.output),
    }


class RelayRefusal(Exception):  # noqa: N818 - a refusal, not a fault
    """The relay refused the call before any byte went to the provider.
    ``code`` is a code of design-machine section 4.2. ``never``: no day can pay the
    call (``BudgetExceededError``)."""

    def __init__(self, code: str, message: str, *, never: bool = False) -> None:
        super().__init__(message)
        self.never = never
        self.code = code
        self.message = message


def _budget_text(agent_id: str | None, err: BudgetExceededError) -> str:
    """The text of a 402 for the agent. The amounts of a budget that is not its
    own tell the costs of other agents, so they stay out. The agent knows a
    budget of hagent by the start of the text."""
    if err.payer is not None and err.payer == agent_id:
        return str(err)
    owner = (
        "all machine agents"
        if err.payer is None or harness_kind(err.payer) is not None
        else f"the parent agent {err.payer}"
    )
    return f"daily budget of {owner} is spent, or its rest is too small for this call"


class ChannelWriter(Protocol):
    """The reply side of one channel request (the channel server)."""

    def closed(self) -> bool:
        """True when the program closed its connection."""

    async def json(self, status: int, body: Any, headers: Mapping[str, str]) -> None:
        """Send a whole JSON reply."""

    async def read(self, parts: AsyncIterable[bytes]) -> tuple[bytearray, Any]:
        """Read a whole answer that can be large, inside the limits of the
        channel. Return its bytes and the fields used by the meter."""

    async def raw(
        self, status: int, data: bytearray, headers: Mapping[str, str]
    ) -> None:
        """Send the bytes of ``read`` as they are."""

    async def start_stream(self, status: int, headers: Mapping[str, str]) -> None:
        """Send the status and the headers of a stream."""

    async def write(self, data: bytes) -> None:
        """Send a part of the stream. Raise ``ConnectionError`` when the
        agent closed the connection."""


class Checks(Protocol):
    """The model checks of the providers component."""

    def check_allowed(
        self, provider: str, model: str, agent_id: str | None, *, decision: bool = ...
    ) -> None: ...


# ------------------------------------------------------------ error shapes

# design-machine section 4.2: (OpenAI type, Anthropic type) of each code.
_SHAPES: Mapping[str, tuple[str, str]] = {
    "bad_request": ("invalid_request_error", "invalid_request_error"),
    "not_found": ("invalid_request_error", "not_found_error"),
    "not_supported": ("invalid_request_error", "not_found_error"),
    "scope_denied": ("permission_error", "permission_error"),
    "agent_off": ("permission_error", "permission_error"),
    "model_not_allowed": ("permission_error", "permission_error"),
    # An Anthropic error has no code: this type says that the request is the cause,
    # and not the model.
    "request_not_allowed": ("permission_error", "invalid_request_error"),
    "budget_spent": ("insufficient_quota", "billing_error"),
    "rate_limited": ("rate_limit_error", "rate_limit_error"),
    "too_large": ("invalid_request_error", "request_too_large"),
    "upstream_error": ("api_error", "api_error"),
    "maintenance": ("api_error", "overloaded_error"),
}


def openai_error(code: str, message: str) -> dict[str, Any]:
    """The OpenAI error body of a channel code."""
    kind = _SHAPES.get(code, ("api_error", "api_error"))[0]
    return {"error": {"type": kind, "code": code, "message": message, "param": None}}


def anthropic_error(code: str, message: str) -> dict[str, Any]:
    """The Anthropic error body of a channel code."""
    kind = _SHAPES.get(code, ("api_error", "api_error"))[1]
    return {"type": "error", "error": {"type": kind, "message": message}}


def family_error(family: Family, code: str, message: str) -> dict[str, Any]:
    """The error body of ``family`` for a channel code."""
    if family == "anthropic_messages":
        return anthropic_error(code, message)
    return openai_error(code, message)


def stream_error(family: Family, code: str, message: str) -> bytes:
    """An error event inside an open stream (design-machine section 4.2)."""
    if family == "anthropic_messages":
        data = json_text.dumps(anthropic_error(code, message))
        return f"event: error\ndata: {data}\n\n".encode()
    if family == "openai_responses":
        event = {"type": "error", "code": code, "message": message, "param": None}
        return f"event: error\ndata: {json_text.dumps(event)}\n\n".encode()
    return f"data: {json_text.dumps(openai_error(code, message))}\n\n".encode()


def text_codes(body: Any) -> Any:
    """Change a numeric ``error.code`` (OpenRouter) into text, so that the
    OpenAI error shape holds (design-machine section 4.2)."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), int):
            return {**body, "error": {**error, "code": str(error["code"])}}
    return body


# ------------------------------------------------------------------ usage


def _details(usage: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    for key in keys:
        value = usage.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _cost(usage: Mapping[str, Any]) -> Decimal | None:
    cost = usage.get("cost")
    if isinstance(cost, int | float) and not isinstance(cost, bool):
        return Decimal(str(cost))
    return None


def openai_usage(usage: Mapping[str, Any]) -> TokenUsage:
    """The token counts of an OpenAI usage object: chat completions
    (``prompt_tokens``) or responses (``input_tokens``). The input count
    includes the cached tokens."""
    prompt = _details(usage, "prompt_tokens_details", "input_tokens_details")
    output = _details(usage, "completion_tokens_details", "output_tokens_details")
    return TokenUsage(
        input_tokens=whole(usage.get("prompt_tokens"))
        or whole(usage.get("input_tokens")),
        cache_read_tokens=whole(prompt.get("cached_tokens")),
        cache_write_tokens=whole(prompt.get("cache_write_tokens")),
        output_tokens=whole(usage.get("completion_tokens"))
        or whole(usage.get("output_tokens")),
        reasoning_tokens=whole(output.get("reasoning_tokens")),
        # Only OpenRouter counts them here.
        web_searches=_counted(usage, "server_tool_use_details", "server_tool_use"),
    )


def anthropic_usage(usage: Mapping[str, Any]) -> TokenUsage:
    """The token counts of an Anthropic usage object. Anthropic counts the
    cache reads and writes outside ``input_tokens``; ``TokenUsage`` counts
    them inside."""
    read = whole(usage.get("cache_read_input_tokens"))
    write = whole(usage.get("cache_creation_input_tokens"))
    return TokenUsage(
        input_tokens=whole(usage.get("input_tokens")) + read + write,
        cache_read_tokens=read,
        cache_write_tokens=write,
        output_tokens=whole(usage.get("output_tokens")),
        cache_write_5m_tokens=whole(_short_writes(usage)),
        web_searches=_counted(usage, "server_tool_use"),
    )


def _counted(usage: Mapping[str, Any], *keys: str) -> int:
    """The count of the web searches in a usage object."""
    return max(0, whole(_details(usage, *keys).get("web_search_requests")))


def _short_writes(usage: Mapping[str, Any]) -> Any:
    """The cache writes of 5 minutes in an Anthropic usage object."""
    split = usage.get("cache_creation")
    return split.get("ephemeral_5m_input_tokens") if isinstance(split, dict) else None


@dataclass(slots=True)
class _Seen:
    """What the relay read from a reply: usage, cost and upstream."""

    usage: TokenUsage | None = None
    cost: Decimal | None = None
    upstream: str | None = None
    # Anthropic streams split the usage: message_start, then message_delta.
    anthropic: dict[str, Any] = field(default_factory=dict)
    # An Anthropic stream sent message_start but no message_delta yet: its
    # usage holds the input only, so it is not the usage of the call.
    partial: bool = False
    # The error event of a stream.
    error: Mapping[str, Any] | None = None
    # The UTF-8 bytes of the streamed output: the text, the thinking text
    # and the tool call arguments of each delta.
    output_bytes: int = 0
    # The stream statistics (TASK-110): the events, their
    # times (``time.monotonic``) and the parts by kind.
    started: float = field(default_factory=time.monotonic)
    events: int = 0
    first_event: float | None = None
    last_event: float | None = None
    parts: dict[str, int] = field(default_factory=dict)
    searches: SearchCalls = field(default_factory=SearchCalls)
    _part_keys: set[tuple[Any, ...]] = field(default_factory=set)

    def event(self, family: Family, event: Any) -> None:
        """Read one stream event: its usage, its output and its time."""
        now = time.monotonic()
        self.events += 1
        if self.first_event is None:
            self.first_event = now
        self.last_event = now
        if isinstance(event, Mapping):
            for kind in _new_parts(family, event, self._part_keys):
                self.parts[kind] = self.parts.get(kind, 0) + 1
            found = _event_error(event)
            # A later event can repeat an error with no cause.
            if found and (self.error is None or _more_exact(found, self.error)):
                self.error = found
            self.searches.read(event)
        self.read(family, event, len(self.searches))

    def stats(self) -> dict[str, Any]:
        """The stream statistics of the call (TASK-110)."""
        now = time.monotonic()
        return {
            "streamed": True,
            "events": self.events,
            "first_event_s": self._offset(self.first_event),
            "last_event_s": self._offset(self.last_event),
            "silent_s": round(now - (self.last_event or self.started), 3),
            "parts": dict(self.parts),
            "bytes": self.output_bytes,
            "estimated_output_tokens": -(-self.output_bytes // STREAM_CHARS_PER_TOKEN),
            **({"web_searches": len(self.searches)} if self.searches else {}),
        }

    def _offset(self, value: float | None) -> float | None:
        return None if value is None else round(value - self.started, 3)

    def read(self, family: Family, body: Any, search_count: int) -> None:
        """Read one JSON reply or one stream event."""
        if not isinstance(body, Mapping):
            return
        provider = body.get("provider")
        if isinstance(provider, str) and provider:
            self.upstream = provider
        self.output_bytes += _delta_bytes(family, body)
        if family == "anthropic_messages":
            self._anthropic(body)
            return
        if body.get("type") in _RESPONSE_ENDS:
            body = body.get("response") or {}
        usage = body.get("usage") if isinstance(body, Mapping) else None
        if isinstance(usage, Mapping):
            found = openai_usage(usage)
            # OpenAI has no count in the usage.
            count = max(found.web_searches, search_count)
            self.usage = replace(found, web_searches=count)
            self.cost = _cost(usage)

    def _anthropic(self, body: Mapping[str, Any]) -> None:
        message = body.get("message")
        source = message if isinstance(message, Mapping) else body
        usage = source.get("usage")
        if not isinstance(usage, Mapping):
            return
        kind = body.get("type")
        if kind == "message_start":
            self.partial = True
        elif kind == "message_delta":
            self.partial = False
        for key, value in usage.items():
            # Only the start event has the split of the cache writes, and only the
            # last one has the count of the searches.
            number = isinstance(value, int) and not isinstance(value, bool)
            split = key in {"cache_creation", "server_tool_use"}
            if number or (split and isinstance(value, dict)):
                self.anthropic[key] = value
        self.usage = anthropic_usage(self.anthropic)


def _error_of(body: Any) -> Mapping[str, Any] | None:
    """The value of ``error`` in ``body``, or ``None`` when it is empty. It can
    be a text."""
    found = body.get("error") if isinstance(body, Mapping) else None
    if isinstance(found, str) and found:
        return {"message": found}
    return found if isinstance(found, Mapping) and found else None


def _event_error(event: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The error in a stream event, or ``None``."""
    kind = event.get("type")
    if kind == "response.failed":
        return _error_of(event.get("response")) or {"message": "no cause"}
    if found := _error_of(event):
        return found
    if kind == "error":
        # The Responses API puts the code and the message into the event.
        return event
    choices = event.get("choices")
    found_in = (_error_of(c) for c in (choices if isinstance(choices, list) else []))
    return next((found for found in found_in if found), None)


def _more_exact(new: Mapping[str, Any], old: Mapping[str, Any]) -> bool:
    return bool(new.get("code")) and not old.get("code")


def _stream_status(error: Mapping[str, Any]) -> int | None:
    """The HTTP status that ``error`` has before a stream, when its code gives
    it. OpenRouter sends the status as the code."""
    for code in (error.get("code"), error.get("type")):
        text = str(code)
        if text in _STREAM_STATUSES:
            return _STREAM_STATUSES[text]
        if text.isascii() and text.isdigit() and 400 <= int(text) < 600:  # noqa: PLR2004 - the error statuses
            return int(text)
    return None


def _new_parts(
    family: Family, event: Mapping[str, Any], seen: set[tuple[Any, ...]]
) -> list[str]:
    """The kinds of the response parts that start in one stream event."""
    if family == "anthropic_messages":
        block = event.get("content_block")
        if event.get("type") == "content_block_start" and isinstance(block, Mapping):
            return [str(block.get("type") or "unknown")]
        return []
    if family == "openai_responses":
        item = event.get("item")
        if event.get("type") == "response.output_item.added" and isinstance(
            item, Mapping
        ):
            return [str(item.get("type") or "unknown")]
        return []
    kinds: list[str] = []
    choices = event.get("choices")
    for choice in choices if isinstance(choices, list) else []:
        delta = choice.get("delta") if isinstance(choice, Mapping) else None
        if not isinstance(delta, Mapping):
            continue
        index = choice.get("index")
        candidates: list[tuple[Any, ...]] = []
        if delta.get("content"):
            candidates.append(("text", index))
        if delta.get("reasoning") or delta.get("reasoning_content"):
            candidates.append(("thinking", index))
        calls = delta.get("tool_calls")
        candidates.extend(
            ("tool-call", index, call.get("index"))
            for call in (calls if isinstance(calls, list) else [])
            if isinstance(call, Mapping)
        )
        for key in candidates:
            if key not in seen:
                seen.add(key)
                kinds.append(str(key[0]))
    return kinds


def _delta_bytes(family: Family, event: Mapping[str, Any]) -> int:
    """The UTF-8 bytes of the model output in one stream event."""
    if family == "openai_chat":
        choices = event.get("choices")
        if not isinstance(choices, list):
            return 0
        return sum(
            _text_bytes(choice.get("delta"))
            for choice in choices
            if isinstance(choice, Mapping)
        )
    # Responses: ``response.*.delta`` events. Anthropic: content_block_delta.
    return _text_bytes(event.get("delta"))


def _text_bytes(value: Any) -> int:
    """The UTF-8 bytes of the strings in a delta, without its meta keys."""
    if isinstance(value, str):
        return len(value.encode())
    if isinstance(value, Mapping):
        return sum(_text_bytes(v) for k, v in value.items() if k not in _DELTA_META)
    if isinstance(value, list):
        return sum(_text_bytes(v) for v in value)
    return 0


class _SSE:
    """Reads the ``data:`` lines of an SSE stream, part by part. Each byte
    is searched once, also for a long event in many parts."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        # The bytes of the buffer that hold no line end.
        self._scanned = 0

    def feed(self, data: bytes) -> list[Any]:
        self._buffer += data
        events: list[Any] = []
        start = 0
        while True:
            end = self._buffer.find(b"\n", max(start, self._scanned))
            if end < 0:
                break
            line = bytes(self._buffer[start:end]).rstrip(b"\r")
            start = end + 1
            self._scanned = start
            if not line.startswith(b"data:"):
                continue
            text = line[5:].strip()
            if not text or text == b"[DONE]":
                continue
            with contextlib.suppress(ValueError):
                events.append(json.loads(text))
        del self._buffer[:start]
        self._scanned = len(self._buffer)
        return events


class _UsageFilter:
    """Removes the usage chunk from a chat stream: the program did not ask for it.
    It passes only complete events. Each byte is searched once, as in ``_SSE``."""

    _END = re.compile(rb"\n\r?\n")
    _NO_CHOICES = re.compile(rb'"choices"\s*:\s*\[\s*\]')

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._scanned = 0

    def feed(self, data: bytes) -> bytes:
        """The bytes of the complete events, but not the usage chunk."""
        self._buffer += data
        out = bytearray()
        start = 0
        while end := self._END.search(self._buffer, max(start, self._scanned)):
            event = bytes(self._buffer[start : end.end()])
            start = self._scanned = end.end()
            if not self._is_usage(event):
                out += event
        del self._buffer[:start]
        # An event end can start in the last two bytes.
        self._scanned = max(0, len(self._buffer) - 2)
        return bytes(out)

    def rest(self) -> bytes:
        """The bytes after the last complete event."""
        rest, self._buffer = bytes(self._buffer), bytearray()
        return b"" if self._is_usage(rest) else rest

    def _is_usage(self, event: bytes) -> bool:
        if not self._NO_CHOICES.search(event):
            return False
        return any(
            isinstance(found, dict)
            and found.get("choices") == []
            and isinstance(found.get("usage"), dict)
            for found in _SSE().feed(event + b"\n")
        )


# ------------------------------------------------------------------ relay


# The field for the output limit that the app sets (``output_limits``). The reasoning
# models of OpenAI refuse ``max_tokens``.
_LIMIT_FIELDS: Mapping[tuple[str, Family], str] = {
    ("openai", "openai_chat"): "max_completion_tokens",
    ("openrouter", "openai_chat"): "max_tokens",
    ("openai", "openai_responses"): "max_output_tokens",
    ("openrouter", "openai_responses"): "max_output_tokens",
    ("anthropic", "anthropic_messages"): "max_tokens",
}


def _has(findings: Sequence[Finding], form: str, kind: str) -> bool:
    """True when a permitted request uses ``web_search`` or ``mcp``."""
    if kind == "web_search":
        return any(k == "tool" and is_web_search(form, v) for k, _, v in findings)
    return any(k == kind for k, _, _ in findings)


def _with_limit(changes: Changes, name: str, limit: int) -> Changes:
    return changes._replace(force={**changes.force, name: limit})


def _expected(asked: int, output: int, searches: int) -> TokenUsage:
    """What the app reserves for a call."""
    return TokenUsage(input_tokens=asked, output_tokens=output, web_searches=searches)


@dataclass(frozen=True, slots=True)
class _Target:
    provider: str
    model: str


class _Parts(httpx2.AsyncByteStream):
    """The bytes of a request in small parts. The TLS code encrypts one part
    at a time, and the event loop runs between two parts."""

    def __init__(self, data: bytes | memoryview) -> None:
        self._data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self._data), PART_BYTES):
            yield bytes(self._data[start : start + PART_BYTES])


@dataclass(frozen=True, slots=True)
class PreparedCall:
    """A checked call with the bytes for the provider. It does not hold the
    parsed body of the agent."""

    family: Family
    spec: CallSpec
    estimate: TokenUsage
    request: httpx2.Request
    stream: bool
    # The size of the bytes for the provider.
    size: int
    # The same call with no cache marks and the lowest output limit: the least that
    # it can cost.
    plain: CallSpec
    least: TokenUsage
    # The program did not ask for the usage chunk of its stream.
    hide_usage: bool


@dataclass(frozen=True, slots=True)
class _Written:
    """The bytes of a call for the provider, and what the app reserves for them."""

    data: bytes | memoryview
    spec: CallSpec
    estimate: TokenUsage
    # The same call with the lowest output limit.
    least: TokenUsage


class UpstreamError(ProviderHTTPError):
    """The provider answered with an HTTP error, or with an error event in an
    open stream (``in_stream``). A 4xx status is a refusal, but not in a
    stream: the provider read the input (``errors.provider_refused``).
    ``ModelRelay._complete`` sets the cost of such a call."""

    def __init__(
        self, status: int | None, text: str, *, in_stream: bool = False
    ) -> None:
        start = (
            "the provider sent an error"
            if status is None
            else f"the provider returned HTTP {status}"
        )
        where = " in the stream" if in_stream else ""
        super().__init__(f"{start}{where}: {text}", status)
        self.in_stream = in_stream


async def _error_body(response: httpx2.Response) -> bytes:
    """The body of an error reply, at most ``MAX_ERROR_BYTES``."""
    raw = b""
    with contextlib.suppress(httpx2.HTTPError):  # the status is enough
        async for part in response.aiter_bytes():
            raw += part[: MAX_ERROR_BYTES - len(raw)]
            if len(raw) == MAX_ERROR_BYTES:
                break
    return raw


def _in_flight_reply(response: httpx2.Response, raw: bytes) -> ErrorReply | None:
    """The reply of an in-flight 402, or ``None`` for each other reply."""
    if response.status_code != _HTTP_PAYMENT_REQUIRED:
        return None
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    reply = ErrorReply(response.status_code, body, response.headers)
    return reply if in_flight_exhausted(reply) else None


def _given_up(reply: ErrorReply, attempts: int, waited: float) -> bytes:
    """The body of an in-flight 402 for the agent. The message starts with the
    reason, so that the error of a turn names it, also when it is cut."""
    body = cast("dict[str, Any]", reply.body)
    wrapped = body.get("error")
    error: dict[str, Any] = wrapped if isinstance(wrapped, dict) else body
    text = (
        f"{IN_FLIGHT_REASON}: attempts {attempts}, waited {waited:.0f} s."
        f" {error.get('message') or ''}"
    ).strip()
    changed = {**error, "message": text}
    found = {**body, "error": changed} if isinstance(wrapped, dict) else changed
    return json_text.dumps(found).encode()


class ModelRelay:
    """The relay of model calls from machines. See the module docstring.

    ``config`` returns the current provider options; ``pins`` returns the
    extra body fields of an OpenRouter call (the session and the upstream
    route of ``service.openrouter_pins``).
    """

    def __init__(  # noqa: PLR0913 - the services of the providers component
        self,
        *,
        checks: Checks,
        meter: Meter,
        keys: KeySource,
        client: httpx2.AsyncClient,
        config: Callable[[], ProvidersConfig],
        catalogue: ModelCatalogue,
        caches: CacheTable,
        allowed: Callable[[str], tuple[str, ...]],
        pins: Callable[[str, str, str], Mapping[str, Any]],
        decisions: Callable[[], Sequence[DecisionModel]],
    ) -> None:
        self._checks = checks
        self._meter = meter
        self._keys = keys
        self._client = client
        self._config = config
        self._catalogue = catalogue
        self._caches = caches
        self._allowed = allowed
        self._pins = pins
        self._decisions = decisions
        self.effort_cap: Callable[[str, str], Awaitable[str | None]] | None = None
        # What the agent can use of the tools of the provider. Without it: nothing.
        self.provider_access: Callable[[str], Awaitable[ProviderAccess]] | None = None
        # Called for each call to a capped model: the agent, the model key and
        # the cause of the refusal, or None when the cap permits the call.
        self.on_effort_checked: Callable[[str, str, str | None], None] | None = None
        # Called before the agent gets a 402 for a budget of hagent: the agent,
        # the payer of the budget and the amount of the call in pico-USD.
        self.on_budget_refused: Callable[[str, str, int], None] | None = None

    # ------------------------------------------------------------ models

    def models(self, kind: str) -> list[str]:
        """The model keys of the catalogue that the harness ``kind`` allows,
        for providers with a key. No model that the relay always refuses."""
        allowed = self._allowed(kind)
        keys: list[str] = []
        for entry in self._catalogue.entries():
            if self._key(entry.provider) is None or searches_web(
                f"{entry.provider}/{entry.model}"
            ):
                continue
            if model_allowed(allowed, entry.provider, entry.model):
                keys.append(f"{entry.provider}/{entry.model}")
        return keys

    def allowed_keys(self, kind: str, saved: str | None = None) -> list[str]:
        """The ordered offers of /self. Keep even a literal outside the catalogue."""
        allowed = self._allowed(kind)
        keys: dict[str, None] = {}
        if saved:
            provider, _, model = saved.partition("/")
            if model_allowed(allowed, provider, model):
                keys[saved] = None
        keys.update(dict.fromkeys(first_offers(allowed)))
        for item in self._catalogue.entries():
            if model_allowed(allowed, item.provider, item.model):
                keys[f"{item.provider}/{item.model}"] = None
        return list(keys)

    def call_problem(self, key: str, agent_id: str) -> str | None:
        """The relay checks, including the reserve for a missing price."""
        if problem := self.model_problem(key, agent_id):
            return problem
        provider, _, model = key.partition("/")
        spec = CallSpec(agent_id, provider, "chat", model, provider)
        try:
            self._meter.estimate(spec, TokenUsage(input_tokens=1))
        except PriceUnknownError:
            return f"no price is known for {key}"
        return None

    def listing(self, kind: str, key: str) -> dict[str, Any]:
        """The facts that help a program to order a list of models: the operator named
        the model in the setting, its release date, and if it is retired."""
        provider, _, model = key.partition("/")
        return {
            "named": key in self._allowed(kind),
            "released": self._catalogue.released(provider, model),
            "retired": self._catalogue.retired(provider, model),
        }

    def price(self, key: str) -> dict[str, float] | None:
        """The price of the model ``key`` in USD for one million tokens, or ``None``
        for an unknown one. Some models cost more above a size of the input. Then it
        is the highest price, so that a program can hold a limit with it."""
        provider, _, model = key.partition("/")
        try:
            rates = self._meter.prices.highest(provider, model)
        except PriceUnknownError:
            return None
        return None if rates is None else _price_row(rates)

    def price_tiers(self, key: str) -> list[dict[str, float]] | None:
        """The prices of the model ``key`` by the size of the input. Each one applies to
        all tokens of a call with at least ``min_input_tokens``. The first one is the
        normal price. ``None`` for an unknown price."""
        provider, _, model = key.partition("/")
        try:
            tiers = self._meter.prices.tiers(provider, model)
        except PriceUnknownError:
            return None
        if tiers is None:
            return None
        return [
            {"min_input_tokens": t.min_input_tokens, **_price_row(t)} for t in tiers
        ]

    def context_window(self, key: str) -> int | None:
        """The most tokens that a call of the model ``key`` can have, or ``None`` when
        the catalogue does not know it."""
        provider, _, model = key.partition("/")
        return self._catalogue.context_window(provider, model)

    def model_problem(self, key: str, agent_id: str) -> str | None:
        """Why the agent cannot call the model ``key`` (``provider/model``)
        now, or None when it can. The key, provider and model checks of
        ``prepare``; ``send`` also refuses a model with no price."""
        provider, sep, model = key.partition("/")
        if not sep or not model or provider not in PROVIDERS:
            return f"{key!r} is not a provider/model key"
        if self._key(provider) is None:
            return f"the provider {provider} is not set up in this installation"
        try:
            self._checks.check_allowed(provider, model, agent_id)
        except (ModelUnknownError, ModelNotAllowedError) as err:
            return str(err)
        return SEARCHES_TEXT if searches_web(key) else None

    def _decision_models(self) -> list[str]:
        """The models that the path of the decisions serves."""
        providers = FAMILY_PROVIDERS["openai_decisions"]
        return [m.model for m in self._decisions() if m.provider in providers]

    def _check_decides(self, model: str | None, agent_id: str) -> None:
        """Raise ``RelayRefusal`` for a model that is not a decision model of the
        path. The text names the ones that the agent can call."""
        models = self._decision_models()
        if model is None or model.removeprefix("openai/") in models:
            return
        works = []
        for name in models if self._key("openai") else ():
            with contextlib.suppress(ModelUnknownError, ModelNotAllowedError):
                self._checks.check_allowed("openai", name, agent_id, decision=True)
                works.append(f"openai/{name}")
        cause = f"{model} does not answer decision calls on this path"
        if model.startswith("openrouter/"):
            cause += " (it serves no decision model of OpenRouter)"
        names = ", ".join(works) or "none in this installation"
        raise RelayRefusal("model_not_allowed", f"{cause}. Models that work: {names}")

    def models_reply(self, kind: str) -> dict[str, Any]:
        """The OpenAI model list (``GET /v1/models``). The field ``decisions`` is
        not of OpenAI: true for a model that can take a decision call."""
        allowed, found = self._allowed(kind), self._decision_models()
        decide = [
            f"openai/{model}"
            for model in (found if self._key("openai") else ())
            if model_allowed(allowed, "openai", model)
        ]
        return {
            "object": "list",
            "data": [
                {
                    "id": key,
                    "object": "model",
                    "created": 0,
                    "owned_by": key.split("/", 1)[0],
                    "decisions": key in decide,
                }
                # An option can add a decision model that no catalogue has.
                for key in dict.fromkeys([*self.models(kind), *decide])
            ],
        }

    # -------------------------------------------------- prepare and send

    async def prepare(
        self,
        family: Family,
        agent_id: str,
        body: ModelBody,
        headers: Mapping[str, str],
    ) -> PreparedCall:
        """Check one call and write its bytes for the provider. Raise
        ``RelayRefusal``. The caller can drop ``body`` after this.

        A call with no output limit gets the one that the app reserves
        (``output_limits``). It is the highest one that fits the budgets.

        The bytes have the longest cache lifetime that fits the rest of the
        budgets. Else a call with marks could never run: its reservation can be
        larger than the budget of a whole day, also when the call fits with no
        cache (TASK-210.37)."""
        fields = body.fields
        decision = family == "openai_decisions"
        if decision:
            self._check_decides(fields.model, agent_id)
        target = self._target(family, fields.model)
        key = self._key(target.provider)
        if key is None:
            msg = f"the provider {target.provider} is not set up in this installation"
            raise RelayRefusal("model_not_allowed", msg)
        try:
            self._checks.check_allowed(
                target.provider, target.model, agent_id, decision=decision
            )
        except (ModelUnknownError, ModelNotAllowedError) as err:
            raise RelayRefusal("model_not_allowed", str(err)) from None
        await self._check_effort(family, agent_id, target, fields)
        if target.provider == "openrouter" and fields.fallbacks:
            msg = (
                f"the channel does not pass the OpenRouter fields"
                f" {', '.join(fields.fallbacks)}: name one allowed model"
            )
            raise RelayRefusal("model_not_allowed", msg)
        form = f"{target.provider}/{family}"
        await self._check_findings(agent_id, form, target.model, fields.findings)
        spec = CallSpec(
            agent_id,
            target.provider,
            "decision" if decision else "chat",
            target.model,
            DECISIONS if decision else target.provider,
            purpose="machine",
        )
        changes = self._changes(family, agent_id, target, fields)
        written = await self._write(spec, body, target, changes)
        size = len(written.data)
        request = self._client.build_request(
            "POST",
            self._base(target.provider) + FAMILY_PATHS[family],
            content=_Parts(written.data),
            # With this header, httpx2 sends no chunked encoding.
            headers={
                **self._headers(
                    family, key, headers, mcp=_has(fields.findings, form, "mcp")
                ),
                "content-length": str(size),
            },
            timeout=self._timeout(stream=fields.stream),
        )
        return PreparedCall(
            family,
            written.spec,
            written.estimate,
            request,
            fields.stream,
            size,
            self._with_cache(spec, fields, None),
            written.least,
            changes.usage and not fields.wants_usage,
        )

    async def _check_findings(
        self, agent_id: str, form: str, model: str, findings: Sequence[Finding]
    ) -> None:
        """Raise ``RelayRefusal`` for a field, a tool or media that the definition of
        the agent does not permit."""
        if not findings:
            return
        access = ProviderAccess()
        if self.provider_access is not None:
            access = await self.provider_access(agent_id)
        if cause := problem(findings, form, model, access):
            raise RelayRefusal("request_not_allowed", cause)

    async def _write(
        self, spec: CallSpec, body: ModelBody, target: _Target, changes: Changes
    ) -> _Written:
        """Write the bytes with the cache lifetime and the output limit that fit the
        budgets. The limit goes down before the lifetime."""
        fields = body.fields
        decision = changes.family == "openai_decisions"
        plain = self._with_cache(spec, fields, None)
        spec = self._with_cache(spec, fields, fields.cache_mark)
        shorter: list[CacheMark | None] = []
        if spec.cache != plain.cache:
            shorter = ["5m", None] if fields.cache_mark == "1h" else [None]
        # The field for the output limit that the app sets, or ``None``.
        added = None
        if not decision and changes.family is not None and fields.output_limit is None:
            added = _LIMIT_FIELDS[target.provider, changes.family]
            changes = _with_limit(changes, added, self._limits(target, fields, 0)[0])
        # The provider does not charge the output of a decision.
        choices = 0 if decision else fields.choices
        searches = fields.searches
        while True:
            content = await body.write(changes, keep=bool(shorter or added))
            asked = self._input_tokens(target, content)
            limits = [fields.output_limit or 0]
            if added is not None:
                limits = self._limits(target, fields, asked)
            limit, fits = limits[-1], True
            if shorter or len(limits) > 1:
                limit, fits = await self._choose(spec, asked, limits, choices, searches)
            if fits or not shorter:
                break
            del content  # one large buffer at a time
            mark = shorter.pop(0)
            spec = self._with_cache(spec, fields, mark)
            changes = changes._replace(marks=mark)
        if added is not None and changes.force[added] != limit:
            del content
            content = await body.write(_with_limit(changes, added, limit))
            asked = self._input_tokens(target, content)
        return _Written(
            content.data,
            spec,
            _expected(asked, limit * choices, searches),
            _expected(asked, limits[-1] * choices, searches),
        )

    def _limits(self, target: _Target, fields: Fields, asked: int) -> list[int]:
        """The output limits to try for a call that has none. ``asked`` is the count
        of its input tokens."""
        window = self._catalogue.context_window(target.provider, target.model)
        most = most_output(self._catalogue, target.provider, target.model)
        if most is not None and fields.thinking >= most:
            msg = (
                f"the thinking budget of {fields.thinking} tokens leaves no room for an"
                f" answer: {target.provider}/{target.model} makes at most {most} output"
                " tokens, and the thinking counts. Lower the thinking budget"
            )
            raise RelayRefusal("bad_request", msg)
        return output_limits(
            self._config().chat_max_output_tokens,
            most=most,
            room=window - asked if window else None,
            thinking=fields.thinking,
        )

    async def _choose(
        self,
        spec: CallSpec,
        asked: int,
        limits: list[int],
        choices: int,
        searches: int,
    ) -> tuple[int, bool]:
        """The first of ``limits`` that fits the budgets, else the last one. A limit
        above the last one leaves room for the same output again, so that one call
        does not stop the other calls of the agent."""
        *higher, least = limits
        for limit in higher:
            twice = _expected(asked, 2 * limit * choices, searches)
            if await self._fits(spec, twice):
                return limit, True
        usage = _expected(asked, least * choices, searches)
        return least, await self._fits(spec, usage)

    async def _check_effort(
        self, family: Family, agent_id: str, target: _Target, fields: Fields
    ) -> None:
        """Raise ``RelayRefusal`` for a call that the effort cap of the model does
        not permit."""
        if self.effort_cap is None:
            return
        provider, model = target.provider, target.model
        key = f"{provider}/{model}"
        cap = await self.effort_cap(agent_id, key)
        if not cap:
            return
        cap = real_cap(self._catalogue, provider, model, cap)
        # The Decisions API has no field for the effort, so no request names one.
        # The check still refuses each field that hagent does not know.
        decision = family == "openai_decisions"
        cause = refusal(
            fields.effort,
            f"{provider}/{family}",
            cap,
            reasons=not decision and has_effort(self._catalogue, provider, model),
        )
        if cause is not None:
            cause = f"{key} needs explicit effort at or below {cap}: {cause}"
        # A good decision call tells nothing about the effort of the other calls.
        if self.on_effort_checked is not None and (cause or not decision):
            self.on_effort_checked(agent_id, key, cause)
        if cause is not None:
            raise RelayRefusal("model_not_allowed", cause)

    def _with_cache(
        self, spec: CallSpec, fields: Fields, mark: CacheMark | None
    ) -> CallSpec:
        cache = self._caches.of_request(
            spec.provider, spec.model, mark=mark, named=fields.cache_lifetime
        )
        return replace(spec, cache=cache)

    async def _fits(self, spec: CallSpec, estimate: TokenUsage) -> bool:
        token = current_operator.set(None)  # as in ``send``
        try:
            return await self._meter.fits(spec, estimate)
        finally:
            current_operator.reset(token)

    async def send(self, prepared: PreparedCall, writer: ChannelWriter) -> None:
        """Send a prepared call. Raise ``RelayRefusal`` before any byte goes
        to the provider. After that, each error goes to ``writer`` in the
        shape of the family."""
        spec = prepared.spec
        # No operator turn: the app cannot tell from inside the machine if
        # a call serves the operator (design-machine section 5.1).
        token = current_operator.set(None)
        needed = 0
        try:
            # Another call can take the rest after ``prepare``. The next try of
            # the agent can then have a shorter lifetime and a lower output limit,
            # so the refusal must not stop the agent for the price of this one.
            needed, _priced = self._meter.estimate(prepared.plain, prepared.least)
            async with self._meter.call(
                spec, prepared.estimate, needed_pusd=needed
            ) as call:
                await self._send(prepared, call, writer)
        except BudgetExceededError as err:
            if self.on_budget_refused is not None and spec.agent_id and err.payer:
                self.on_budget_refused(spec.agent_id, err.payer, needed)
            text = _budget_text(spec.agent_id, err)
            # Not for a budget that it shares: the flag would tell its size.
            never = err.never and err.payer == spec.agent_id
            raise RelayRefusal("budget_spent", text, never=never) from None
        except PriceUnknownError:
            msg = f"no price is known for {spec.provider}/{spec.model}"
            raise RelayRefusal("model_not_allowed", msg) from None
        except MaintenanceError as err:
            raise RelayRefusal(err.code, str(err)) from None
        except ProviderHTTPError:
            pass  # the reply went to the agent; the meter has the record
        finally:
            current_operator.reset(token)

    def _target(self, family: Family, model: str | None) -> _Target:
        if model is None:
            raise RelayRefusal("bad_request", "the request has no model")
        providers = FAMILY_PROVIDERS[family]
        head, sep, rest = model.partition("/")
        if sep and head in providers and rest:
            return _Target(head, rest)
        if sep and head in PROVIDERS:
            msg = f"the provider {head} does not serve this API; use its own path"
            raise RelayRefusal("model_not_allowed", msg)
        return _Target(providers[0], model)

    def _key(self, provider: str) -> str | None:
        if provider not in PROVIDERS:
            return None
        secret = self._keys.key(provider)
        return secret.reveal() if secret else None

    def _base(self, provider: str) -> str:
        return self._config().base_url(cast("Provider", provider))

    def _changes(
        self, family: Family, agent_id: str, target: _Target, fields: Fields
    ) -> Changes:
        force: dict[str, Any] = {}
        default: dict[str, Any] = {}
        if target.provider == "openrouter" and family != "anthropic_messages":
            for name, value in self._pins(
                target.provider, agent_id, target.model
            ).items():
                # The session is the app's; an upstream route of the agent wins.
                (force if name == "session_id" else default)[name] = value
        if target.provider == "openai" and family != "openai_decisions":
            # Else the tier of the project counts, and it can have another price.
            force["service_tier"] = "default"
        # OpenAI sends the usage of a chat stream only on request. OpenRouter
        # always sends it.
        usage = (
            family == "openai_chat" and target.provider == "openai" and fields.stream
        )
        return Changes(
            target.model,
            force,
            default,
            family=family,
            usage=usage,
            searches=_has(fields.findings, f"{target.provider}/{family}", "web_search"),
        )

    def _headers(
        self,
        family: Family,
        key: str,
        incoming: Mapping[str, str],
        *,
        mcp: bool,
    ) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if family == "anthropic_messages":
            headers["x-api-key"] = key
            headers["anthropic-version"] = ANTHROPIC_VERSION
            if version := incoming.get("anthropic-version"):
                headers["anthropic-version"] = version
            betas = [b.strip() for b in incoming.get("anthropic-beta", "").split(",")]
            known = ANTHROPIC_BETAS | MCP_BETAS if mcp else ANTHROPIC_BETAS
            if passed := [b for b in betas if b in known]:
                headers["anthropic-beta"] = ",".join(passed)
        else:
            headers["authorization"] = f"Bearer {key}"
        return headers

    def _timeout(self, *, stream: bool) -> httpx2.Timeout:
        """The time limits of a call. An unstreamed call sends nothing until its
        end, so its limit is the one of the whole request."""
        config = self._config()
        read = config.chat_request_timeout_seconds
        if stream:
            read = min(read, config.chat_read_timeout_seconds)
        return httpx2.Timeout(read, connect=CONNECT_SECONDS)

    def _input_tokens(self, target: _Target, content: Content) -> int:
        """The input of the reservation (design section 17): the whole request
        with a cold cache. The size of JSON in ASCII counts the request text.
        Recognized media has a separate token estimate."""
        chars = content.ascii_size - content.media.chars
        input_tokens = chars // CHARS_PER_TOKEN + 1 + content.media.tokens
        window = self._catalogue.context_window(target.provider, target.model)
        if window is not None and window > 0:
            input_tokens = min(window, input_tokens)
        return input_tokens

    async def _send(
        self, prepared: PreparedCall, call: MeteredCall, writer: ChannelWriter
    ) -> None:
        """One call to the provider. Raise ``ProviderHTTPError`` after the agent has
        its answer."""
        family = prepared.family
        try:
            await self._exchange(prepared, call, writer)
        except httpx2.HTTPError as err:
            # ``_stream`` handles an error in an open stream, so the agent has
            # nothing yet.
            name = type(err).__name__
            message = f"the connection to the provider failed: {name}"
            body = family_error(family, "upstream_error", message)
            await writer.json(502, body, NO_RETRY)
            sent = not isinstance(err, _UNSENT)
            raise ProviderHTTPError(message, sent=sent) from None

    async def _exchange(
        self, prepared: PreparedCall, call: MeteredCall, writer: ChannelWriter
    ) -> None:
        family = prepared.family
        response, raw, seen, gave_up = await self._answer(prepared, call, writer)
        try:
            out_headers = {
                k: v for k in PASS_HEADERS if (v := response.headers.get(k)) is not None
            }
            if gave_up:
                # The relay made the retries. An SDK that retries on top of them
                # multiplies the requests and the waits.
                out_headers.update(NO_RETRY)
            if response.status_code >= _HTTP_ERROR:
                status = response.status_code
                await self._error(family, status, raw, out_headers, writer)
            # Until the usage is known: the provider does the work, also when the
            # program is away before the answer starts.
            call.usage_unknown()
            if prepared.stream and "text/event-stream" in response.headers.get(
                "content-type", ""
            ):
                hidden = _UsageFilter() if prepared.hide_usage else None
                await self._stream(
                    family, response, out_headers, seen, writer, call, hidden
                )
                self._complete(call, seen)
                if seen.error is not None:
                    text = redact(json_text.dumps(dict(seen.error)), self._keys)
                    raise UpstreamError(
                        _stream_status(seen.error), text[:500], in_stream=True
                    )
            else:
                call.stream = {"streamed": False}
                data, fields = await writer.read(response.aiter_bytes())
                seen.read(family, fields, fields.get("web_searches", 0))
                self._complete(call, seen)
                await writer.raw(response.status_code, data, out_headers)
        finally:
            await response.aclose()

    async def _answer(
        self, prepared: PreparedCall, call: MeteredCall, writer: ChannelWriter
    ) -> tuple[httpx2.Response, bytes, _Seen, bool]:
        """Send the request, and send it again while the reply is an in-flight 402
        (module docstring). Return the last reply, the body of an error reply,
        the statistics of the last attempt, and whether the retries of an
        in-flight 402 ended. The caller closes the reply."""
        policy = RetryPolicy()
        spec = prepared.spec
        limit = min(IN_FLIGHT_WAIT_SECONDS, self._config().chat_request_timeout_seconds)
        attempt, waited = 1, 0.0
        while True:
            seen = _Seen()  # its clock starts with the attempt
            response = await self._client.send(prepared.request, stream=True)
            if response.status_code < _HTTP_ERROR:
                return response, b"", seen, False
            # The provider bills nothing for a refusal: also a cut from here to
            # the next request costs nothing.
            call.idle = refusal_status(response.status_code)
            try:
                raw = await _error_body(response)
                refused = _in_flight_reply(response, raw)
            except BaseException:
                await response.aclose()
                raise
            if refused is None:
                return response, raw, seen, False
            # The balance is near its end: the credit watcher reads it soon.
            if attempt == 1 and self._meter.on_payment_required is not None:
                self._meter.on_payment_required(spec.provider)
            delay = policy.in_flight_delay(attempt, refused)
            asked = retry_after(refused)
            left = limit - waited
            # The total wait can cut the random part on top of a ``Retry-After``.
            # It never cuts a backoff: a shorter one is a retry too soon.
            needed = delay if asked is None else asked
            if delay is not None and left > 0 and needed is not None and needed <= left:
                delay = min(delay, left)
                _LOG.warning(
                    "model call of agent %s got HTTP 402 %s (attempt %d), retry in"
                    " %.1f s",
                    spec.agent_id,
                    IN_FLIGHT_REASON,
                    attempt,
                    delay,
                )
                await response.aclose()
                completed, elapsed = await self._pause(delay, writer)
                waited += elapsed
                if completed:
                    call.idle = False  # the next request goes out now
                    attempt += 1
                    continue
            _LOG.warning(
                "model call of agent %s got HTTP 402 %s, no more retries after"
                " attempt %d and %.0f s of waiting",
                spec.agent_id,
                IN_FLIGHT_REASON,
                attempt,
                waited,
            )
            return response, _given_up(refused, attempt, waited), seen, True

    async def _pause(self, seconds: float, writer: ChannelWriter) -> tuple[bool, float]:
        """Wait ``seconds``. The wait ends early when the program is away or the
        maintenance mode started: then no request goes out again. Return whether
        the wait ran to its end, and the seconds that it waited."""
        left = seconds
        while not (writer.closed() or self._meter.gate.closed):
            if left <= 0:
                return True, seconds
            step = min(left, _PAUSE_STEP_SECONDS)
            await _sleep(step)
            left -= step
        return False, seconds - left

    async def _error(
        self,
        family: Family,
        status: int,
        raw: bytes,
        headers: dict[str, str],
        writer: ChannelWriter,
    ) -> None:
        upstream = status
        text = redact(raw.decode("utf-8", "replace"), self._keys)
        if status in _AUTH_STATUSES:
            # The body can hold a part of the key (for example "sk-...abcd").
            message = (
                f"the provider refused the key or the access of the app (HTTP {status})"
            )
            body: Any = family_error(family, "upstream_error", message)
            status = 502
            headers.pop("content-type", None)
            headers.update(NO_RETRY)
        else:
            try:
                body = text_codes(json.loads(text))
            except ValueError:
                message = f"the provider returned HTTP {status}"
                body = family_error(family, "upstream_error", message)
        await writer.json(status, body, headers)
        raise UpstreamError(upstream, text[:500])

    async def _stream(  # noqa: PLR0913, PLR0917 - one stream and its parts
        self,
        family: Family,
        response: httpx2.Response,
        headers: dict[str, str],
        seen: _Seen,
        writer: ChannelWriter,
        call: MeteredCall,
        hidden: _UsageFilter | None,
    ) -> None:
        parser = _SSE()
        try:
            await writer.start_stream(response.status_code, headers)
            async for data in response.aiter_bytes():
                for event in parser.feed(data):
                    seen.event(family, event)
                if hidden is not None:
                    data = hidden.feed(data)  # noqa: PLW2901 - the part to pass
                if data:
                    await writer.write(data)
            if hidden is not None and (rest := hidden.rest()):
                await writer.write(rest)
        except httpx2.HTTPError as err:
            call.usage_unknown()
            message = redact(
                f"the provider stream failed: {type(err).__name__}", self._keys
            )
            with contextlib.suppress(ConnectionError):
                await writer.write(stream_error(family, "upstream_error", message))
        except ConnectionError:
            # The agent closed the stream; the provider bills what it made.
            call.usage_unknown()
        finally:
            # The statistics give the estimate of a stream with no usage
            # (meter module docstring).
            call.stream = seen.stats()

    @staticmethod
    def _complete(call: MeteredCall, seen: _Seen) -> None:
        call.upstream = seen.upstream
        if seen.usage is None or seen.partial:
            if seen.usage is not None:
                # The start event of an Anthropic stream has the real input, with
                # its cache reads and writes. Only the output is an estimate.
                call.estimate = replace(seen.usage, output_tokens=0)
            call.usage_unknown()
            return
        call.complete(seen.usage, seen.cost)
