"""The trace context of the channel calls (design-machine section 5.11.4).

The context is a W3C ``traceparent`` value. The first source that has one
wins:

1. the current OpenTelemetry span, when ``opentelemetry`` is installed;
2. the context of ``trace_context``;
3. the variable ``TRACEPARENT``. The default agent sets it for each shell
   command, so a script of a turn belongs to the turn.

``new_turn(name)`` starts a turn of the agent: a new trace (TASK-252). Code
that runs outside a turn, for example a loop in a service, uses it for each
piece of work. Else its calls go into the hourly group "outside a turn".
"""

from __future__ import annotations

import functools
import inspect
import os
import re
import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any, Protocol, Self, cast

try:
    from opentelemetry import context as otel_context
    from opentelemetry import trace as otel_trace
    from opentelemetry.trace.propagation import tracecontext
except ImportError:  # pragma: no cover - the venv of the image has it
    HAS_OTEL = False
else:
    HAS_OTEL = True

_FORM = re.compile(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}")
ENDPOINT = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
SCOPE = "hagent_machine"
_setup = threading.Lock()
_exporting = False
_current: ContextVar[str | None] = ContextVar("hagent_traceparent", default=None)


class HasTraceparent(Protocol):
    """An inbox item, as far as ``trace_context`` reads it."""

    @property
    def traceparent(self) -> str | None: ...


def traceparent_of(span: Any) -> str:
    """The ``traceparent`` value of an OpenTelemetry span context."""
    flags = int(span.trace_flags)
    return f"00-{span.trace_id:032x}-{span.span_id:016x}-{flags:02x}"


def traceparent() -> str | None:
    """The current trace context, or ``None``."""
    if HAS_OTEL:
        span = otel_trace.get_current_span().get_span_context()
        if span.is_valid:
            return traceparent_of(span)
    value = _current.get() or os.environ.get("TRACEPARENT")
    return value if value and _FORM.fullmatch(value) else None


@contextmanager
def trace_context(item: HasTraceparent) -> Iterator[None]:
    """Make the trace context of ``item`` current. Each OpenTelemetry span
    and each channel call in the block then belongs to the turn of the
    item."""
    value = item.traceparent
    if not value:
        yield
        return
    token = _current.set(value)
    attached = None
    if HAS_OTEL:
        carrier = {"traceparent": value}
        attached = otel_context.attach(
            tracecontext.TraceContextTextMapPropagator().extract(carrier)
        )
    try:
        yield
    finally:
        if attached is not None:
            otel_context.detach(attached)
        _current.reset(token)


def trace_headers() -> dict[str, str]:
    """The header ``traceparent`` of the current trace context, or no
    header. Give it to an HTTP client that ``hagent_machine`` does not make,
    for example ``requests.get(url, headers=hagent.trace_headers())``."""
    value = traceparent()
    return {} if value is None else {"traceparent": value}


def _export() -> None:
    """Send the spans of this process to the channel, when the process set
    no tracer provider of its own. The env file of the machine names the
    endpoint. The default agent sets its own provider, so this changes
    nothing there."""
    global _exporting  # noqa: PLW0603 - once for each process
    with _setup:
        if _exporting or not os.environ.get(ENDPOINT):
            return
        _exporting = True
        if os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
            return
        if not isinstance(
            otel_trace.get_tracer_provider(), otel_trace.ProxyTracerProvider
        ):
            return
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415
                OTLPSpanExporter,
            )
            from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
            from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
            from opentelemetry.sdk.trace.export import (  # noqa: PLC0415
                BatchSpanProcessor,
            )
        except ImportError:  # pragma: no cover - the venv of the image has it
            return
        provider = TracerProvider(resource=Resource.create())
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        otel_trace.set_tracer_provider(provider)


def _random_context() -> str:
    """A new trace context: a random trace ID and span ID."""
    return f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01"


class NewTurn:
    """A new trace of the agent: a turn with the cause ``agent``
    (design-machine section 5.11.4). Use ``new_turn(name)``."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.traceparent: str | None = None
        self._token: Token[str | None] | None = None
        self._attached: object = None
        self._span: Any = None

    def __enter__(self) -> Self:
        value = _random_context()
        if HAS_OTEL:
            _export()
            # An empty context: the new span has no parent, also inside the
            # trace of an inbox item.
            empty = otel_context.Context()
            span = otel_trace.get_tracer(SCOPE).start_span(
                self.name, context=empty, kind=otel_trace.SpanKind.INTERNAL
            )
            found = span.get_span_context()
            if found.is_valid:
                self._span = span
            else:
                # No SDK: a span that only carries the new context.
                _, trace_id, span_id, _ = value.split("-")
                found = otel_trace.SpanContext(
                    int(trace_id, 16),
                    int(span_id, 16),
                    is_remote=False,
                    trace_flags=otel_trace.TraceFlags(otel_trace.TraceFlags.SAMPLED),
                )
                span = otel_trace.NonRecordingSpan(found)
            value = traceparent_of(found)
            self._attached = otel_context.attach(
                otel_trace.set_span_in_context(span, empty)
            )
        self.traceparent = value
        self._token = _current.set(value)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._span is not None:
            if error is not None:
                self._span.record_exception(error)
                self._span.set_status(otel_trace.Status(otel_trace.StatusCode.ERROR))
            self._span.end()
        if self._attached is not None:
            otel_context.detach(cast("Any", self._attached))
        if self._token is not None:
            _current.reset(self._token)

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(kind, error, tb)

    def __call__[F: Callable[..., Any]](self, func: F) -> F:
        """Each call of ``func`` is a new turn. An ``async def`` function
        gets its turn for the whole run, not only for the creation of the
        coroutine."""
        name = self.name
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def run_async(*args: Any, **kwargs: Any) -> Any:
                async with NewTurn(name):
                    return await func(*args, **kwargs)

            return cast("F", run_async)

        @functools.wraps(func)
        def run(*args: Any, **kwargs: Any) -> Any:
            with NewTurn(name):
                return func(*args, **kwargs)

        return cast("F", run)


def new_turn(name: str) -> NewTurn:
    """Start a new turn of the agent: a new trace with a root span ``name``.
    Each channel call in the block carries its trace context, so the
    operator sees the model calls, the HA calls and the messages of the
    block as one turn. A context manager (``with`` or ``async with``) and a
    decorator::

        with hagent.new_turn("check the tank"):
            level = hagent.channel().http.get("/ha/api/states/sensor.tank")

        @hagent.new_turn("hourly check")
        def check() -> None: ...

    With the OpenTelemetry SDK, the root span goes to the trace view. A
    process with no tracer provider of its own gets one that sends to the
    channel."""
    return NewTurn(name)
