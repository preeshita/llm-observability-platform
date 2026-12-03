"""Tests for structured logging (Stage 15.5)."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

import main
from json_logging import (
    AccessLogFilter,
    JsonFormatter,
    TextFormatter,
    log_event,
    setup_logging,
)


def make_record(msg="hello", args=None, name="test", level=logging.INFO, fields=None, exc_info=None):
    record = logging.LogRecord(name, level, __file__, 1, msg, args, exc_info)
    if fields is not None:
        record.fields = fields
    return record


def access_record(path, status=200):
    return make_record('%s - "%s %s HTTP/%s" %d', ("10.1.0.1:1234", "GET", path, "1.1", status),
                       name="uvicorn.access")


# ---- formatters ----

def test_json_formatter_includes_fields():
    line = JsonFormatter("llm-app").format(make_record(fields={"provider": "ollama", "latency_seconds": 1.5}))
    entry = json.loads(line)
    assert entry["message"] == "hello"
    assert entry["level"] == "info"
    assert entry["service"] == "llm-app"
    assert entry["logger"] == "test"
    assert entry["provider"] == "ollama"
    assert entry["latency_seconds"] == 1.5
    assert entry["ts"].endswith("Z")


def test_json_formatter_base_keys_cannot_be_overwritten():
    entry = json.loads(JsonFormatter("svc").format(make_record(fields={"message": "x", "level": "x"})))
    assert entry["message"] == "hello"
    assert entry["level"] == "info"


def test_json_formatter_exception_and_unserialisable_values():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys
        record = make_record(fields={"obj": object()}, exc_info=sys.exc_info())
    entry = json.loads(JsonFormatter("svc").format(record))
    assert "ValueError: boom" in entry["exception"]
    assert entry["obj"].startswith("<object")


def test_text_formatter_appends_fields():
    text = TextFormatter().format(make_record(fields={"status": "success"}))
    assert text.endswith("hello status=success")


# ---- access filter ----

@pytest.mark.parametrize("path", ["/health", "/metrics", "/metrics/", "/health?x=1"])
def test_access_filter_drops_probe_and_scrape_paths(path):
    assert AccessLogFilter(["/health", "/metrics"]).filter(access_record(path)) is False


def test_access_filter_keeps_other_paths_and_adds_fields():
    record = access_record("/ask?debug=1", 504)
    assert AccessLogFilter(["/health", "/metrics"]).filter(record) is True
    assert record.fields == {"event": "http_access", "client": "10.1.0.1:1234", "method": "GET",
                             "path": "/ask", "status": 504}


def test_access_filter_ignores_other_records():
    assert AccessLogFilter(["/health"]).filter(make_record()) is True


# ---- setup ----

def test_setup_logging_json_is_idempotent(monkeypatch, capsys):
    monkeypatch.setenv("LOG_FORMAT", "json")
    try:
        setup_logging("svc")
        setup_logging("svc")
        root = logging.getLogger()
        own = [h for h in root.handlers if getattr(h, "_json_logging", False)]
        assert len(own) == 1
        access = logging.getLogger("uvicorn.access")
        assert len([f for f in access.filters if isinstance(f, AccessLogFilter)]) == 1
        assert len(access.handlers) == 1

        log_event(logging.getLogger("unit"), logging.INFO, "structured", answer=42)
        lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
        entry = json.loads(lines[-1])
        assert entry["message"] == "structured"
        assert entry["answer"] == 42
        assert logging.getLogger("httpx").level == logging.WARNING
    finally:
        monkeypatch.setenv("LOG_FORMAT", "text")
        setup_logging("llm-app")


# ---- /ask logging ----

def request_logs(caplog):
    return [r for r in caplog.records if getattr(r, "fields", {}).get("event") == "llm_request"]


def test_ask_success_logs_structured_event(caplog):
    caplog.set_level(logging.INFO)
    response = TestClient(main.app).post("/ask", json={"question": "What is Prometheus?"})
    assert response.status_code == 200

    records = request_logs(caplog)
    assert len(records) == 1
    fields = records[0].fields
    assert fields["status"] == "success"
    assert fields["http_status"] == 200
    assert fields["question_chars"] == len("What is Prometheus?")
    assert fields["output_tokens"] == response.json()["output_tokens"]
    assert "question" not in fields  # the question text itself is never logged


def test_ask_timeout_logs_error_event(caplog, monkeypatch):
    def timeout(question):
        raise main.LLMProviderTimeout("timed out")

    monkeypatch.setattr(main.provider, "generate", timeout)
    caplog.set_level(logging.INFO)
    response = TestClient(main.app).post("/ask", json={"question": "hi"})
    assert response.status_code == 504

    records = request_logs(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    fields = records[0].fields
    assert fields["status"] == "error"
    assert fields["http_status"] == 504
    assert fields["error_type"] == "LLMProviderTimeout"
