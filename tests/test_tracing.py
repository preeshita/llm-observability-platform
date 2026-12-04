"""Tests for OpenTelemetry tracing (Stage 16). No collector needed: spans go to memory."""

import json
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import tracing
from json_logging import JsonFormatter


def make_provider():
    exporter = InMemorySpanExporter()
    return tracing.build_tracer_provider("test-service", exporter), exporter


def finished(provider, exporter):
    provider.force_flush()
    return exporter.get_finished_spans()


def test_tracing_is_off_without_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert tracing.tracing_enabled() is False
    assert tracing.setup_tracing("svc", FastAPI()) is False


def test_prompt_and_answer_attributes_are_not_exported():
    provider, exporter = make_provider()
    tracer = provider.get_tracer("unit")
    with tracer.start_as_current_span("llm-response") as span:
        span.set_attribute("langfuse.observation.input", "the user's question")
        span.set_attribute("langfuse.observation.output", "the answer")
        span.set_attribute("langfuse.observation.model.name", "llama3.2:3b")

    spans = finished(provider, exporter)
    assert len(spans) == 1
    attributes = dict(spans[0].attributes)
    assert "langfuse.observation.input" not in attributes
    assert "langfuse.observation.output" not in attributes
    assert attributes["langfuse.observation.model.name"] == "llama3.2:3b"
    assert spans[0].name == "llm-response"
    assert spans[0].resource.attributes["service.name"] == "test-service"


def test_spans_without_user_text_are_passed_unchanged():
    provider, exporter = make_provider()
    with provider.get_tracer("unit").start_as_current_span("plain") as span:
        span.set_attribute("http.request.method", "POST")
    spans = finished(provider, exporter)
    assert dict(spans[0].attributes) == {"http.request.method": "POST"}


def test_fastapi_requests_are_traced_except_probes():
    provider, exporter = make_provider()
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "healthy"}

    @app.get("/work")
    def work():
        return {"ok": True}

    tracing.instrument_fastapi(app, provider)
    client = TestClient(app)
    client.get("/health")
    client.get("/work")

    names = [span.name for span in finished(provider, exporter)]
    assert any("/work" in name for name in names)
    assert not any("/health" in name for name in names)


def test_log_lines_get_the_active_trace_id():
    provider, _ = make_provider()
    formatter = JsonFormatter("svc")

    def record():
        return logging.LogRecord("t", logging.INFO, __file__, 1, "msg", None, None)

    outside = json.loads(formatter.format(record()))
    assert "trace_id" not in outside

    with provider.get_tracer("unit").start_as_current_span("request") as span:
        inside = json.loads(formatter.format(record()))
    context = span.get_span_context()
    assert inside["trace_id"] == format(context.trace_id, "032x")
    assert inside["span_id"] == format(context.span_id, "016x")


def test_langfuse_host_is_excluded_from_http_tracing(monkeypatch):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
    assert tracing._langfuse_url_pattern() == r"cloud\.langfuse\.com"
    monkeypatch.delenv("LANGFUSE_BASE_URL")
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    assert tracing._langfuse_url_pattern() is None
