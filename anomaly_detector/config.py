"""
Which metrics the anomaly detector watches, and its settings.

Each MetricSpec is one PromQL query that returns a single time series.
direction: "high" = only unusually high values are anomalies.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class MetricSpec:
    name: str
    query: str
    direction: str
    description: str


METRICS = [
    MetricSpec(
        "p95_latency_seconds",
        'histogram_quantile(0.95, sum by (le) (rate(llm_request_latency_seconds_bucket[5m])))',
        "high",
        "P95 request latency of the LLM API",
    ),
    MetricSpec(
        "error_ratio",
        'sum(rate(llm_requests_total{status="error"}[5m])) / sum(rate(llm_requests_total[5m]))',
        "high",
        "Share of failed requests",
    ),
    MetricSpec(
        "request_rate",
        'sum(rate(llm_requests_total[5m]))',
        "high",
        "Requests per second",
    ),
    MetricSpec(
        "output_tokens_per_request",
        'sum(rate(llm_tokens_total{token_type="output"}[5m])) / sum(rate(llm_requests_total{status="success"}[5m]))',
        "high",
        "Average generated tokens per successful request",
    ),
    MetricSpec(
        "cost_usd_per_hour",
        'sum(rate(llm_cost_usd_total[5m])) * 3600',
        "high",
        "Calculated API cost rate (hosted providers only)",
    ),
    MetricSpec(
        "app_cpu_cores",
        'sum(rate(container_cpu_usage_seconds_total{namespace="default", container="llm-app"}[5m]))',
        "high",
        "CPU used by all application Pods",
    ),
    MetricSpec(
        "app_memory_bytes",
        'sum(container_memory_working_set_bytes{namespace="default", container="llm-app"})',
        "high",
        "Memory working set of all application Pods",
    ),
]


@dataclass(frozen=True)
class Settings:
    prometheus_url: str
    baseline_hours: float
    step_seconds: int
    exclude_recent_minutes: int
    threshold: float
    min_samples: int
    interval_seconds: int
    port: int


def load_settings() -> Settings:
    return Settings(
        # Local default: Kubernetes Prometheus NodePort.
        # Inside Kubernetes: http://prometheus-service.monitoring.svc.cluster.local:9090
        prometheus_url=os.getenv("PROMETHEUS_URL", "http://localhost:30090"),
        baseline_hours=float(os.getenv("ANOMALY_BASELINE_HOURS", "6")),
        step_seconds=int(os.getenv("ANOMALY_STEP_SECONDS", "60")),
        # Keep the most recent minutes out of the baseline, so an ongoing
        # anomaly does not quickly become part of "normal".
        exclude_recent_minutes=int(os.getenv("ANOMALY_EXCLUDE_RECENT_MINUTES", "5")),
        threshold=float(os.getenv("ANOMALY_THRESHOLD", "3.5")),
        min_samples=int(os.getenv("ANOMALY_MIN_SAMPLES", "30")),
        interval_seconds=int(os.getenv("ANOMALY_INTERVAL_SECONDS", "60")),
        port=int(os.getenv("ANOMALY_PORT", "9105")),
    )
