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

from hagent_app.providers.errors import ProviderHTTPError

_LOG = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]

_HTTP_TOO_MANY = 429
_HTTP_SERVER = 500


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How often and how long to retry.

    - ``attempts``: the maximum number of attempts, the first included.
    - ``base_delay``: the wait before the second attempt, in seconds. Each
      later wait doubles, up to ``max_delay``.
    """

    attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 20.0

    def delay(self, attempt: int) -> float:
        """The wait after failed attempt number ``attempt`` (1-based)."""
        return float(min(self.max_delay, self.base_delay * 2 ** (attempt - 1)))


def retryable(err: BaseException) -> bool:
    """True for a connection error, a timeout, a rate limit or a server error.

    A spent budget, a missing key, an unknown price, a spent provider quota
    and a rejected request are not retryable.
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
                "model request failed (at most %d attempts), retry: %s",
                self.max_attempts,
                type(error).__name__,
            )
            raise


def model_retries(policy: RetryPolicy) -> ModelRetries:
    """The retry capability of an agent run, with ``policy``."""
    return ModelRetries(
        retry_on=_retry_on,
        max_attempts=policy.attempts,
        initial_delay=policy.base_delay,
        max_delay=policy.max_delay,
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
    ) -> None:
        super().__init__(wrapped)
        self.policy = policy or RetryPolicy()
        self._sleep = sleep

    def _may_retry(self, err: Exception, attempt: int) -> bool:
        return attempt < self.policy.attempts and _retry_on(err)

    async def _wait(self, attempt: int, err: Exception, what: str) -> None:
        delay = self.policy.delay(attempt)
        _LOG.warning(
            "%s (attempt %d of %d), retry in %.1f s: %s",
            what,
            attempt,
            self.policy.attempts,
            delay,
            type(err).__name__,
        )
        await self._sleep(delay)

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
                if not self._may_retry(err, attempt):
                    raise
                await self._wait(attempt, err, "model request failed")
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
                if not self._may_retry(err, attempt):
                    raise
                await self._wait(attempt, err, "model stream failed to open")
                attempt += 1
                continue
            async with stack:
                yield stream
            return


def agent_model(model: Model) -> tuple[Model, list[AbstractCapability[Any]]]:
    """The model and the retry capabilities of an agent that the app builds.

    For a ``RetryingModel``: the model that it wraps and ``model_retries``
    with its policy. For another model: the model and no capability.
    """
    if isinstance(model, RetryingModel):
        return model.wrapped, [model_retries(model.policy)]
    return model, []


def retrying_like(template: Model, model: Model) -> Model:
    """``model`` with the retries of ``template``, if ``template`` retries."""
    if isinstance(template, RetryingModel):
        return RetryingModel(model, template.policy, sleep=template._sleep)
    return model
