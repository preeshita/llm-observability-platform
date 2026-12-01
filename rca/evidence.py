"""
Evidence collection for root-cause analysis (Stage 12.4.1).

This module uses NO AI. It collects facts from monitoring systems:
  - firing and pending alerts (Prometheus)
  - flagged anomalies (anomaly detector metrics in Prometheus)
  - key application and Kubernetes metrics (Prometheus, kube-state-metrics)
  - whether the LLM backend (Ollama) answers

Every fact gets an ID (E1, E2, ...). The LLM may only refer to these IDs,
which lets us check that every suggested cause is backed by real data.
"""

import math
import os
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


def collect_evidence(
    client: httpx.Client,
    prometheus_url: str,
    llm_backend_url: str | None = None,
) -> EvidenceBundle:
    """Collect all facts. Never raises: failed sources are listed in bundle.errors."""
    bundle = EvidenceBundle()
    _collect_alerts(client, prometheus_url, bundle)
    _collect_metrics(client, prometheus_url, bundle)
    if llm_backend_url:
        _check_llm_backend(client, llm_backend_url, bundle)
    add_observations(bundle)
    return bundle


def default_settings() -> tuple[str, str | None]:
    """(prometheus_url, llm_backend_url) from the environment."""
    prometheus_url = os.getenv("PROMETHEUS_URL", "http://localhost:30090")
    backend = os.getenv("RCA_LLM_BACKEND_CHECK_URL", os.getenv("OLLAMA_BASE_URL", "")).strip() or None
    return prometheus_url, backend


if __name__ == "__main__":
    # Local check: python -m rca.evidence
    prom, backend = default_settings()
    print(collect_evidence(httpx.Client(timeout=15), prom, backend or "http://localhost:11434").as_text())
