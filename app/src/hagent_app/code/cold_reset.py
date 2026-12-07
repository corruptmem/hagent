"""A reset before a model request that would miss the prompt cache (TASK-194).

A **cold request** is a model request of a code agent conversation that the
provider would not serve from the conversation prompt cache. Such a request
pays a cache write for the whole history: about $2 for a large Opus
history. Operator decision 2026-12-07: before each cold request, the app
resets the conversation (``StepsResetCompaction``, TASK-167). The reset
makes no model call. The model finds the earlier work in its work log.

``ColdCacheReset`` checks each model request of a turn, also a request
inside a turn after a long wait. It finds these causes:

- ``expired``: the cache window of the model passed since the last request
  of the conversation. The last request is the request of the newest
  response in the history (``refusal.last_answer_at``, as for TASK-90 and
  TASK-99). The check counts the request as cold ``MARGIN`` before the
  window ends: a request that the app sends a few seconds before the
  expiry can reach the provider after it.
- ``model_changed``: the previous run of the conversation used another
  provider or model (TASK-161). A cache belongs to one model. Only the
  first request of the run checks it: the later requests of the run read
  the cache that the first request wrote.

It does not reset:

- when the model has no known cache lifetime (no ``MeteredModel``, no
  cache, the lifetime ``none`` or an unknown lifetime): the app cannot tell
  a cold request from a warm one;
- when the history holds no response (a new conversation, a helper agent);
- when the reset would remove nothing, or when the history has no new
  response since the newest reset (as the harness ``ResetCompaction``).

The reset is the reset of the turn: the same notice, the same kept
messages, the focus carry and the steps file. The notice starts with one
sentence that gives the cause, so the transcript shows it. The reset gets
the same span (strategy ``ResetCompaction``) and the same usage correction
as the automatic reset. The span attribute ``SPAN_CAUSE`` gives the cause.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelResponse
from pydantic_ai_harness.compaction._reset_compaction import responses_past_kept
from pydantic_ai_harness.compaction._shared import (
    compact_with_span,
    context_for_request,
    estimate_token_count,
    find_safe_cutoff,
    record_compaction_reclaim,
    record_span_attributes,
)

from hagent_app.code.compaction_steps import turn_notice
from hagent_app.code.refusal import last_answer_at
from hagent_app.providers.cache import LIFETIME_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from pydantic_ai import RunContext
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import ModelRequestContext
    from pydantic_ai_harness.compaction import ResetNotice

    from hagent_app.code.compaction_steps import StepsResetCompaction
    from hagent_app.providers.cache import CacheUse

_LOG = logging.getLogger(__name__)

# A request counts as cold this long before the cache window ends. The
# request time in the history is the time that the app built the request,
# before the send, so the reference is early already. The margin covers the
# upload of a large prompt, the queue of the provider (OpenRouter routes
# each request), the first retries of ``RetryOnModelErrors`` (1 s and 2 s)
# and a clock difference. The cache expiry compaction uses the same limit
# (``precompaction.LATEST``).
MARGIN = timedelta(seconds=30)

Cause = Literal["expired", "model_changed"]

# The span attribute of a cold reset that gives the cause. The span has the
# strategy name of the automatic reset (``ResetCompaction``).
SPAN_CAUSE = "hagent.cold_cache_reset.cause"

# The sentence that starts the notice of a cold reset, for each cause.
CAUSE_TEXT: dict[Cause, str] = {
    "expired": (
        "The prompt cache of this conversation expired, so the app cleared"
        " the history before this request."
    ),
    "model_changed": (
        "This turn runs on another model than the previous turn, so the app"
        " cleared the history before this request."
    ),
}


def known_window(cache: CacheUse | None) -> timedelta | None:
    """The cache window of a cache lifetime, or ``None`` when the lifetime
    is not known (no cache, the lifetime ``none``, or a lifetime with no
    length). Unlike ``refusal.lifetime_window``, no default."""
    seconds = None if cache is None else LIFETIME_SECONDS.get(cache.lifetime)
    return None if seconds is None else timedelta(seconds=seconds)


def cold_cause(
    messages: Sequence[ModelMessage],
    *,
    now: datetime,
    window: timedelta,
    model_changed: bool,
    run_id: str | None,
) -> Cause | None:
    """Why the next request of ``messages`` would miss the prompt cache, or
    ``None`` (module docstring). ``model_changed`` counts only while the run
    ``run_id`` has no response in ``messages``."""
    last = last_answer_at(messages)
    if last is None:
        return None
    if now >= last + window - MARGIN:
        return "expired"
    if model_changed and not any(
        isinstance(m, ModelResponse) and m.run_id == run_id for m in messages
    ):
        return "model_changed"
    return None


def cause_notice(cause: Cause) -> Callable[[ResetNotice], str]:
    """The notice text of a cold reset: the cause, then the notice of a
    turn reset (``turn_notice``)."""

    def notice(facts: ResetNotice) -> str:
        return CAUSE_TEXT[cause] + " " + turn_notice(facts)

    return notice


@dataclass(kw_only=True)
class ColdCacheReset(AbstractCapability[None]):
    """Reset the conversation before a model request that would miss the
    prompt cache (module docstring).

    ``reset`` is the reset of the turn (``StepsResetCompaction``). It runs
    as a strategy: this capability calls its ``compact``. It shares the
    ``ResetState`` and the steps file of the other resets of the turn.
    ``window`` is the cache window of the chat model, ``clock`` gives the
    time, and ``model_changed`` is ``True`` when the previous run of the
    conversation used another model."""

    reset: StepsResetCompaction
    window: timedelta
    clock: Callable[[], datetime] = field(repr=False)
    model_changed: bool = False
    label: str = ""
    id: str | None = "cold_cache_reset"

    async def before_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        messages: list[ModelMessage] = list(ctx.messages)
        cause = cold_cause(
            messages,
            now=self.clock(),
            window=self.window,
            model_changed=self.model_changed,
            run_id=ctx.run_id,
        )
        if cause is None:
            return request_context
        if find_safe_cutoff(messages, self.reset.keep_messages) <= 0:
            return request_context
        new_responses = responses_past_kept(messages)
        if new_responses is not None and new_responses <= 0:
            return request_context
        strategy = replace(self.reset, notice=cause_notice(cause))
        request_ctx = context_for_request(ctx, request_context)

        async def compact() -> list[ModelMessage]:
            record_span_attributes({SPAN_CAUSE: cause})
            return await strategy.compact(messages, request_ctx)

        # The strategy name of the automatic reset, so that a trace query on
        # it counts the cold resets too. The span attribute gives the cause.
        compacted = await compact_with_span(
            request_ctx,
            strategy="ResetCompaction",
            messages=messages,
            compact=compact,
            tokenizer=strategy.tokenizer,
        )
        if compacted is messages:
            return request_context
        ctx.messages[:] = compacted
        before = estimate_token_count(messages, strategy.tokenizer)
        after = estimate_token_count(compacted, strategy.tokenizer)
        record_compaction_reclaim(ctx, before, after)
        _LOG.info(
            "code agent %s: cold cache reset (%s): %d messages to %d,"
            " about %d to %d tokens",
            self.label or "?",
            cause,
            len(messages),
            len(compacted),
            before,
            after,
        )
        return replace(request_context, messages=compacted)


__all__ = [
    "CAUSE_TEXT",
    "MARGIN",
    "SPAN_CAUSE",
    "Cause",
    "ColdCacheReset",
    "cause_notice",
    "cold_cause",
    "known_window",
]
