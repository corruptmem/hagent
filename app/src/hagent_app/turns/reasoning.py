"""Carried reasoning: the encrypted reasoning of earlier turns (task-60).

Terms:

- **Encrypted reasoning**: the reasoning of an OpenAI reasoning model in an
  opaque form. The Responses API returns it as the ``encrypted_content`` of
  a reasoning item. Pydantic AI keeps it in ``ThinkingPart.signature``.
- **Replay**: the final model response of an earlier turn, sent again in
  the prompt of a later turn, directly after the turn entry of that turn.
- **Reasoning context**: the ``reasoning.context`` request field. With
  ``all_turns`` (the default of GPT-5.6 and later, and the value that
  Pydantic AI sends to models that support it), the model renders
  compatible reasoning items of earlier turns. Older models use only the
  reasoning of the current turn, so a replay gives them nothing.

The runtime keeps the replay of a turn only when all of these are true
(``capture``):

- the turn ended with the status ``ok``, as a main turn (no dry run, no
  fork);
- the chat model supports encrypted reasoning and the reasoning context
  (``supports_replay``);
- the final response holds a signed ``ThinkingPart`` and a ``TextPart``,
  and no tool call. The Responses API refuses a reasoning item without the
  item that followed it, so the response goes back whole.

``history_messages`` builds the history part of the prompt. Without a
replay that matches the current model, the prompt is the same as before
task-60: one user message with one text part for each entry. With
replays, each replay follows its entry as an assistant message, and the
entries between two replays go into one user message. The prompt of the
next turn repeats these messages and adds to the end, so the provider
prompt cache still covers the earlier turns.

``refused_replay`` tells if a provider error can be a refusal of a
replay. The runner then runs the turn again without replays. When that
retry succeeds, it marks the epoch ``replays_off``
(``TurnHistory.turn_replays_off``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace

from pydantic_ai.exceptions import (
    ModelAuthenticationError,
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRateLimitError,
)
from pydantic_ai.messages import (
    BinaryContent,
    CachePoint,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.usage import RequestUsage

from hagent_app.agents.definition import ModelRef
from hagent_app.providers.errors import ProviderHTTPError

type PromptPart = str | BinaryContent | CachePoint


@dataclass(frozen=True, slots=True)
class Replay:
    """The stored final response of one turn, with its model."""

    provider: str
    model: str
    messages: str

    def to_json(self) -> str:
        """The text of the ``history_entries.reasoning`` column."""
        return json.dumps(
            {
                "provider": self.provider,
                "model": self.model,
                "messages": json.loads(self.messages),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, text: str | None) -> Replay | None:
        """Read the column. Return ``None`` for a missing or bad value."""
        if not text:
            return None
        try:
            data = json.loads(text)
            return cls(
                provider=str(data["provider"]),
                model=str(data["model"]),
                messages=json.dumps(
                    data["messages"], ensure_ascii=False, separators=(",", ":")
                ),
            )
        except ValueError, KeyError, TypeError:
            return None

    def matches(self, ref: ModelRef) -> bool:
        """True when ``ref`` names the provider and the model of the replay."""
        return self.provider == ref.provider and self.model == ref.model

    def load(self) -> list[ModelMessage]:
        """The stored messages."""
        return ModelMessagesTypeAdapter.validate_json(self.messages)


def supports_replay(model: Model) -> bool:
    """True when the provider model renders replayed encrypted reasoning.

    The Pydantic AI profile must support encrypted reasoning content and
    the reasoning context (``all_turns``). OpenRouter models never replay.
    """
    inner = model
    while isinstance(inner, WrapperModel):
        inner = inner.wrapped
    if isinstance(inner, OpenRouterModel):
        # An OpenRouter route of an OpenAI model has the same profile flags,
        # but its replay (reasoning details in chat completions) is not
        # verified. A refused replay would fail each later turn.
        return False
    profile = model.profile
    return bool(
        profile.get("openai_supports_encrypted_reasoning_content", False)
        and profile.get("openai_responses_supports_reasoning_context", False)
    )


def capture(
    messages: Sequence[ModelMessage], ref: ModelRef, model: Model
) -> Replay | None:
    """The replay of a finished turn, or ``None`` (see the module text)."""
    if not messages or not supports_replay(model):
        return None
    last = messages[-1]
    if not isinstance(last, ModelResponse):
        return None
    signed = any(
        isinstance(p, ThinkingPart) and p.signature and p.id for p in last.parts
    )
    texts = any(isinstance(p, TextPart) for p in last.parts)
    only = all(isinstance(p, ThinkingPart | TextPart) for p in last.parts)
    if not (signed and texts and only):
        return None
    # The usage belongs to the turn that made the response, not to a turn
    # that replays it. The response-level provider details (finish reason,
    # timestamp, cache diagnostics, input transformations) describe that
    # request only. The request mapping of a replay does not read them, so
    # they are not stored. The parts keep their own provider details.
    stored = replace(last, usage=RequestUsage(), provider_details=None)
    text = ModelMessagesTypeAdapter.dump_json([stored]).decode()
    return Replay(provider=ref.provider, model=ref.model, messages=text)


@dataclass(frozen=True, slots=True)
class HistoryPrompt:
    """The history part of a prompt.

    ``messages`` goes to Pydantic AI as the message history. It is empty
    without a replay. ``tail`` holds the entries after the last replay, as
    text parts of the user message of the turn. ``replays`` and
    ``replay_chars`` count the replays in ``messages`` and the characters
    of their stored JSON. ``entries`` counts the entries in ``messages``.
    """

    messages: tuple[ModelMessage, ...]
    tail: tuple[str, ...]
    replays: int = 0
    replay_chars: int = 0
    entries: int = 0


def history_messages(
    entries: Sequence[str],
    replays: Sequence[Replay | None],
    ref: ModelRef,
    model: Model,
    *,
    enabled: bool = True,
) -> HistoryPrompt:
    """Split the history into messages with replays and the tail.

    ``replays`` has one item for each entry. A replay counts only when it
    matches ``ref`` and the model supports replays. Else the history is
    the tail alone, as before task-60.
    """
    usable = enabled and supports_replay(model)
    messages: list[ModelMessage] = []
    pending: list[str] = []
    count = 0
    chars = 0
    for index, entry in enumerate(entries):
        pending.append(entry)
        item = replays[index] if index < len(replays) else None
        if not usable or item is None or not item.matches(ref):
            continue
        try:
            loaded = item.load()
        except ValueError:
            continue
        messages.append(ModelRequest(parts=[UserPromptPart(list(pending))]))
        messages.extend(loaded)
        pending = []
        count += 1
        chars += len(item.messages)
    return HistoryPrompt(
        tuple(messages), tuple(pending), count, chars, len(entries) - len(pending)
    )


def first_request_parts(
    history: HistoryPrompt, text: str, extra: Sequence[PromptPart] = ()
) -> str | list[PromptPart]:
    """The user prompt of the turn: the tail entries, the invocation, extras.

    A cache point follows the last entry. With replays and no tail, the
    cache point opens the user message: Pydantic AI moves a leading cache
    point to the message before it, which is the last replay.
    """
    if not history.tail and not history.messages and not extra:
        return text
    parts: list[PromptPart] = []
    if history.tail or history.messages:
        parts += [*history.tail, CachePoint()]
    parts.append(text)
    parts.extend(extra)
    return parts


# Client errors that a replay cannot cause: a key or permission error, a
# rate limit and a timeout.
_NOT_REPLAY_STATUS = frozenset({401, 403, 408, 429})
_CLIENT_ERROR = range(400, 500)


def refused_replay(err: BaseException) -> bool:
    """True when ``err`` can be a provider refusal of a replayed item.

    That is an HTTP client error (4xx) that is not a key, permission, quota,
    rate limit or timeout error. Examples: a reasoning item that the
    provider cannot verify (400), an item ID that it does not know (404),
    or a request that is too large (400 or 413).
    """
    if isinstance(err, ProviderHTTPError):
        status = err.status
    elif isinstance(err, ModelHTTPError):
        if isinstance(
            err,
            ModelRateLimitError | ModelQuotaExceededError | ModelAuthenticationError,
        ):
            return False
        status = err.status_code
    else:
        return False
    return (
        status is not None
        and status in _CLIENT_ERROR
        and (status not in _NOT_REPLAY_STATUS)
    )
