"""Cache breakpoints for a turn with collapsed tool results (task-48).

Terms:

- **Breakpoint**: a ``cache_control`` mark on a content block of an
  Anthropic request (through OpenRouter). The provider writes a cache entry
  for the prefix up to each breakpoint. A later request reads an entry only
  when its own prefix up to a breakpoint (or a few blocks before it) is
  byte-identical.
- **Moving breakpoint**: the breakpoint for the conversation, which moves
  with each request of a turn.

Pydantic AI puts the moving breakpoint on the last message of the request
(``openrouter_cache_messages``). In a turn with the early collapse of tool
results, that message is the newest tool result in full. (The removed
harnesses set ``collapse_keep``. No code sets it since TASK-255.4.) The next
request carries the compact form of that result, so no cache entry matches it,
and each request writes the whole turn again.

So, while ``collapse_keep`` holds the keep count of the turn,
``OpenRouterChatModel`` does not use ``openrouter_cache_messages`` for the
end of the request. It puts the moving breakpoint on the last user or tool
message before the assistant message that called the oldest result that is
still in full. That message is already in its final form: the next request
sends the same bytes up to it, and reads the entry back. The newest results
and the newest assistant message go uncached, once each.

The breakpoints after the tool definitions and after the instructions, and
the ``CachePoint`` after the history entries, stay as they are. A request
without tool results, or a route without trailing breakpoints (Gemini),
keeps the Pydantic AI placement.

A step with many blocks (a wide parallel batch) also keeps the breakpoint
of the previous request, because Bedrock looks back only about 20 blocks
from a breakpoint for an earlier cache entry.

The override uses private parts of Pydantic AI: the ``OpenRouterModel``
methods ``_map_messages``, ``_add_cache_control_to_message`` and
``_limit_cache_points``, and ``LOOKBACK_SAFE_BLOCKS``.
``components/hagentd/pyproject.toml`` pins the Pydantic AI minor version, and
``tests/test_providers_cache.py`` checks the request body.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import Any, cast

from openai import AsyncStream
from openai.types import chat
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models._prompt_cache import LOOKBACK_SAFE_BLOCKS
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModelSettings, OpenAIStreamedResponse
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from hagent_app.providers.errors import attach_request_id, request_id_of

__all__ = [
    "OpenRouterChatModel",
    "collapse_keep",
    "collapse_unverified",
    "moving_breakpoint",
    "previous_breakpoint",
]

# The keep count of the running turn when it collapses tool results, else
# None. The turn runner sets it around the agent run.
collapse_keep: ContextVar[int | None] = ContextVar("hagent_collapse_keep", default=None)


def collapse_unverified(model: Model) -> str | None:
    """Why the early collapse is not verified for the requests of ``model``.

    ``None`` when it is verified: the Anthropic form through
    ``OpenRouterChatModel``, the OpenAI retention form (no cache-write
    charge), implicit caching without breakpoints, and test models.

    - The ``openai_ttl`` form (OpenAI GPT-5.6 and later, direct or through
      OpenRouter) caches at implicit and explicit breakpoints. No live turn
      has shown yet that a collapsed turn reads its prefix back there.
    - An OpenRouter route with breakpoints but without trailing breakpoints
      (Gemini) keeps the Pydantic AI placement, so its moving breakpoint is
      on the newest full result.
    - The direct Anthropic provider (``AnthropicModel``, TASK-195) caches
      the messages with automatic caching: the moving breakpoint is on the
      last block, the newest full result. No model moves it.
    """
    form = getattr(model, "cache_form", None)
    inner = model
    while isinstance(inner, WrapperModel):
        form = form or getattr(inner, "cache_form", None)
        inner = inner.wrapped
    profile = inner.profile
    if form == "openai_ttl" or profile.get(
        "openai_supports_prompt_cache_breakpoints", False
    ):
        return (
            "the openai_ttl prompt cache form (implicit and explicit "
            "breakpoints) is not verified with collapsed tool results"
        )
    if isinstance(inner, AnthropicModel):
        return (
            "the direct Anthropic provider keeps the moving cache breakpoint "
            "on the newest full result"
        )
    if (
        isinstance(inner, OpenRouterModel)
        and profile.get("openrouter_supports_cache_control", False)
        and not profile.get("openrouter_supports_trailing_cache_control", True)
    ):
        return (
            "this OpenRouter route keeps the Pydantic AI cache breakpoint "
            "on the newest full result"
        )
    return None


def moving_breakpoint(messages: Sequence[Mapping[str, Any]], keep: int) -> int | None:
    """The index of the wire message for the moving breakpoint, or ``None``.

    ``messages`` are the mapped chat messages. The results of the newest
    step and the newest ``keep`` results are still in full. The breakpoint
    goes on the last user or tool message before the assistant message that
    called the oldest of them.
    """
    roles = [
        None if "configuration_update" in message else message.get("role")
        for message in messages
    ]
    tools = [i for i, role in enumerate(roles) if role == "tool"]
    assistants = [i for i, role in enumerate(roles) if role == "assistant"]
    if not tools or not assistants:
        return None
    newest = sum(1 for i in tools if i > assistants[-1])
    count = min(len(tools), max(keep, newest))
    if count == 0:
        return None
    first_full = tools[-count]
    caller = max((i for i in assistants if i < first_full), default=None)
    if caller is None:
        return None
    return max(
        (i for i in range(caller) if roles[i] in ("user", "tool")),
        default=None,
    )


def previous_breakpoint(messages: Sequence[Mapping[str, Any]], keep: int) -> int | None:
    """The moving breakpoint of the previous request of the turn.

    The previous request ended before the newest assistant message. With no
    tool result in it, its breakpoint was on its last message.
    """
    roles = [message.get("role") for message in messages]
    last = max((i for i, role in enumerate(roles) if role == "assistant"), default=None)
    if last is None or last == 0:
        return None
    earlier = moving_breakpoint(messages[:last], keep)
    return earlier if earlier is not None else last - 1


def _blocks(message: Mapping[str, Any]) -> int:
    content = message.get("content")
    count = len(content) if isinstance(content, list) else int(bool(content))
    return count + len(message.get("tool_calls") or ())


class OpenRouterChatModel(OpenRouterModel):
    """``OpenRouterModel`` with the moving breakpoint for collapsed turns.

    It also attaches the provider request ID (TASK-91) to an error in the
    first chunk of a stream. Pydantic AI reads that chunk while it opens
    the stream, so ``MeteredModel`` gets no stream to read the ID from.
    """

    async def _process_streamed_response(
        self,
        response: AsyncStream[chat.ChatCompletionChunk],
        model_request_parameters: ModelRequestParameters,
        model_settings: OpenAIChatModelSettings | None = None,
    ) -> OpenAIStreamedResponse:
        try:
            return await super()._process_streamed_response(
                response, model_request_parameters, model_settings
            )
        except Exception as err:
            headers = getattr(getattr(response, "response", None), "headers", None)
            attach_request_id(err, request_id_of(headers))
            raise

    async def _map_messages(
        self,
        messages: Sequence[ModelMessage],
        model_request_parameters: ModelRequestParameters,
        *,
        model_settings: ModelSettings | None = None,
    ) -> list[chat.ChatCompletionMessageParam]:
        keep = collapse_keep.get()
        settings = cast(dict[str, Any], dict(model_settings or {}))
        ttl = settings.get("openrouter_cache_messages")
        profile = self._resolved_profile
        if (
            keep is None
            or not ttl
            or not profile.get("openrouter_supports_cache_control", False)
            or not profile.get("openrouter_supports_trailing_cache_control", True)
        ):
            return await super()._map_messages(
                messages, model_request_parameters, model_settings=model_settings
            )
        without = {
            k: v for k, v in settings.items() if k != "openrouter_cache_messages"
        }
        mapped = await super()._map_messages(
            messages,
            model_request_parameters,
            model_settings=cast(ModelSettings, without),
        )
        target = moving_breakpoint(cast(list[Mapping[str, Any]], mapped), keep)
        if target is None:
            # No tool result yet: the Pydantic AI placement fits.
            return await super()._map_messages(
                messages, model_request_parameters, model_settings=model_settings
            )
        self._add_cache_control_to_message(mapped[target], ttl)
        previous = previous_breakpoint(cast(list[Mapping[str, Any]], mapped), keep)
        if previous is not None and previous < target:
            between = sum(_blocks(m) for m in mapped[previous + 1 : target + 1])
            if between >= LOOKBACK_SAFE_BLOCKS:
                # Bedrock looks back only about 20 blocks from a breakpoint
                # for an earlier entry, so a wide step keeps the breakpoint
                # of the previous request too (as Pydantic AI does).
                self._add_cache_control_to_message(mapped[previous], ttl)
        self._limit_cache_points(
            mapped,
            has_tool_cache_point=bool(
                settings.get("openrouter_cache_tool_definitions")
                and model_request_parameters.declared_tool_defs
                and profile.get("openrouter_supports_tool_cache", False)
            ),
        )
        return mapped
