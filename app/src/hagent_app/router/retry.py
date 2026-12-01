"""Retry with backoff for chat model requests (design section 18).

``RetryingModel`` wraps a ``MeteredModel``. It retries one model request,
never a whole agent turn: a turn can change HA before a request fails, and
a new turn would repeat those changes. Each attempt goes through the meter,
so ``provider_calls`` records each attempt with its cost.

The SDK clients do not retry (``providers/chat.py``). This is the only
layer that retries a failed request. One exception is inside the meter:
``SummaryFallbackModel`` (``providers/reasoning.py``) sends a request again
once without the reasoning summary when the provider refuses the summary.
The meter records the two sends as one call. A refused request has no cost.

The model setting ``request_timeout`` limits one request with all its
attempts. This model enforces it (TASK-76), and a spent deadline is not
retried. A streamed request is retried only before its first event.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from pydantic_ai._fallback import request_stream_until_first_event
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
)
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models._request_timeout import (
    RequestDeadline,
    enforce_request_deadline,
    start_request_deadline,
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


class RetryingModel(WrapperModel):
    """A model that retries a failed request with backoff."""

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

    def _start_request_deadline(
        self, model_settings: ModelSettings | None, *, stream: bool
    ) -> RequestDeadline | None:
        """The agent graph starts no deadline for this model.

        This model enforces the ``request_timeout`` deadline itself, around
        all attempts, as ``FallbackModel`` does. The deadline must be on a
        stream before its first event, and this model reads that event.
        """
        return None

    def _deadline(
        self, model_settings: ModelSettings | None, *, stream: bool
    ) -> RequestDeadline | None:
        return start_request_deadline(self.wrapped, model_settings, stream=stream)

    def _may_retry(self, err: Exception, attempt: int) -> bool:
        """A spent request deadline ends all attempts, so it is not retried."""
        if isinstance(err, ModelRequestTimeout):
            return False
        return attempt < self.policy.attempts and retryable(err)

    async def _retry[T](self, attempt_fn: Callable[[], Awaitable[T]]) -> T:
        attempt = 1
        while True:
            try:
                return await attempt_fn()
            except Exception as err:
                if not self._may_retry(err, attempt):
                    raise
                await self._wait(attempt, err, "model request failed")
                attempt += 1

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
        deadline = self._deadline(model_settings, stream=False)
        with enforce_request_deadline(deadline):
            return await self._retry(
                lambda: self.wrapped.request(
                    messages, model_settings, model_request_parameters
                )
            )

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        """Retry a stream that fails before its first event.

        ``request_stream_until_first_event`` (Pydantic AI) opens the stream
        under the request deadline and waits for its first event, which it
        gives to the caller again. An error up to that point is retried
        like a failed request. After the first event, the caller may have
        read part of the stream, so an error is not retried.
        """
        deadline = self._deadline(model_settings, stream=True)
        attempt = 1
        while True:
            stack = AsyncExitStack()
            try:
                stream = await stack.enter_async_context(
                    request_stream_until_first_event(
                        self.wrapped,
                        deadline,
                        messages,
                        model_settings,
                        model_request_parameters,
                        run_context,
                    )
                )
            except Exception as err:
                if not self._may_retry(err, attempt):
                    raise
                # The wait counts towards the request deadline.
                with enforce_request_deadline(deadline):
                    await self._wait(
                        attempt, err, "model stream failed before its first event"
                    )
                attempt += 1
                continue
            async with stack:
                yield stream
            return
