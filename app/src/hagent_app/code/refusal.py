"""Automatic recovery of a code turn from a provider refusal (TASK-90).

A provider can refuse a whole conversation, for example OpenAI with "This
request was blocked by our safety systems". The refusal then repeats at
each request of that conversation. ``RefusalRecovery`` handles it inside
the turn:

1. **Bisection.** A model request fails with a refusal (``is_refusal``).
   The capability sends probe requests with prefixes of the message history
   to the same model, with a small output limit, and finds the shortest
   refused prefix. A prefix ends only at a cut point: a request message
   after which each tool call of the prefix has its return. The full history
   is refused already, so the search needs ``ceil(log2(cuts))`` probes. At
   most two more probes find the trigger in the messages of the last step:
   first the request message alone, then all messages of the step.
2. **Removal.** The capability replaces the content of each trigger message
   with ``PLACEHOLDER`` in the message objects of the run. The retry, the
   snapshot of the turn and so each later turn hold the placeholder, not the
   content. A tool call keeps its ID and gets empty arguments, and a tool
   return keeps its ID, so each call and return pair stays valid. The
   capability records the removal (the repository event ``refusal_recovery``)
   and asks Pydantic AI for one more attempt on the same model
   (``RetryModelRequest``).
3. **Fallback.** When the retry is refused too, or the bisection finds no
   single trigger, ``falls_back`` tells ``WarmFallback`` (the Pydantic AI
   capability ``ModelFallback`` with a time limit) to send the request to
   the refusal fallback model. The runner adds it only when the agent has a
   refusal fallback model. Without it, the refusal ends the turn as before
   (TASK-88).
4. **Return.** The conversation stays on the refusal fallback model only
   while the prompt cache of that model is warm: the time since the last
   request to it is less than its cache lifetime (``cache_window``). After
   that time, the next request goes to the chat model again. When the chat
   model refuses again, the recovery runs again.

Terms:

- **Probe**: a request with a prefix of the history and ``PROBE_MAX_TOKENS``
  of output. It goes through the metered model of the turn with the meter
  purpose ``refusal_probe``, so the budgets of the agent and of the
  installation apply. A spent budget stops the recovery and ends the turn.
- **Refusal fallback model**: the model that gets a request that the
  model of the turn refuses. The term "fallback model" of the pipeline
  agents (``models.chat``) is a different thing.
- **Cache window**: the cache lifetime that the app uses for the requests
  of the refusal fallback model (``MeteredModel.cache``, from the lifetime
  table of ``providers/cache.py``). For an Anthropic model through
  OpenRouter it is the provider default of 5 minutes, or 1 hour when the
  setting ``default_cache_lifetime`` is ``1h``. A model with no known
  lifetime has the window ``UNKNOWN_CACHE_WINDOW`` (5 minutes).

Limits:

- The code turn streams its requests. A refusal that arrives as an error
  (an HTTP error, or an error before the first event of the stream) starts
  the recovery. A streamed response that ends with the finish reason
  ``content_filter`` reaches the caller before any check. It ends the turn
  as a refusal, with no recovery.
- The recovery runs at most once in each request step. A probe that fails
  with an error that is not a refusal stops the bisection. After the
  retries, a transient error ends the turn with the refusal, so the next
  turn searches again. Another error sends the step to the fallback.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability, ModelFallback
from pydantic_ai.capabilities.abstract import CapabilityOrdering
from pydantic_ai.exceptions import ModelAPIError, RetryModelRequest
from pydantic_ai.messages import (
    BaseToolCallPart,
    BaseToolReturnPart,
    CapabilityPart,
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    NativeToolCallPart,
    NativeToolReturnPart,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.wrapper import WrapperModel

from hagent_app.code.history import is_refusal
from hagent_app.providers.cache import LIFETIME_SECONDS
from hagent_app.providers.chat import MeteredModel
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import current_purpose
from hagent_app.providers.retry import retryable

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.models import Model, ModelRequestContext

    from hagent_app.providers.cache import CacheUse

_LOG = logging.getLogger(__name__)

# The repository event of a recovery step (``code_repo_events``).
EVENT = "refusal_recovery"
# The meter purpose of a probe request.
PURPOSE_PROBE = "refusal_probe"
# The output limit of a probe. The probe needs only the yes or no of the
# provider. OpenAI takes no limit below 16.
PROBE_MAX_TOKENS = 16
# The text that replaces the content of a trigger message.
PLACEHOLDER = (
    "[hagent: the provider refused a request that held this message. The app "
    "replaced its content with this note.]"
)

# The cache window of a fallback model with no known cache lifetime: 5
# minutes, the shortest common provider cache lifetime (Anthropic 5m, OpenAI
# in_memory 5 to 10 minutes). A zero window would send each later step to
# the chat model, which refuses again and bisects again.
UNKNOWN_CACHE_WINDOW = timedelta(minutes=5)

type Record = Callable[[dict[str, Any]], Awaitable[None]]


def probe_bound(count: int) -> int:
    """The most probes of a bisection over ``count`` messages: about
    ``log2(count) + 2``."""
    return math.ceil(math.log2(max(count, 1))) + 2


# ------------------------------------------------------------ the history


def cut_points(messages: Sequence[ModelMessage]) -> list[int]:
    """The prefix lengths that make a valid request: the prefix ends with a
    request message, and each tool call in it has its return or retry in
    it. The full length is the last point when it is valid."""
    calls: set[str] = set()
    returned: set[str] = set()
    points: list[int] = []
    for index, message in enumerate(messages):
        for part in message.parts:
            if isinstance(part, BaseToolCallPart):
                calls.add(part.tool_call_id)
            elif isinstance(part, BaseToolReturnPart | RetryPromptPart):
                returned.add(part.tool_call_id)
        if isinstance(message, ModelRequest) and calls <= returned:
            points.append(index + 1)
    return points


def _request_parts(message: ModelRequest) -> list[Any]:
    parts: list[Any] = []
    for part in message.parts:
        if isinstance(part, UserPromptPart | CapabilityPart):
            parts.append(UserPromptPart(PLACEHOLDER))
        elif isinstance(part, RetryPromptPart):
            parts.append(
                RetryPromptPart(
                    PLACEHOLDER,
                    tool_name=part.tool_name,
                    tool_call_id=part.tool_call_id,
                )
            )
        elif isinstance(part, BaseToolReturnPart):
            parts.append(
                ToolReturnPart(
                    part.tool_name, PLACEHOLDER, tool_call_id=part.tool_call_id
                )
            )
        else:
            # Instructions and system prompts are not part of the history
            # that the agent wrote.
            parts.append(part)
    return parts


def _response_parts(message: ModelResponse) -> list[Any]:
    parts: list[Any] = []
    for part in message.parts:
        if isinstance(part, NativeToolCallPart | NativeToolReturnPart):
            # A provider tool call and its return are in the same response:
            # both go.
            continue
        if isinstance(part, ToolCallPart):
            parts.append(
                ToolCallPart(part.tool_name, {}, tool_call_id=part.tool_call_id)
            )
        elif isinstance(part, TextPart):
            parts.append(TextPart(PLACEHOLDER))
        elif isinstance(part, CompactionPart):
            parts.append(part)
        # Thinking and files go.
    if not any(isinstance(p, TextPart | ToolCallPart) for p in parts):
        parts.append(TextPart(PLACEHOLDER))
    return parts


def blanked(message: ModelMessage) -> ModelMessage:
    """A copy of ``message`` with the placeholder in place of its content."""
    if isinstance(message, ModelRequest):
        return replace(message, parts=_request_parts(message))
    return replace(message, parts=_response_parts(message))


def blank(message: ModelMessage) -> None:
    """Put the placeholder in place of the content of ``message``, in the
    message object itself. The run history, the retry and the snapshot share
    the object, so each of them gets the change."""
    if isinstance(message, ModelRequest):
        message.parts = _request_parts(message)
    else:
        message.parts = _response_parts(message)


def _summary(index: int, message: ModelMessage) -> dict[str, Any]:
    """What the record of a removal keeps of one message: never its text."""
    return {
        "index": index,
        "kind": message.kind,
        "parts": [part.part_kind for part in message.parts],
    }


def foreign_parts_removed(
    messages: Sequence[ModelMessage], system: str
) -> list[ModelMessage]:
    """``messages`` without the provider-specific parts that a model of the
    provider ``system`` cannot read: thinking with no text (encrypted
    reasoning) and compaction items with no text (OpenAI compaction) of
    another provider. A changed response is a copy."""
    out: list[ModelMessage] = []
    for message in messages:
        if not isinstance(message, ModelResponse):
            out.append(message)
            continue
        kept = [
            part
            for part in message.parts
            if not (
                isinstance(part, ThinkingPart | CompactionPart)
                and not part.content
                and part.provider_name not in (None, system)
            )
        ]
        out.append(
            message if len(kept) == len(message.parts) else replace(message, parts=kept)
        )
    return out


def _same_model(model: Model, other: Model) -> bool:
    """True when ``model`` is ``other`` or wraps it."""
    inner: Model = model
    while True:
        if inner is other:
            return True
        if not isinstance(inner, WrapperModel):
            return False
        inner = inner.wrapped


# ------------------------------------------------------------ the probes


class _ProbeStop(Exception):  # noqa: N818 - control flow, not an error
    """A probe failed with an error that is not a refusal. ``transient`` is
    true for an error that the retries of the app retry (``retryable``)."""

    def __init__(self, *, transient: bool) -> None:
        super().__init__()
        self.transient = transient


def probe_settings(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """The model settings of a probe: those of the request without the
    thinking and reasoning settings, with thinking off and ``max_tokens``
    of ``PROBE_MAX_TOKENS``. A probe needs no reasoning, and a thinking
    budget above the output limit makes some providers refuse the request
    (HTTP 400)."""
    kept = {
        key: value
        for key, value in (settings or {}).items()
        if "thinking" not in key and "reasoning" not in key
    }
    kept["thinking"] = False
    kept["max_tokens"] = PROBE_MAX_TOKENS
    return kept


@dataclass(slots=True)
class _Prober:
    """The probe requests of one bisection. ``wrap`` gives the model of the
    probes: the model of the request with the retries of the app."""

    context: ModelRequestContext
    wrap: Callable[[Model], Model] = lambda model: model
    count: int = 0

    async def refused(self, messages: list[ModelMessage]) -> bool:
        """True when the model refuses a request with ``messages``. A spent
        budget raises ``BudgetExceededError``. Another error that is not a
        refusal raises ``_ProbeStop`` (after the retries of the app)."""
        model = self.wrap(self.context.model)
        settings = probe_settings(self.context.model_settings)
        parameters = self.context.model_request_parameters
        self.count += 1
        token = current_purpose.set(PURPOSE_PROBE)
        try:
            prepared = model.prepare_messages(list(messages), parameters)
            # ty: probe_settings returns a plain dict with ModelSettings keys.
            response = await model.request(prepared, settings, parameters)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        except BudgetExceededError:
            raise
        except Exception as err:
            if is_refusal(err):
                return True
            _LOG.warning("a refusal probe failed: %s", type(err).__name__)
            raise _ProbeStop(transient=retryable(err)) from err
        finally:
            current_purpose.reset(token)
        return response.finish_reason == "content_filter"


async def find_trigger(
    messages: list[ModelMessage], prober: _Prober
) -> list[int] | None:
    """The indexes of the trigger messages of a refused ``messages``, or
    ``None`` with no single trigger. The search assumes that each prefix
    that holds the trigger is refused, and that each prefix without it is
    not."""
    points = cut_points(messages)
    if not points or points[-1] != len(messages):
        return None
    # The full history is refused: the request failed with it.
    low, high = 0, len(points) - 1
    while low < high:
        middle = (low + high) // 2
        if await prober.refused(messages[: points[middle]]):
            high = middle
        else:
            low = middle + 1
    end = points[high]
    start = points[high - 1] if high > 0 else 0
    last = end - 1
    # First the request message of the step alone.
    trial = [*messages[:last], blanked(messages[last])]
    if not await prober.refused(trial):
        return [last]
    if end - start == 1:
        return None
    # Then each message of the step.
    trial = [*messages[:start], *(blanked(m) for m in messages[start:end])]
    if not await prober.refused(trial):
        return list(range(start, end))
    return None


# ------------------------------------------------------------ the capability


@dataclass
class RefusalRecovery(AbstractCapability[None]):
    """Recover a request step from a provider refusal (module docstring).

    - ``record``: writes the record of a recovery step (the event detail).
    - ``primary``: the model of the turn (the chat model). An attempt at
      another model (the refusal fallback) gets the history without the
      provider-specific parts of other providers.
    - ``primary_name`` and ``fallback``: the names of the chat model and
      of the refusal fallback model for the records (``fallback`` is
      ``None`` without one).
    - ``probe_model``: gives the model of the probes from the model of the
      request: the app wraps it in its retries (``retrying_like``).

    The events (``action``):

    - ``removed``, ``no_trigger``: the result of a bisection.
    - ``stopped``: a probe failed with a transient error after its
      retries. The turn ends with the refusal, with no fallback, so that
      the next turn searches again.
    - ``fallback``: the request goes to the refusal fallback model.
    - ``sticky``: a turn starts on the refusal fallback model, because its
      cache window is still open (``WarmFallback``). Once in each turn.
    - ``returned``: the refusal fallback model failed in a turn that
      started on it. The request goes back to the chat model.
    """

    record: Record | None = None
    primary: Model | None = None
    fallback: str | None = None
    primary_name: str | None = None
    probe_model: Callable[[Model], Model] = field(
        default=lambda model: model, repr=False
    )
    _step: int | None = field(default=None, repr=False)
    _settled: bool = field(default=False, repr=False)
    _failed: bool = field(default=False, repr=False)
    _stopped: bool = field(default=False, repr=False)
    _at_primary: bool = field(default=True, repr=False)
    _sticky_step: bool = field(default=False, repr=False)
    _fallback_tried: bool = field(default=False, repr=False)
    _sticky_noted: bool = field(default=False, repr=False)

    def get_ordering(self) -> CapabilityOrdering:
        # Inside ``ModelFallback``: the error hooks run from the innermost
        # capability out, so the recovery sees a refusal first. When it finds
        # no trigger, or the retry is refused, ``ModelFallback`` then sees the
        # error with the step settled and moves to the fallback model.
        return CapabilityOrdering(position="innermost", wrapped_by=(ModelFallback,))

    def _at_step(self, step: int) -> None:
        if self._step != step:
            self._step = step
            self._settled = False
            self._failed = False
            self._stopped = False
            self._at_primary = True
            self._sticky_step = False
            self._fallback_tried = False

    async def _record(self, detail: dict[str, Any]) -> None:
        if self.record is None:
            return
        try:
            await self.record(detail)
        except Exception:
            _LOG.exception("the record of a refusal recovery failed")

    async def prepare_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        self._at_step(ctx.run_step)
        model = request_context.model
        self._at_primary = self.primary is None or _same_model(model, self.primary)
        if self._at_primary:
            return request_context
        self._fallback_tried = True
        if not self._failed:
            # No attempt of this step failed: the step starts on the
            # refusal fallback model (``WarmFallback``).
            self._sticky_step = True
            if not self._sticky_noted:
                self._sticky_noted = True
                await self._record({"action": "sticky", "model": self.fallback})
        request_context.messages = foreign_parts_removed(
            request_context.messages, model.system
        )
        return request_context

    async def falls_back(self, error: Exception) -> bool:
        """The ``fallback_on`` handler of ``ModelFallback``.

        - At the chat model: true for a refusal after the recovery of the
          step ran, unless a probe stopped on a transient error or the
          step tried the refusal fallback model already.
        - At the refusal fallback model, in a step that started on it: true
          for a refusal or another provider error (not a spent budget). The
          chain then goes back to the chat model.
        """
        if self._stopped or isinstance(error, BudgetExceededError):
            return False
        if self._at_primary:
            if self._fallback_tried or not (self._settled and is_refusal(error)):
                return False
            await self._record({"action": "fallback", "model": self.fallback})
            # The later steps of this turn start on the fallback model: the
            # fallback note covers them.
            self._sticky_noted = True
            return True
        if not self._sticky_step:
            return False
        if not (is_refusal(error) or isinstance(error, ModelAPIError)):
            return False
        reason = "refusal" if is_refusal(error) else type(error).__name__
        await self._record(
            {"action": "returned", "model": self.primary_name, "reason": reason}
        )
        return True

    async def on_model_request_error(
        self,
        ctx: RunContext[None],
        *,
        request_context: ModelRequestContext,
        error: Exception,
    ) -> ModelResponse:
        self._at_step(ctx.run_step)
        self._failed = True
        # The bisection runs only on the chat model, once in each step.
        if not self._at_primary or self._settled or not is_refusal(error):
            raise error
        self._settled = True
        messages = ctx.messages
        prober = _Prober(request_context, self.probe_model)
        model = request_context.model.model_name
        try:
            found = await find_trigger(messages, prober)
        except _ProbeStop as stop:
            if stop.transient:
                self._stopped = True
                await self._record(
                    {"action": "stopped", "probes": prober.count, "model": model}
                )
                raise error from None
            found = None
        if found is None:
            await self._record(
                {"action": "no_trigger", "probes": prober.count, "model": model}
            )
            raise error
        summary = [_summary(i, messages[i]) for i in found]
        for index in found:
            blank(messages[index])
        _LOG.warning(
            "the provider refused a code turn request: the app removed %d "
            "messages after %d probes and retries",
            len(found),
            prober.count,
        )
        await self._record(
            {
                "action": "removed",
                "messages": summary,
                "probes": prober.count,
                "model": model,
            }
        )
        raise RetryModelRequest


def lifetime_window(use: CacheUse | None) -> timedelta:
    """The cache window of a cache lifetime, or ``UNKNOWN_CACHE_WINDOW`` for
    no known lifetime."""
    seconds = None if use is None else LIFETIME_SECONDS.get(use.lifetime)
    return UNKNOWN_CACHE_WINDOW if seconds is None else timedelta(seconds=seconds)


def cache_window(model: Model) -> timedelta:
    """The cache window of ``model``: the lifetime of its ``MeteredModel``."""
    inner: Model = model
    while not isinstance(inner, MeteredModel):
        if not isinstance(inner, WrapperModel):
            return UNKNOWN_CACHE_WINDOW
        inner = inner.wrapped
    return lifetime_window(inner.cache)


def last_answer_at(messages: Sequence[ModelMessage]) -> datetime | None:
    """When the request of the newest response went to the model.

    That is the timestamp of the request message before the newest
    response, else the timestamp of the response itself.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, ModelResponse):
            continue
        before = messages[index - 1] if index else None
        if isinstance(before, ModelRequest) and before.timestamp is not None:
            return before.timestamp
        return message.timestamp
    return None


@dataclass(init=False)
class WarmFallback(ModelFallback[None]):
    """``ModelFallback`` whose sticky choice lasts for the cache window.

    ``ModelFallback`` with ``sticky`` keeps a conversation on the model it
    fell back to. This capability turns ``sticky`` on for a request step only
    while the newest answer is younger than ``window`` (``clock`` gives the
    time). After that, the step starts on the chat model again. A failure of
    the fallback model and a new conversation end the sticky choice as
    before.
    """

    window: timedelta = field(repr=False)
    clock: Callable[[], datetime] = field(repr=False)

    def __init__(
        self,
        model: Model,
        *,
        fallback_on: Callable[[Exception], Awaitable[bool]],
        window: timedelta,
        clock: Callable[[], datetime],
    ) -> None:
        super().__init__(model, fallback_on=fallback_on, sticky=True)
        self.window = window
        self.clock = clock

    def warm(self, messages: Sequence[ModelMessage]) -> bool:
        """True while the newest answer is younger than the cache window."""
        at = last_answer_at(messages)
        return at is not None and self.clock() - at < self.window

    async def prepare_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        # ``ModelFallback`` reads ``sticky`` once, at the first attempt of a
        # request step. This is the run copy (``for_run``).
        self.sticky = self.warm(request_context.messages)
        return await super().prepare_model_request(ctx, request_context)


__all__ = [
    "EVENT",
    "PLACEHOLDER",
    "PROBE_MAX_TOKENS",
    "PURPOSE_PROBE",
    "UNKNOWN_CACHE_WINDOW",
    "RefusalRecovery",
    "WarmFallback",
    "blank",
    "blanked",
    "cache_window",
    "cut_points",
    "find_trigger",
    "foreign_parts_removed",
    "last_answer_at",
    "lifetime_window",
    "probe_bound",
    "probe_settings",
]
