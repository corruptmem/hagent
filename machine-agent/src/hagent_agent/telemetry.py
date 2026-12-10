"""The OpenTelemetry traces of the default agent (section 5.11.6)."""

from __future__ import annotations

import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent
from pydantic_ai.models.instrumented import InstrumentationSettings

ENDPOINT = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
# Each model span holds the history of its call. A small batch keeps one
# export request far below the body limit of the channel (32 MiB).
BATCH = 32


def instrument(provider: TracerProvider) -> None:
    """Make Pydantic AI send its spans to ``provider``."""
    Agent.instrument_all(
        InstrumentationSettings(
            tracer_provider=provider,
            version=5,
            include_content=True,
            include_binary_content=False,
        )
    )


def start() -> TracerProvider:
    """Set the tracer provider of the process. The exporter reads its
    address from the environment. Without an address there is no export."""
    provider = TracerProvider(
        resource=Resource.create({"service.name": "hagent-agent"})
    )
    if os.environ.get(ENDPOINT):
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(), max_export_batch_size=BATCH)
        )
    trace.set_tracer_provider(provider)
    instrument(provider)
    return provider
