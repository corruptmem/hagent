"""Retry with backoff for chat model requests (design section 18).

The runtime retries one model request, never a whole agent turn. A turn can
change HA before a request fails, and a new turn would repeat those changes.
Each attempt goes through ``MeteredModel``, so ``provider_calls`` records
each attempt with its cost. The SDK clients do not retry
(``providers/chat.py``).

An agent run that the app builds retries with the Pydantic AI capability
``RetryOnModelErrors`` (``model_retries``). The capability:

- retries the errors that ``retryable`` accepts, but not a spent
  ``request_timeout``;
- gives the retry what is left of the ``request_timeout`` of the first
  attempt, so one deadline covers all attempts and the waits;
- retries a streamed request only before its output reaches the caller;
- waits for the ``retry_after`` of the error, or else for an exponential
  backoff with jitter. It does not retry when the wait is longer than
  ``max_delay`` or ends after the deadline.

An OpenRouter HTTP 402 with the reason ``in_flight_budget_exhausted``
(TASK-186) refuses a request only for the cost of the other open requests.
A second ``RetryOnModelErrors`` (``in_flight_retries``) retries only this
error, with its own attempts (``in_flight_attempts``) and its own longest
wait (``in_flight_max_delay``). It waits for the ``Retry-After`` of the
error plus a random part of up to half of it (``jittered``), or else for
a backoff from ``IN_FLIGHT_BASE_DELAY``. The random part spreads the
retries of agents that got the error at the same moment, so that they do
not all retry at the same moment again. The ``request_timeout`` deadline
of the first attempt limits the total wait. Every other HTTP 402 stays
final.

``RetryingModel`` retries at the model. Use it only for a model that a
Pydantic AI or harness capability gives to an agent of its own (for example
``Advisor``, ``SmartSearch`` or ``SummarizingCompaction``). The app cannot
add a capability to such an agent. ``agent_model`` takes the
``RetryingModel`` off a model that goes to an agent that the app builds,
and gives the capability instead, so that no request retries twice.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability, RetryOnModelErrors
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelRequestTimeout,
    ModelServerError,
    ModelUnavailableError,
    RetryModelRequest,
)
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import (
    Model,
    ModelRequestContext,
    ModelRequestParameters,
    StreamedResponse,
)
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext

from hagent_app.providers.errors import (
    ProviderHTTPError,
    in_flight_exhausted,
    quota_reason,
    retry_after,
)

_LOG = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]

_HTTP_TOO_MANY = 429
_HTTP_SERVER = 500
# The first wait before a retry of an in-flight 402 without ``Retry-After``,
# in seconds. Each later wait doubles, up to ``in_flight_max_delay``.
IN_FLIGHT_BASE_DELAY = 5.0

Jitter = Callable[[], float]


def _random_jitter() -> float:
    """A number in ``[0, 1)``. It only spreads waits, so it needs no
    cryptographic source."""
    return random.random()  # noqa: S311


def jittered(asked: float, max_delay: float, jitter: float) -> float:
    """The wait for a ``Retry-After`` of ``asked`` seconds: ``asked`` plus
    up to half of it (``jitter`` in ``[0, 1)``), at most ``max_delay``."""
    return min(max_delay, asked * (1 + jitter / 2))


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How often and how long to retry.

    - ``attempts``: the maximum number of attempts, the first included.
    - ``base_delay``: the wait before the second attempt, in seconds. Each
      later wait doubles, up to ``max_delay``.
    - ``in_flight_attempts``: the maximum number of attempts, the first
      included, of a request that an in-flight 402 refuses (TASK-186).
    - ``in_flight_max_delay``: the longest wait before a retry of an
      in-flight 402, in seconds. An error that asks for a longer wait
      (``Retry-After``) is not retried.

    The limits only stop a runaway. The defaults let a request wait about
    six minutes for the other requests to end.
    """

    attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 20.0
    in_flight_attempts: int = 8
    in_flight_max_delay: float = 120.0

    def delay(self, attempt: int) -> float:
        """The wait after failed attempt number ``attempt`` (1-based)."""
        return float(min(self.max_delay, self.base_delay * 2 ** (attempt - 1)))

    def in_flight_delay(
        self, attempt: int, err: BaseException, jitter: Jitter = _random_jitter
    ) -> float | None:
        """The wait after failed attempt number ``attempt`` (1-based) for
        the in-flight 402 ``err``, or ``None`` when no retry follows: the
        attempts are spent, or ``Retry-After`` asks for more than
        ``in_flight_max_delay``. Both waits have a random part, as in
        ``in_flight_retries``: up to half on top of ``Retry-After``, and up
        to half off the backoff."""
        if attempt >= self.in_flight_attempts:
            return None
        asked = retry_after(err) if isinstance(err, ModelAPIError) else None
        if asked is not None:
            if asked > self.in_flight_max_delay:
                return None
            return jittered(max(asked, 0.0), self.in_flight_max_delay, jitter())
        backoff = IN_FLIGHT_BASE_DELAY * 2 ** (attempt - 1)
        return float(min(self.in_flight_max_delay, backoff) * (1 - jitter() / 2))


def retryable(err: BaseException) -> bool:
    """True for a connection error, a timeout, a rate limit or a server error.

    A spent budget, a missing key, an unknown price, a spent provider quota
    and a rejected request are not retryable. An in-flight 402 has its own
    retry (``in_flight_retries``).
    """
    if isinstance(err, ProviderHTTPError):
        return err.retryable
    if not isinstance(err, ModelAPIError):
        return False
    if isinstance(err, ModelQuotaExceededError | ModelRequestRejectedError):
        return False
    if isinstance(
        err,
        ModelRateLimitError
        | ModelUnavailableError
        | ModelServerError
        | ModelConnectionError
        | ModelRequestTimeout,
    ):
        return True
    if isinstance(err, ModelHTTPError):
        return err.status_code == _HTTP_TOO_MANY or err.status_code >= _HTTP_SERVER
    return False


def _retry_on(err: Exception) -> bool:
    """A spent request deadline ends all attempts, so it is not retried."""
    return not isinstance(err, ModelRequestTimeout) and retryable(err)


class ModelRetries(RetryOnModelErrors[Any]):
    """``RetryOnModelErrors`` that logs a warning before each retry."""

    async def on_model_request_error(
        self,
        ctx: RunContext[Any],
        *,
        request_context: ModelRequestContext,
        error: Exception,
    ) -> ModelResponse:
        try:
            return await super().on_model_request_error(
                ctx, request_context=request_context, error=error
            )
        except RetryModelRequest:
            _LOG.warning(
                "model request failed (at most %d attempts), retry: %s%s",
                self.max_attempts,
                type(error).__name__,
                _reason_text(error),
            )
            raise


class InFlightRetries(ModelRetries):
    """``ModelRetries`` for an in-flight 402 only. It logs a warning with
    the reason when it gives the error up (TASK-186).

    ``RetryOnModelErrors`` waits exactly for ``retry_after``. This class
    adds a random part of up to half of it (``jittered``). It overrides the
    private ``_delay`` of Pydantic AI. ``test_providers_retry`` pins the
    signature and the effect, so that an upgrade that changes it fails a
    test.
    """

    def _delay(self, ctx: RunContext[Any], retry_after: float | None) -> float | None:
        if retry_after is not None and 0 < retry_after <= self.max_delay:
            retry_after = jittered(retry_after, self.max_delay, _random_jitter())
        return super()._delay(ctx, retry_after)

    async def on_model_request_error(
        self,
        ctx: RunContext[Any],
        *,
        request_context: ModelRequestContext,
        error: Exception,
    ) -> ModelResponse:
        try:
            return await super().on_model_request_error(
                ctx, request_context=request_context, error=error
            )
        except RetryModelRequest:
            raise
        except Exception as err:
            if err is error and in_flight_exhausted(error):
                _LOG.warning(
                    "model request failed, no more retries: %s%s",
                    type(error).__name__,
                    _reason_text(error),
                )
            raise


def _reason_text(err: BaseException) -> str:
    """The reason of an HTTP 402 for a log line, or an empty string."""
    reason = quota_reason(err)
    return "" if reason is None else f" ({reason})"


def model_retries(policy: RetryPolicy) -> ModelRetries:
    """The retry capability of an agent run, with ``policy``."""
    return ModelRetries(
        retry_on=_retry_on,
        max_attempts=policy.attempts,
        initial_delay=policy.base_delay,
        max_delay=policy.max_delay,
    )


def in_flight_retries(policy: RetryPolicy) -> InFlightRetries:
    """The retry capability of an agent run for an in-flight 402 only
    (TASK-186), with the in-flight limits of ``policy``.

    Each ``RetryOnModelErrors`` counts every attempt at the model in a
    step, so the attempts of ``model_retries`` count here too. A capability
    that does not retry an error gives it to the next one.
    """
    return InFlightRetries(
        retry_on=in_flight_exhausted,
        max_attempts=policy.in_flight_attempts,
        initial_delay=IN_FLIGHT_BASE_DELAY,
        max_delay=policy.in_flight_max_delay,
    )


class RetryingModel(WrapperModel):
    """A model that retries a failed request with backoff.

    Use it only for a model that goes to an agent that the app does not
    build (module docstring). The ``request_timeout`` deadline of the agent
    graph covers all attempts and the waits. When it ends, the graph
    cancels the attempt or the wait and raises ``ModelRequestTimeout``.
    """

    def __init__(
        self,
        wrapped: Model,
        policy: RetryPolicy | None = None,
        *,
        sleep: Sleep = asyncio.sleep,
        jitter: Jitter = _random_jitter,
    ) -> None:
        super().__init__(wrapped)
        self.policy = policy or RetryPolicy()
        self._sleep = sleep
        self._jitter = jitter

    def _delay(self, err: Exception, attempt: int) -> float | None:
        """The wait before the next attempt, or ``None`` when no retry
        follows. An in-flight 402 waits for its ``Retry-After``."""
        if in_flight_exhausted(err):
            return self.policy.in_flight_delay(attempt, err, self._jitter)
        if attempt < self.policy.attempts and _retry_on(err):
            return self.policy.delay(attempt)
        return None

    async def _retry(self, attempt: int, err: Exception, what: str) -> bool:
        """Wait and give True when ``err`` gets another attempt."""
        delay = self._delay(err, attempt)
        if delay is None:
            if in_flight_exhausted(err):
                _LOG.warning(
                    "%s (attempt %d), no more retries: %s%s",
                    what,
                    attempt,
                    type(err).__name__,
                    _reason_text(err),
                )
            return False
        _LOG.warning(
            "%s (attempt %d), retry in %.1f s: %s%s",
            what,
            attempt,
            delay,
            type(err).__name__,
            _reason_text(err),
        )
        await self._sleep(delay)
        return True

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        attempt = 1
        while True:
            try:
                return await self.wrapped.request(
                    messages, model_settings, model_request_parameters
                )
            except Exception as err:
                if not await self._retry(attempt, err, "model request failed"):
                    raise
                attempt += 1

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        """Retry a stream that fails before it opens.

        A provider stream opens when its first chunk arrives. After that,
        the caller can read part of the stream, so an error is not retried.
        An error in the first event is not retried either: the public API
        of Pydantic AI cannot read that event before the caller does. The
        agents that get this model call ``request``, not ``request_stream``.
        ``request`` of ``MeteredModel`` reads the whole stream, so this
        model retries a failed stream there as a failed request.
        """
        attempt = 1
        while True:
            stack = AsyncExitStack()
            try:
                stream = await stack.enter_async_context(
                    self.wrapped.request_stream(
                        messages, model_settings, model_request_parameters, run_context
                    )
                )
            except Exception as err:
                if not await self._retry(attempt, err, "model stream failed to open"):
                    raise
                attempt += 1
                continue
            async with stack:
                yield stream
            return


def agent_model(model: Model) -> tuple[Model, list[AbstractCapability[Any]]]:
    """The model and the retry capabilities of an agent that the app builds.

    For a ``RetryingModel``: the model that it wraps, and ``model_retries``
    and ``in_flight_retries`` with its policy. For another model: the model
    and no capability.
    """
    if isinstance(model, RetryingModel):
        policy = model.policy
        return model.wrapped, [model_retries(policy), in_flight_retries(policy)]
    return model, []


def retrying_like(template: Model, model: Model) -> Model:
    """``model`` with the retries of ``template``, if ``template`` retries."""
    if isinstance(template, RetryingModel):
        return RetryingModel(
            model, template.policy, sleep=template._sleep, jitter=template._jitter
        )
    return model
