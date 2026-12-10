"""The trace context of the channel calls (design-machine section 5.11.4).

The context is a W3C ``traceparent`` value. The first source that has one
wins:

1. the current OpenTelemetry span, when ``opentelemetry`` is installed;
2. the context of ``trace_context``;
3. the variable ``TRACEPARENT``. The default agent sets it for each shell
   command, so a script of a turn belongs to the turn.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

try:
    from opentelemetry import context as otel_context
    from opentelemetry import trace as otel_trace
    from opentelemetry.trace.propagation import tracecontext
except ImportError:  # pragma: no cover - the venv of the image has it
    HAS_OTEL = False
else:
    HAS_OTEL = True

_FORM = re.compile(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}")
_current: ContextVar[str | None] = ContextVar("hagent_traceparent", default=None)


class HasTraceparent(Protocol):
    """An inbox item, as far as ``trace_context`` reads it."""

    @property
    def traceparent(self) -> str | None: ...


def traceparent() -> str | None:
    """The current trace context, or ``None``."""
    if HAS_OTEL:
        span = otel_trace.get_current_span().get_span_context()
        if span.is_valid:
            flags = int(span.trace_flags)
            return f"00-{span.trace_id:032x}-{span.span_id:016x}-{flags:02x}"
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
