"""
Evidence collection for root-cause analysis (Stage 12.4.1).

This module uses NO AI. It collects facts from monitoring systems:
  - firing and pending alerts (Prometheus)
  - flagged anomalies (anomaly detector metrics in Prometheus)
  - key application and Kubernetes metrics (Prometheus, kube-state-metrics)
  - whether the LLM backend (Ollama) answers
  - recent failed requests and warnings from the logs (Loki, Stage 15.6)

Every fact gets an ID (E1, E2, ...). The LLM may only refer to these IDs,
which lets us check that every suggested cause is backed by real data.
"""

import json
import math
import os
import time
from dataclasses import dataclass, field

import httpx


@dataclass
class Evidence:
    id: str
    source: str        # where the fact came from, e.g. "prometheus:alerts"
    name: str          # short name, e.g. "p95_latency_seconds"
    value: str         # human-readable value, e.g. "54.2 s"
    detail: str = ""   # extra context, e.g. the PromQL query or labels
    number: float | None = None   # raw numeric value, used for computed observations


@dataclass
class EvidenceBundle:
    items: list[Evidence] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)   # sources that could not be read
    alerts: list = field(default_factory=list)        # (name, state, labels) for observations

    def add(self, source: str, name: str, value: str, detail: str = "", number: float | None = None) -> None:
        self.items.append(Evidence(f"E{len(self.items) + 1}", source, name, value, detail, number))

    def get(self, name: str) -> Evidence | None:
        return next((e for e in self.items if e.name == name), None)

    def starting_with(self, prefix: str) -> list[Evidence]:
        return [e for e in self.items if e.name.startswith(prefix)]

    def ids(self) -> set[str]:
        return {item.id for item in self.items}

    def as_text(self) -> str:
        """Plain-text list given to the LLM."""
        lines = [f"[{e.id}] ({e.source}) {e.name} = {e.value}" + (f" | {e.detail}" if e.detail else "")
                 for e in self.items]
        if self.errors:
            lines.append("Data sources that could not be read: " + "; ".join(self.errors))
        return "\n".join(lines)


# Instant PromQL queries: (name, query, formatter for the value)
def _seconds(v: float) -> str:
    return f"{v:.1f} s"


def _percent(v: float) -> str:
    return f"{v * 100:.1f} %"


def _per_second(v: float) -> str:
    return f"{v:.3f} req/s"


def _cores(v: float) -> str:
    return f"{v:.3f} cores"


def _mib(v: float) -> str:
    return f"{v / 1024 / 1024:.0f} MiB"


def _number(v: float) -> str:
    return f"{v:.0f}"


def _score(v: float) -> str:
    # Very stable metrics (tiny MAD) can give huge scores; show them simply.
    shown = f"{v:.1f}" if abs(v) < 1000 else ">1000 (extreme)"
    return f"{shown} (anomaly threshold 3.5)"


SINGLE_VALUE_QUERIES = [
    ("p95_latency_5m", 'histogram_quantile(0.95, sum by (le) (rate(llm_request_latency_seconds_bucket[5m])))', _seconds),
    ("error_ratio_5m", 'sum(rate(llm_requests_total{status="error"}[5m])) / sum(rate(llm_requests_total[5m]))', _percent),
    ("request_rate_5m", 'sum(rate(llm_requests_total[5m]))', _per_second),
    ("app_cpu_total", 'sum(rate(container_cpu_usage_seconds_total{namespace="default", container="llm-app"}[5m]))', _cores),
    ("app_memory_total", 'sum(container_memory_working_set_bytes{namespace="default", container="llm-app"})', _mib),
    ("replicas_desired", 'sum(kube_deployment_spec_replicas{namespace="default", deployment="llm-app"})', _number),
    ("replicas_available", 'sum(kube_deployment_status_replicas_available{namespace="default", deployment="llm-app"})', _number),
    ("hpa_current_replicas", 'sum(kube_horizontalpodautoscaler_status_current_replicas{namespace="default"})', _number),
    ("hpa_max_replicas", 'sum(kube_horizontalpodautoscaler_spec_max_replicas{namespace="default"})', _number),
]

# Queries that return one value per Pod (or per metric): (name, query, label, formatter)
MULTI_VALUE_QUERIES = [
    ("pod_cpu", 'sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="default", container="llm-app"}[5m]))', "pod", _cores),
    ("pod_memory", 'sum by (pod) (container_memory_working_set_bytes{namespace="default", container="llm-app"})', "pod", _mib),
    ("pod_restarts_30m", 'sum by (pod) (increase(kube_pod_container_status_restarts_total{namespace="default", container="llm-app"}[30m])) > 0', "pod", _number),
    ("anomaly_score", 'llm_anomaly_score and on (metric) (llm_anomaly_detected == 1)', "metric", _score),
]


def _instant_query(client: httpx.Client, prometheus_url: str, query: str) -> list[dict]:
    response = client.get(prometheus_url.rstrip("/") + "/api/v1/query", params={"query": query})
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise ValueError(body.get("error", "unknown Prometheus error"))
    return body.get("data", {}).get("result", [])


def _collect_alerts(client: httpx.Client, prometheus_url: str, bundle: EvidenceBundle) -> None:
    try:
        response = client.get(prometheus_url.rstrip("/") + "/api/v1/alerts")
        response.raise_for_status()
        alerts = response.json().get("data", {}).get("alerts", [])
    except (httpx.HTTPError, ValueError) as exc:
        bundle.errors.append(f"Prometheus alerts: {exc}")
        return

    if not alerts:
        bundle.add("prometheus:alerts", "active_alerts", "none")
        return
    for alert in alerts:
        labels = alert.get("labels", {})
        extra = {k: v for k, v in labels.items() if k not in ("alertname", "severity")}
        detail = f"severity={labels.get('severity', '?')}, since={alert.get('activeAt', '?')}"
        if extra:
            detail += ", labels=" + ", ".join(f"{k}={v}" for k, v in sorted(extra.items()))
        summary = alert.get("annotations", {}).get("summary")
        if summary:
            detail += f", summary={summary}"
        bundle.add("prometheus:alerts", f"alert {labels.get('alertname', '?')}",
                   alert.get("state", "?"), detail)
        bundle.alerts.append((labels.get("alertname", "?"), alert.get("state", "?"), extra))


def _collect_metrics(client: httpx.Client, prometheus_url: str, bundle: EvidenceBundle) -> None:
    for name, query, fmt in SINGLE_VALUE_QUERIES:
        try:
            result = _instant_query(client, prometheus_url, query)
        except (httpx.HTTPError, ValueError) as exc:
            bundle.errors.append(f"{name}: {exc}")
            continue
        value = float(result[0]["value"][1]) if result else float("nan")
        if math.isfinite(value):
            bundle.add("prometheus:query", name, fmt(value), number=value)
        else:
            bundle.add("prometheus:query", name, "no data (no traffic or metric missing)")

    for name, query, label, fmt in MULTI_VALUE_QUERIES:
        try:
            result = _instant_query(client, prometheus_url, query)
        except (httpx.HTTPError, ValueError) as exc:
            bundle.errors.append(f"{name}: {exc}")
            continue
        if not result and name in ("pod_restarts_30m", "anomaly_score"):
            bundle.add("prometheus:query", name, "none")
            continue
        for series in result:
            value = float(series["value"][1])
            if math.isfinite(value):
                bundle.add("prometheus:query", f"{name} [{series['metric'].get(label, '?')}]", fmt(value),
                           number=value)


# ---- Loki (Stage 15.6) ----
# Only the services that write structured JSON logs (Stage 15.5) are searched.
LOG_WINDOW = "10m"
JSON_APPS = "llm-app|rca-service|anomaly-detector"
LOG_ERROR_QUERY = (
    'sum by (error_type) (count_over_time({app="llm-app"} | json '
    '| event="llm_request" | status="error" [' + LOG_WINDOW + ']))'
)
LOG_WARNING_QUERY = (
    'sum by (app) (count_over_time({app=~"' + JSON_APPS + '"} | json '
    '| level=~"warning|error|critical" [' + LOG_WINDOW + ']))'
)
LOG_RECENT_ERRORS_QUERY = '{app="llm-app"} | json | event="llm_request" | status="error"'
RECENT_ERROR_LINES = 3


def _loki_get(client: httpx.Client, loki_url: str, path: str, params: dict) -> dict:
    response = client.get(loki_url.rstrip("/") + path, params=params)
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise ValueError(body.get("error", "unknown Loki error"))
    return body.get("data", {})


def _short_log_line(line: str) -> str:
    """One failed-request log line as a short text, e.g. 'LLMProviderTimeout, HTTP 504, 120.9 s'."""
    try:
        entry = json.loads(line)
    except ValueError:
        return line[:200]
    parts = [str(entry.get("error_type", "?")), f"HTTP {entry.get('http_status', '?')}"]
    if entry.get("latency_seconds") is not None:
        parts.append(f"{entry['latency_seconds']} s")
    if entry.get("ts"):
        parts.append(f"at {entry['ts']}")
    return ", ".join(parts)


def _collect_logs(client: httpx.Client, loki_url: str, bundle: EvidenceBundle, now: float) -> None:
    # 1. Failed /ask requests by error type
    try:
        result = _loki_get(client, loki_url, "/loki/api/v1/query", {"query": LOG_ERROR_QUERY}).get("result", [])
    except (httpx.HTTPError, ValueError) as exc:
        bundle.errors.append(f"Loki: {exc}")
        return  # Loki is not reachable; skip the other log queries
    counts = [(s["metric"].get("error_type", "?"), float(s["value"][1])) for s in result]
    counts = [(name, n) for name, n in counts if math.isfinite(n) and n > 0]
    if counts:
        for error_type, n in sorted(counts):
            bundle.add("loki:logs", f"failed_requests_{LOG_WINDOW} [{error_type}]", f"{n:.0f}",
                       "llm-app log lines with event=llm_request, status=error", number=n)
    else:
        bundle.add("loki:logs", f"failed_requests_{LOG_WINDOW}", "none")

    # 2. Warning and error lines per service
    try:
        result = _loki_get(client, loki_url, "/loki/api/v1/query", {"query": LOG_WARNING_QUERY}).get("result", [])
    except (httpx.HTTPError, ValueError) as exc:
        bundle.errors.append(f"Loki warnings: {exc}")
        result = []
    for series in result:
        n = float(series["value"][1])
        if math.isfinite(n) and n > 0:
            bundle.add("loki:logs", f"warning_log_lines_{LOG_WINDOW} [{series['metric'].get('app', '?')}]",
                       f"{n:.0f}", "log lines with level warning, error or critical", number=n)

    # 3. The most recent failed requests (only when there are any)
    if not counts:
        return
    params = {
        "query": LOG_RECENT_ERRORS_QUERY,
        "limit": RECENT_ERROR_LINES,
        "direction": "backward",
        "start": str(int((now - 600) * 1e9)),
        "end": str(int(now * 1e9)),
    }
    try:
        streams = _loki_get(client, loki_url, "/loki/api/v1/query_range", params).get("result", [])
    except (httpx.HTTPError, ValueError) as exc:
        bundle.errors.append(f"Loki recent errors: {exc}")
        return
    lines = sorted((v for s in streams for v in s.get("values", [])), key=lambda v: int(v[0]), reverse=True)
    for _ts, line in lines[:RECENT_ERROR_LINES]:
        bundle.add("loki:logs", "recent_failed_request", _short_log_line(line))


def _check_llm_backend(client: httpx.Client, url: str, bundle: EvidenceBundle) -> None:
    try:
        response = client.get(url, timeout=5)
        bundle.add("http-check", "llm_backend_reachable", f"yes (HTTP {response.status_code})", url)
    except httpx.HTTPError as exc:
        bundle.add("http-check", "llm_backend_reachable", "NO", f"{url}: {type(exc).__name__}")


def add_observations(bundle: EvidenceBundle) -> None:
    """
    Simple, rule-based observations computed from the collected facts (no AI).
    They point the reader - and the LLM - at the most important facts.
    Each observation names the facts it was computed from.
    """
    def ids(*items):
        return ", ".join(e.id for e in items if e is not None)

    # 1. Active alerts
    active = [(name, state, labels) for name, state, labels in bundle.alerts]
    if active:
        parts = [f"{name} ({state}" + (", " + ", ".join(f"{k}={v}" for k, v in sorted(labels.items())) if labels else "") + ")"
                 for name, state, labels in active]
        bundle.add("observation", "active_alerts_summary", f"{len(active)} active: " + "; ".join(parts),
                   f"from alert facts")

    # 2. One pod using most of the application CPU
    pods = [e for e in bundle.starting_with("pod_cpu [") if e.number is not None]
    total = sum(e.number for e in pods)
    if len(pods) > 1 and total > 0.05:
        busiest = max(pods, key=lambda e: e.number)
        share = busiest.number / total
        if share > 0.5:
            pod = busiest.name[len("pod_cpu ["):-1]
            bundle.add("observation", "cpu_concentrated_in_one_pod",
                       f"pod {pod} uses {share * 100:.0f}% of application CPU "
                       f"({busiest.number:.3f} of {total:.3f} cores)",
                       f"from {ids(*pods)}")

    # 3. Autoscaler at its maximum
    current, maximum = bundle.get("hpa_current_replicas"), bundle.get("hpa_max_replicas")
    if current and maximum and current.number is not None and maximum.number is not None \
            and current.number >= maximum.number:
        bundle.add("observation", "hpa_at_maximum",
                   f"HPA is at its maximum ({current.number:.0f} of {maximum.number:.0f} replicas)",
                   f"from {ids(current, maximum)}")

    # 4. Fewer replicas available than desired
    desired, available = bundle.get("replicas_desired"), bundle.get("replicas_available")
    if desired and available and desired.number is not None and available.number is not None \
            and available.number < desired.number:
        bundle.add("observation", "replicas_missing",
                   f"only {available.number:.0f} of {desired.number:.0f} replicas available",
                   f"from {ids(desired, available)}")

    # 5. Restarts and anomalies
    restarts = [e for e in bundle.starting_with("pod_restarts_30m [")]
    if restarts:
        bundle.add("observation", "pods_restarted", f"{len(restarts)} pod(s) restarted in the last 30 minutes",
                   f"from {ids(*restarts)}")
    anomalies = bundle.starting_with("anomaly_score [")
    if anomalies:
        names = [e.name[len("anomaly_score ["):-1] for e in anomalies]
        bundle.add("observation", "anomalous_metrics", ", ".join(names), f"from {ids(*anomalies)}")

    # 6. LLM backend unreachable
    backend = bundle.get("llm_backend_reachable")
    if backend and backend.value == "NO":
        bundle.add("observation", "llm_backend_down", "the LLM backend (Ollama) is not reachable",
                   f"from {backend.id}")

    # 7. Failed requests seen in the logs (Stage 15.6)
    failed = [e for e in bundle.starting_with("failed_requests_") if e.number]
    if failed:
        total_failed = sum(e.number for e in failed)
        by_type = ", ".join(f"{e.name.split('[', 1)[1][:-1]}: {e.number:.0f}" for e in failed)
        bundle.add("observation", "failed_requests_in_logs",
                   f"{total_failed:.0f} failed request(s) in the last {LOG_WINDOW} ({by_type})",
                   f"from {ids(*failed)}")
        timeouts = [e for e in failed if e.name.endswith("[LLMProviderTimeout]")]
        if timeouts and backend and backend.value.startswith("yes"):
            bundle.add("observation", "timeouts_while_backend_up",
                       "requests time out although the LLM backend answers: likely slow inference "
                       "(model loading after a restart, long answers or overload), not an outage",
                       f"from {ids(*timeouts, backend)}")


def collect_evidence(
    client: httpx.Client,
    prometheus_url: str,
    llm_backend_url: str | None = None,
    loki_url: str | None = None,
    now: float | None = None,
) -> EvidenceBundle:
    """Collect all facts. Never raises: failed sources are listed in bundle.errors."""
    bundle = EvidenceBundle()
    _collect_alerts(client, prometheus_url, bundle)
    _collect_metrics(client, prometheus_url, bundle)
    if llm_backend_url:
        _check_llm_backend(client, llm_backend_url, bundle)
    if loki_url:
        _collect_logs(client, loki_url, bundle, now if now is not None else time.time())
    add_observations(bundle)
    return bundle


def default_settings() -> tuple[str, str | None]:
    """(prometheus_url, llm_backend_url) from the environment."""
    prometheus_url = os.getenv("PROMETHEUS_URL", "http://localhost:30090")
    backend = os.getenv("RCA_LLM_BACKEND_CHECK_URL", os.getenv("OLLAMA_BASE_URL", "")).strip() or None
    return prometheus_url, backend


def loki_url_from_env() -> str | None:
    """Loki base URL (LOKI_URL), or None when logs should not be used."""
    return os.getenv("LOKI_URL", "").strip() or None


if __name__ == "__main__":
    # Local check: python -m rca.evidence   (set LOKI_URL=http://localhost:31100 to include logs)
    prom, backend = default_settings()
    print(collect_evidence(httpx.Client(timeout=15), prom, backend or "http://localhost:11434",
                           loki_url_from_env()).as_text())
