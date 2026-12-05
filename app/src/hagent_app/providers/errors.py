"""Errors of the providers area.

The adapters raise these errors. They do not retry. The runtime decides on
retries and backoff (design section 18).
"""

from __future__ import annotations

from typing import Any

from openai import APIStatusError
from pydantic_ai.exceptions import ModelHTTPError

# The response header with the request ID of OpenAI and of OpenRouter.
REQUEST_ID_HEADER = "x-request-id"
# The exception attribute that holds a request ID that the app attaches.
_REQUEST_ID_ATTR = "hagent_request_id"
# The longest request ID that the app keeps.
MAX_REQUEST_ID = 200


class ProviderError(Exception):
    """A provider call failed."""


class MissingKeyError(ProviderError):
    """No API key is set for the provider."""


class ProviderHTTPError(ProviderError):
    """The provider returned an HTTP error, or the connection failed.

    ``status`` is ``None`` for a connection error. The message never holds
    an API key.
    """

    def __init__(
        self, message: str, status: int | None = None, request_id: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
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

    ``scope`` is ``"agent"`` or ``"installation"``. ``payer`` is the agent
    whose budget refused (the agent or an ancestor), or ``None`` for the
    installation. ``request`` is the refused chat request
    (``chat.RefusedRequest``) when a chat model made the call, else
    ``None``: the budget check of a held agent estimates its next call from
    it (TASK-164).
    """

    def __init__(self, message: str, scope: str, payer: str | None = None) -> None:
        super().__init__(message)
        self.scope = scope
        self.payer = payer
        self.request: Any = None


def request_id_of(headers: Any) -> str | None:
    """The request ID in ``headers`` (a mapping), or ``None``.

    The provider request ID is the ``x-request-id`` response header. The
    support of the provider finds a request by it.
    """
    if headers is None:
        return None
    try:
        value = headers.get(REQUEST_ID_HEADER)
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
