"""Errors of the providers area.

The adapters raise these errors. They do not retry. The runtime decides on
retries and backoff (design section 18).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

# The response header with the request ID of OpenAI and of OpenRouter.
REQUEST_ID_HEADER = "x-request-id"
# The response header with the request ID of Anthropic (TASK-195).
ANTHROPIC_REQUEST_ID_HEADER = "request-id"
# The longest request ID that the app keeps.
MAX_REQUEST_ID = 200
# The HTTP status range of a request that the provider refused (TASK-169).
_HTTP_CLIENT_ERROR = range(400, 500)
# A request timeout is no refusal: the provider can have done work.
_HTTP_REQUEST_TIMEOUT = 408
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
    reservations of other calls: the refusal can end in a short time. ``never`` is True
    when the call needs more than the whole budget of a day.
    """

    def __init__(
        self,
        message: str,
        scope: str,
        payer: str | None = None,
        *,
        reserved: bool = False,
        never: bool = False,
    ) -> None:
        super().__init__(message)
        self.never = never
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
    if not isinstance(err, ProviderHTTPError) or err.status is None:
        return False
    return refusal_status(err.status)


def refusal_status(status: int) -> bool:
    """True for an HTTP status with which the provider refuses a request before
    it processes it: a 4xx, but not a request timeout (408)."""
    return status in _HTTP_CLIENT_ERROR and status != _HTTP_REQUEST_TIMEOUT


def billed_unknown(err: BaseException) -> bool:
    """True when a call that ended with ``err`` and with no usage can have
    cost money (TASK-175), so the meter records an estimate
    (``MeteredCall.usage_unknown``):

    - a cancel or a timeout (``asyncio.CancelledError``, ``TimeoutError``).
      The request can be at the provider, and the app cannot tell if it is.
      The provider can bill the input.
    - a transport error after the request left the app (a
      ``ProviderHTTPError`` with ``sent``), for example a read timeout. A
      failed connection sent nothing, so it costs nothing.
    - a ``ProviderResponseError``: the app raises it only for a 2xx
      response that does not parse, so the provider billed the call.

    Only ``err`` itself counts, as for ``provider_refused``.

    The estimate can count a call that the provider never read: for
    example a cancel while the request waits for a pool connection, or a
    ``ReadError`` on a keep-alive connection that the server closed. The
    app cannot tell these cases apart, so the cost can go up, never down."""
    if isinstance(err, ProviderHTTPError):
        return err.sent
    return isinstance(
        err, asyncio.CancelledError | TimeoutError | ProviderResponseError
    )


@dataclass(frozen=True, slots=True)
class ErrorReply:
    """An HTTP error reply of a provider. ``body`` is the parsed JSON. The names in
    ``headers`` are in lower case, or the mapping ignores the case."""

    status: int
    body: Any
    headers: Mapping[str, str]


def retry_after(reply: ErrorReply) -> float | None:
    """The wait in seconds that the provider asked for, or ``None``. The header
    ``retry-after-ms`` wins over ``Retry-After``, which holds seconds or an HTTP
    date."""
    for name, unit in (("retry-after-ms", 1000), ("retry-after", 1)):
        raw = reply.headers.get(name)
        if raw is None:
            continue
        try:
            seconds = float(raw) / unit
        except ValueError:
            seconds = _seconds_until(raw)
        if 0 < seconds < float("inf"):
            return seconds
    return None


def _seconds_until(date: str) -> float:
    """The seconds until an HTTP date. 0 for a text that is no date."""
    try:
        at = parsedate_to_datetime(date)
    except ValueError, OverflowError:
        return 0.0
    # A date with no time zone is in UTC (RFC 9110, section 5.6.7).
    at = at if at.tzinfo is not None else at.replace(tzinfo=UTC)
    return (at - datetime.now(UTC)).total_seconds()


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


def in_flight_exhausted(reply: ErrorReply) -> bool:
    """True when ``reply`` is an HTTP 402 that refuses the request only for
    the cost of the other open requests (``IN_FLIGHT_REASON``). A retry
    after those requests end can succeed.

    The body is the error object of the response (a mapping with
    ``metadata``), or a mapping that holds it as ``error``.
    """
    if reply.status != _HTTP_PAYMENT_REQUIRED:
        return False
    body = reply.body
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    metadata = body.get("metadata") if isinstance(body, dict) else None
    reason = metadata.get("reason") if isinstance(metadata, dict) else None
    return _clean(reason) == IN_FLIGHT_REASON


def payment_required(err: BaseException) -> bool:
    """True when ``err`` is an HTTP 402."""
    return isinstance(err, ProviderHTTPError) and err.status == _HTTP_PAYMENT_REQUIRED
