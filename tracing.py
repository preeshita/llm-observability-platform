"""
OpenTelemetry tracing (Stage 16).

Tracing is OFF unless OTEL_EXPORTER_OTLP_ENDPOINT is set, so local runs and tests
behave exactly as before. In Kubernetes the Helm charts set it to Alloy:

    OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy.logging.svc.cluster.local:4318

Spans then go:  service -> Alloy (OTLP HTTP) -> Tempo -> Grafana.

What is traced:
  * every incoming FastAPI request, except /health and /metrics
  * every outgoing httpx call (Ollama, Azure OpenAI, Prometheus, Loki),
    except calls to Langfuse itself
  * Langfuse's own @observe spans share the same trace, but their prompt and
    answer attributes are removed before export (they stay in Langfuse only)

Langfuse 5 attaches to the global TracerProvider and, by default, exports only
Langfuse/LLM spans to Langfuse, so the HTTP spans do not end up in Langfuse.
"""

import logging
import os
from urllib.parse import urlparse

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

log = logging.getLogger("tracing")

# Span attributes that can contain user text (questions, answers). Never exported to Tempo.
REDACTED_ATTRIBUTES = frozenset({
    "langfuse.observation.input",
    "langfuse.observation.output",
    "langfuse.trace.input",
    "langfuse.trace.output",
})

# Incoming requests that are not traced (Kubernetes probes, Prometheus scrapes).
EXCLUDED_SERVER_URLS = "health,metrics"


def tracing_enabled() -> bool:
    return bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip())


class RedactingSpanExporter(SpanExporter):
    """Wraps another exporter and drops attributes listed in REDACTED_ATTRIBUTES."""

    def __init__(self, exporter: SpanExporter, redacted=REDACTED_ATTRIBUTES):
        self.exporter = exporter
        self.redacted = redacted

    def _clean(self, span: ReadableSpan) -> ReadableSpan:
        attributes = span.attributes or {}
        if not any(key in self.redacted for key in attributes):
            return span
        return ReadableSpan(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes={k: v for k, v in attributes.items() if k not in self.redacted},
            events=span.events,
            links=span.links,
            kind=span.kind,
            status=span.status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    def export(self, spans) -> SpanExportResult:
        return self.exporter.export([self._clean(span) for span in spans])

    def shutdown(self) -> None:
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.exporter.force_flush(timeout_millis)


def build_tracer_provider(service: str, exporter: SpanExporter) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(RedactingSpanExporter(exporter)))
    return provider


def instrument_fastapi(app, provider) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=EXCLUDED_SERVER_URLS,
        # No extra spans for every ASGI "http receive"/"http send" message.
        exclude_spans=["receive", "send"],
    )


def _langfuse_url_pattern() -> str | None:
    """Calls to Langfuse (trace uploads) are not traced themselves."""
    url = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or ""
    host = urlparse(url).netloc
    return host.replace(".", r"\.") if host else None


def setup_tracing(service: str, app=None) -> bool:
    """
    Turn on tracing for this process when OTEL_EXPORTER_OTLP_ENDPOINT is set.
    Call it once at startup, BEFORE the first Langfuse call, so Langfuse uses the same provider.
    Returns True when tracing was enabled.
    """
    if not tracing_enabled():
        return False

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    # The exporter reads OTEL_EXPORTER_OTLP_ENDPOINT itself and adds /v1/traces.
    provider = build_tracer_provider(service, OTLPSpanExporter())
    trace.set_tracer_provider(provider)

    if app is not None:
        instrument_fastapi(app, provider)

    # The httpx instrumentation reads its exclusions from this environment variable.
    excluded = _langfuse_url_pattern()
    if excluded:
        os.environ.setdefault("OTEL_PYTHON_HTTPX_EXCLUDED_URLS", excluded)
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)

    log.info("Tracing enabled for %s, exporting to %s",
             service, os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"))
    return True
