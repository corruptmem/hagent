"""The trace context of the channel calls.

The context is a W3C ``traceparent`` value. The current OpenTelemetry span has
it. ``trace_context`` makes the one of an inbox item current.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol

from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.trace.propagation import tracecontext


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
    span = otel_trace.get_current_span().get_span_context()
    return traceparent_of(span) if span.is_valid else None


@contextmanager
def trace_context(item: HasTraceparent) -> Iterator[None]:
    """Make the trace context of ``item`` current. Each OpenTelemetry span
    and each channel call in the block then belongs to the turn of the
    item."""
    if not item.traceparent:
        yield
        return
    carrier = {"traceparent": item.traceparent}
    token = otel_context.attach(
        tracecontext.TraceContextTextMapPropagator().extract(carrier)
    )
    try:
        yield
    finally:
        otel_context.detach(token)
