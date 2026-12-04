"""
Shared logging setup (Stage 15.5).

LOG_FORMAT=json  one JSON object per line, for Loki / Grafana (set in the Helm charts)
LOG_FORMAT=text  readable lines for a local terminal (default)

Extra fields are passed with log_event(), for example:
    log_event(log, logging.INFO, "LLM request completed", provider="ollama", latency_seconds=12.3)
In Grafana:  {app="llm-app"} | json | latency_seconds > 30

Also:
  * lines written while a traced request is running get trace_id and span_id (Stage 16)
  * uvicorn access lines for /health and /metrics are dropped (Kubernetes probes and
    Prometheus scrapes would otherwise be most of the log volume); other access lines
    get method, path, status and client as fields
  * httpx INFO lines ("HTTP Request: ...") are hidden; warnings still show

Settings (environment variables):
  LOG_FORMAT         json | text            (default text)
  LOG_LEVEL          DEBUG | INFO | ...     (default INFO)
  LOG_EXCLUDE_PATHS  comma-separated paths  (default /health,/metrics)
"""

import json
import logging
import os
import sys
from datetime import datetime, timezone

try:  # OpenTelemetry is optional; without it logs simply have no trace_id
    from opentelemetry import trace as _otel_trace
except ImportError:  # pragma: no cover
    _otel_trace = None

# Attributes every LogRecord has; anything else was added by the caller.
_BASE_KEYS = ("ts", "level", "logger", "service", "message")


def current_trace_ids() -> dict:
    """trace_id and span_id of the active OpenTelemetry span, or {} when there is none."""
    if _otel_trace is None:
        return {}
    context = _otel_trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {"trace_id": format(context.trace_id, "032x"), "span_id": format(context.span_id, "016x")}


def log_event(logger: logging.Logger, level: int, message: str, **fields) -> None:
    """Log a message with structured fields (shown as JSON keys or key=value)."""
    logger.log(level, message, extra={"fields": fields})


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "service": self.service,
            "message": record.getMessage(),
        }
        for key, value in (getattr(record, "fields", None) or {}).items():
            if key not in _BASE_KEYS:
                entry[key] = value
        # Lets Grafana jump from a log line to its trace in Tempo (Stage 16).
        entry.update(current_trace_ids())
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def __init__(self):
        super().__init__("%(asctime)s %(levelname)s %(name)s %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        fields = getattr(record, "fields", None)
        if fields:
            text += " " + " ".join(f"{k}={v}" for k, v in fields.items())
        return text


class AccessLogFilter(logging.Filter):
    """Drops uvicorn access lines for excluded paths and adds request fields."""

    def __init__(self, exclude_paths):
        super().__init__()
        self.exclude_paths = tuple(p for p in exclude_paths if p)

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not (isinstance(args, tuple) and len(args) == 5):
            return True
        client, method, full_path, _http_version, status = args
        path = str(full_path).split("?", 1)[0]
        for excluded in self.exclude_paths:
            if path == excluded or path.startswith(excluded.rstrip("/") + "/"):
                return False
        fields = dict(getattr(record, "fields", None) or {})
        fields.update(
            {"event": "http_access", "client": client, "method": method, "path": path, "status": status}
        )
        record.fields = fields
        return True


def _exclude_paths() -> list[str]:
    raw = os.getenv("LOG_EXCLUDE_PATHS", "/health,/metrics")
    return [p.strip() for p in raw.split(",") if p.strip()]


def _replace_own_handler(logger: logging.Logger, handler: logging.Handler, keep_others: bool) -> None:
    """Remove handlers added by an earlier setup_logging() call, then add the new one."""
    for old in list(logger.handlers):
        if getattr(old, "_json_logging", False) or not keep_others:
            logger.removeHandler(old)
    logger.addHandler(handler)


def setup_logging(service: str) -> None:
    """Configure logging for one service. Safe to call more than once."""
    log_format = os.getenv("LOG_FORMAT", "text").strip().lower()
    level = os.getenv("LOG_LEVEL", "INFO").strip().upper()

    formatter = JsonFormatter(service) if log_format == "json" else TextFormatter()

    def new_handler() -> logging.Handler:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(formatter)
        handler._json_logging = True  # marks handlers created here
        return handler

    root = logging.getLogger()
    root.setLevel(level)
    # Keep handlers added by others (e.g. pytest), replace only our own.
    _replace_own_handler(root, new_handler(), keep_others=True)

    # httpx logs every request at INFO; keep only warnings and errors.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    # uvicorn installs its own handlers before the app is imported.
    access = logging.getLogger("uvicorn.access")
    for old_filter in [f for f in access.filters if isinstance(f, AccessLogFilter)]:
        access.removeFilter(old_filter)
    access.addFilter(AccessLogFilter(_exclude_paths()))

    if log_format == "json":
        # Route uvicorn's own lines through the JSON formatter as well.
        for name in ("uvicorn", "uvicorn.access"):
            _replace_own_handler(logging.getLogger(name), new_handler(), keep_others=False)
