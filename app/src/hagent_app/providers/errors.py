"""Errors of the providers area.

The adapters raise these errors. They do not retry. The runtime decides on
retries and backoff (design section 18).
"""

from __future__ import annotations

import asyncio
from typing import Any

from openai import APIStatusError
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelRequestTimeout,
)

# The response header with the request ID of OpenAI and of OpenRouter.
REQUEST_ID_HEADER = "x-request-id"
# The response header with the request ID of Anthropic (TASK-195).
ANTHROPIC_REQUEST_ID_HEADER = "request-id"
# The exception attribute that holds a request ID that the app attaches.
_REQUEST_ID_ATTR = "hagent_request_id"
# The longest request ID that the app keeps.
MAX_REQUEST_ID = 200
# The HTTP status range of a request that the provider refused (TASK-169).
_HTTP_CLIENT_ERROR = range(400, 500)
# A request timeout is no refusal: the provider can have done work.
_HTTP_REQUEST_TIMEOUT = 408
_HTTP_TOO_MANY = 429
_HTTP_PAYMENT_REQUIRED = 402


class ProviderError(Exception):
    """A provider call failed."""


class MissingKeyError(ProviderError):
    """No API key is set for the provider."""


class ProviderHTTPError(ProviderError):
    """The provider returned an HTTP error, or the connection failed.

    ``status`` is ``None`` for a connection error. ``sent`` is True for a
    connection error after the request left the app (TASK-175): the
    provider can have read it. The message never holds an API key.
    """

    def __init__(
        self,
        message: str,
        status: int | None = None,
        request_id: str | None = None,
        *,
        sent: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.sent = sent
        # The provider request ID of the response (``x-request-id``).
        self.request_id = request_id

    @property
    def retryable(self) -> bool:
        """True for a connection error, a rate limit or a server error."""
        return self.status is None or self.status == 429 or self.status >= 500  # noqa: PLR2004


class ProviderResponseError(ProviderError):
    """The provider response does not have the expected shape."""


class PriceUnknownError(ProviderError):
    """No price is known for the model, so the cost cannot be reserved."""


class BudgetExceededError(ProviderError):
    """The reservation does not fit in the agent or installation budget.

    ``scope`` is ``"agent"`` or ``"installation"``. ``payer`` is the payer
    whose budget refused (``meter.py``): the agent or an ancestor, the
    harness of the call (``harness:<kind>``, scope ``installation``).
    ``reserved`` is True when the call fits in the budget without the open
    reservations of other calls: the refusal can end in a short time.
    """

    def __init__(
        self,
        message: str,
        scope: str,
        payer: str | None = None,
        *,
        reserved: bool = False,
    ) -> None:
        super().__init__(message)
        self.scope = scope
        self.payer = payer
        self.reserved = reserved


def request_id_of(headers: Any) -> str | None:
    """The request ID in ``headers`` (a mapping), or ``None``.

    The provider request ID is the ``x-request-id`` response header
    (Anthropic: ``request-id``). The support of the provider finds a
    request by it.
    """
    if headers is None:
        return None
    try:
        value = headers.get(REQUEST_ID_HEADER) or headers.get(
            ANTHROPIC_REQUEST_ID_HEADER
        )
    except AttributeError:
        return None
    return _clean(value)


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:MAX_REQUEST_ID] or None


def attach_request_id(err: BaseException, request_id: str | None) -> None:
    """Attach ``request_id`` to ``err``, unless it already has one.

    Pydantic AI gives an error inside an open stream no headers.
    ``MeteredModel`` attaches the request ID of the stream to it.
    """
    if request_id is None or provider_request_id(err) is not None:
        return
    try:
        setattr(err, _REQUEST_ID_ATTR, request_id)
    except AttributeError:
        return


def provider_request_id(err: BaseException) -> str | None:
    """The provider request ID of the failed request ``err``, or ``None``.

    It looks at ``err``, its causes and contexts, and the errors of an
    exception group. Sources, in order: an attached ID
    (``attach_request_id``), ``ProviderHTTPError.request_id``, the
    ``x-request-id`` in the headers of a Pydantic AI ``ModelHTTPError``,
    and the ``request_id`` of an OpenAI SDK ``APIStatusError``. Other
    errors give no ID, also when they have such an attribute.
    """
    seen: set[int] = set()
    todo: list[BaseException] = [err]
    while todo:
        current = todo.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        found = _own_request_id(current)
        if found is not None:
            return found
        if isinstance(current, BaseExceptionGroup):
            todo.extend(current.exceptions)
        todo.extend(e for e in (current.__cause__, current.__context__) if e)
    return None


def _own_request_id(err: BaseException) -> str | None:
    """The request ID of ``err`` itself (see ``provider_request_id``)."""
    found = _clean(getattr(err, _REQUEST_ID_ATTR, None))
    if found is not None:
        return found
    if isinstance(err, ProviderHTTPError | APIStatusError):
        return _clean(err.request_id)
    if isinstance(err, ModelHTTPError):
        return request_id_of(err.headers)
    return None


def provider_refused(err: BaseException) -> bool:
    """True when the provider refused the request ``err`` before it
    processed it (TASK-169), so it bills nothing: a spent quota, a rate
    limit, a rejected request (for example HTTP 400, 401, 403 or 404), or
    another HTTP 4xx status. A request timeout (HTTP 408) is no refusal.
    Only ``err`` itself counts, not its causes: a cancel that follows a
    refusal is a cancel. An error event inside an open stream
    (``in_stream``) is no refusal: the provider read the input and can have
    reasoned before it (review S1)."""
    if getattr(err, "in_stream", False):
        return False
    if isinstance(
        err, ModelQuotaExceededError | ModelRateLimitError | ModelRequestRejectedError
    ):
        return True
    status: int | None
    if isinstance(err, ModelHTTPError):
        status = err.status_code
    elif isinstance(err, ProviderHTTPError):
        status = err.status
    else:
        return False
    return (
        status is not None
        and status in _HTTP_CLIENT_ERROR
        and status != _HTTP_REQUEST_TIMEOUT
    )


# The transport phases of a ``ModelConnectionError`` after which the
# request reached the provider, in part or in full (TASK-175).
_SENT_PHASES = frozenset({"write", "read"})


def billed_unknown(err: BaseException) -> bool:
    """True when a call that ended with ``err`` and with no usage can have
    cost money (TASK-175), so the meter records an estimate
    (``MeteredCall.usage_unknown``):

    - a cancel or a timeout (``asyncio.CancelledError``, ``TimeoutError``,
      ``ModelRequestTimeout``). The request can be at the provider, and the
      app cannot tell if it is. The provider can bill the input.
    - a transport error after the request left the app
      (``ModelConnectionError`` in the phase ``write`` or ``read``, for
      example a read timeout, or a ``ProviderHTTPError`` with ``sent``). A
      failure in the phase ``pool`` or ``connect`` sent nothing, so it
      costs nothing.
    - an error event inside an open stream (``in_stream``): the provider
      read the input, and it can have reasoned before the error with no
      visible output.
    - a ``ProviderResponseError``: the app raises it only for a 2xx
      response that does not parse, so the provider billed the call.

    Only ``err`` itself counts, as for ``provider_refused``.

    The estimate can count a call that the provider never read: for
    example a cancel while the request waits for a pool connection, or a
    ``ReadError`` on a keep-alive connection that the server closed. The
    app cannot tell these cases apart, so the cost can go up, never down."""
    if isinstance(err, asyncio.CancelledError | TimeoutError | ModelRequestTimeout):
        return True
    if isinstance(err, ModelConnectionError):
        return err.phase in _SENT_PHASES
    if isinstance(err, ProviderHTTPError):
        return err.sent
    if isinstance(err, ProviderResponseError):
        return True
    return isinstance(err, ModelAPIError) and getattr(err, "in_stream", False) is True


def provider_unavailable(
    err: BaseException,
) -> ModelAPIError | ProviderHTTPError | None:
    """The quota or rate limit error in ``err`` that stops each call to the
    provider for a time (TASK-169), or ``None``: a spent quota or spend
    limit (``ModelQuotaExceededError``, HTTP 402), or a rate limit
    (``ModelRateLimitError``, HTTP 429). It looks at ``err`` and at the
    errors of an exception group (for example the group of a fallback
    model)."""
    seen: set[int] = set()
    todo: list[BaseException] = [err]
    while todo:
        current = todo.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, BaseExceptionGroup):
            todo.extend(current.exceptions)
            continue
        if isinstance(current, ModelQuotaExceededError | ModelRateLimitError):
            return current
        if isinstance(current, ModelHTTPError) and current.status_code in (
            _HTTP_TOO_MANY,
            _HTTP_PAYMENT_REQUIRED,
        ):
            return current
        if isinstance(current, ProviderHTTPError) and current.status in (
            _HTTP_TOO_MANY,
            _HTTP_PAYMENT_REQUIRED,
        ):
            return current
    return None


def retry_after(err: ModelAPIError | ProviderHTTPError) -> float | None:
    """The wait in seconds that the provider asked for with ``err``, or
    ``None``."""
    value = getattr(err, "retry_after", None)
    if isinstance(value, int | float) and value > 0:
        return float(value)
    return None


# The codes of an OpenAI HTTP 429 for an account with no credit or quota. Each
# other 429 is a rate limit, and it passes.
QUOTA_CODES = (
    "insufficient_quota",
    "billing_hard_limit_reached",
    "credit_balance_exhausted",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
)

# The ``metadata.reason`` of an OpenRouter HTTP 402 that refuses a request
# only for the cost of the other open requests (TASK-186). The balance can
# cover the request after those requests end.
IN_FLIGHT_REASON = "in_flight_budget_exhausted"


def quota_reason(err: BaseException) -> str | None:
    """The ``metadata.reason`` of the HTTP 402 error ``err``, or ``None``.

    Pydantic AI keeps the error object of the response as the ``body``: a
    mapping with ``metadata``, or a mapping that holds it as ``error``. An
    error inside an open stream keeps only the message, so it has no
    reason.
    """
    if not isinstance(err, ModelHTTPError) or err.status_code != _HTTP_PAYMENT_REQUIRED:
        return None
    body: Any = err.body
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    metadata = body.get("metadata") if isinstance(body, dict) else None
    reason = metadata.get("reason") if isinstance(metadata, dict) else None
    return _clean(reason)


def in_flight_exhausted(err: BaseException) -> bool:
    """True when ``err`` is an HTTP 402 that refuses the request only for
    the cost of the other open requests (``IN_FLIGHT_REASON``). A retry
    after those requests end can succeed."""
    return quota_reason(err) == IN_FLIGHT_REASON


def error_label(err: BaseException) -> str:
    """The class name of ``err``, with the reason of an HTTP 402 when the
    provider sent one, for example ``ModelQuotaExceededError
    (in_flight_budget_exhausted)``. A turn error starts with it, so the
    reason stays when the app cuts a long error."""
    reason = quota_reason(err)
    name = type(err).__name__
    return name if reason is None else f"{name} ({reason})"


def payment_required(err: BaseException) -> bool:
    """True when ``err`` is an HTTP 402 or a spent provider quota."""
    if isinstance(err, ModelQuotaExceededError):
        return True
    if isinstance(err, ModelHTTPError):
        return err.status_code == _HTTP_PAYMENT_REQUIRED
    if isinstance(err, ProviderHTTPError):
        return err.status == _HTTP_PAYMENT_REQUIRED
    return False
