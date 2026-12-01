"""Tests for RCA evidence collection (Stage 12.4.1). Prometheus is faked with httpx.MockTransport."""

import httpx

from rca.evidence import collect_evidence

PROM = "http://fake-prometheus:9090"


def vector(*samples):
    """samples: (labels_dict, value)"""
    return httpx.Response(200, json={"status": "success", "data": {
        "resultType": "vector",
        "result": [{"metric": labels, "value": [1800000000, str(v)]} for labels, v in samples],
    }})


def make_handler(alerts=None, values=None, fail_all=False):
    values = values or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if fail_all:
            raise httpx.ConnectError("refused", request=request)
        if request.url.host == "fake-ollama":
            return httpx.Response(200, text="Ollama is running")
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": "success", "data": {"alerts": alerts or []}})
        query = request.url.params["query"]
        for key, samples in values.items():
            if key in query:
                return vector(*samples)
        return vector()
    return handler


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_collects_alerts_metrics_and_backend_check():
    alerts = [{
        "labels": {"alertname": "LLMMetricAnomaly", "severity": "warning", "metric": "app_cpu_cores"},
        "annotations": {"summary": "Anomaly detected in app_cpu_cores"},
        "state": "firing",
        "activeAt": "2026-11-30T17:00:00Z",
    }]
    values = {
        "llm_request_latency_seconds_bucket": [({}, 54.2)],
        "sum by (pod) (rate(container_cpu": [({"pod": "llm-app-a"}, 0.51), ({"pod": "llm-app-b"}, 0.01)],
        "llm_anomaly_score": [({"metric": "app_cpu_cores"}, 209.6)],
    }
    bundle = collect_evidence(client(make_handler(alerts, values)), PROM, "http://fake-ollama:11434")
    text = bundle.as_text()

    assert "alert LLMMetricAnomaly = firing" in text
    assert "metric=app_cpu_cores" in text
    assert "p95_latency_5m = 54.2 s" in text
    assert "pod_cpu [llm-app-a] = 0.510 cores" in text
    assert "anomaly_score [app_cpu_cores] = 209.6" in text
    assert "llm_backend_reachable = yes" in text
    # IDs are unique and sequential
    ids = [e.id for e in bundle.items]
    assert ids == [f"E{i}" for i in range(1, len(ids) + 1)]
    assert bundle.errors == []


def test_no_alerts_and_no_traffic():
    bundle = collect_evidence(client(make_handler()), PROM)
    text = bundle.as_text()
    assert "active_alerts = none" in text
    assert "p95_latency_5m = no data" in text
    assert "pod_restarts_30m = none" in text
    assert "anomaly_score = none" in text


def test_prometheus_down_is_reported_not_raised():
    bundle = collect_evidence(client(make_handler(fail_all=True)), PROM, "http://fake-ollama:11434")
    assert len(bundle.errors) > 0
    assert any("Prometheus alerts" in e for e in bundle.errors)
    # The backend check is also a fact: unreachable
    assert any(e.name == "llm_backend_reachable" and e.value == "NO" for e in bundle.items)


def test_rule_based_observations_from_cpu_test_scenario():
    alerts = [
        {"labels": {"alertname": "LLMMetricAnomaly", "severity": "warning", "metric": "app_cpu_cores"},
         "annotations": {}, "state": "pending", "activeAt": "x"},
    ]
    values = {
        "sum by (pod) (rate(container_cpu": [({"pod": "llm-app-busy"}, 0.321), ({"pod": "llm-app-b"}, 0.012),
                                              ({"pod": "llm-app-c"}, 0.033)],
        "status_current_replicas": [({}, 5)],
        "spec_max_replicas": [({}, 5)],
        "kube_deployment_spec_replicas": [({}, 5)],
        "kube_deployment_status_replicas_available": [({}, 5)],
        "llm_anomaly_score": [({"metric": "app_cpu_cores"}, 174.8), ({"metric": "app_memory_bytes"}, 56146.1)],
    }
    bundle = collect_evidence(client(make_handler(alerts, values)), PROM)
    obs = {e.name: e.value for e in bundle.items if e.source == "observation"}

    assert "LLMMetricAnomaly (pending, metric=app_cpu_cores)" in obs["active_alerts_summary"]
    assert obs["cpu_concentrated_in_one_pod"].startswith("pod llm-app-busy uses 88% of application CPU")
    assert obs["hpa_at_maximum"] == "HPA is at its maximum (5 of 5 replicas)"
    assert obs["anomalous_metrics"] == "app_cpu_cores, app_memory_bytes"
    assert "replicas_missing" not in obs
    # Huge robust z-scores are shown simply
    assert "anomaly_score [app_memory_bytes] = >1000 (extreme)" in bundle.as_text()


def test_no_observations_when_idle():
    bundle = collect_evidence(client(make_handler()), PROM)
    assert [e for e in bundle.items if e.source == "observation"] == []
