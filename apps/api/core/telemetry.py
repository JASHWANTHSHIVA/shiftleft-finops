from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from pydantic_ai import Agent

from apps.api.core.config import Settings

_otel_configured = False
_instrumented_apps: set[int] = set()


def configure_telemetry(
    app: FastAPI | None = None,
    settings: Settings | None = None,
    extra_exporter: SpanExporter | None = None,
) -> TracerProvider:
    """Configure OpenTelemetry for FastAPI and Pydantic AI idempotently."""
    global _otel_configured

    cfg = settings or Settings()
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        provider = current
    else:
        resource = Resource.create({"service.name": cfg.otel_service_name})
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)

    if not _otel_configured and cfg.otel_enabled:
        if cfg.otel_exporter_otlp_endpoint:
            otlp_exporter = OTLPSpanExporter(endpoint=cfg.otel_exporter_otlp_endpoint)
            provider.add_span_processor(BatchSpanProcessor(otlp_exporter))
        Agent.instrument_all()
        _otel_configured = True

    if extra_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(extra_exporter))

    if app is not None and cfg.otel_enabled and id(app) not in _instrumented_apps:
        FastAPIInstrumentor.instrument_app(
            app,
            tracer_provider=provider,
            excluded_urls="health",
        )
        _instrumented_apps.add(id(app))

    return provider
