"""
Tests for the anomaly detection service (Stage 12.3.2).
Prometheus is simulated with httpx.MockTransport; no real Prometheus is needed.
"""

import httpx
import pytest

from anomaly_detector.config import METRICS, Settings
from anomaly_detector.prometheus_api import PrometheusQueryError, query_range
from anomaly_detector.service import run_once, split_history

NOW = 1_800_000_000.0

SETTINGS = Settings(
    prometheus_url="http://fake-prometheus:9090",
    baseline_hours=6,
    step_seconds=60,
    exclude_recent_minutes=5,
    threshold=3.5,
    min_samples=30,
    interval_seconds=60,
    port=9105,
)


def series(values, end=NOW, step=60):
    """Build Prometheus-style [[ts, "value"], ...] ending at `end`."""
    start = end - step * (len(values) - 1)
    return [[start + i * step, str(v)] for i, v in enumerate(values)]


def prom_response(values):
    return httpx.Response(200, json={
        "status": "success",
        "data": {"resultType": "matrix", "result": [{"metric": {}, "values": series(values)}]},
    })


def client_for(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# ---------- query_range ----------

def test_query_range_parses_values_and_nan():
    def handler(request):
        assert request.url.path == "/api/v1/query_range"
        assert request.url.params["query"] == "up"
        return prom_response([1, "NaN", 3])

    points = query_range(client_for(handler), "http://fake-prometheus:9090", "up", 0, NOW, 60)
    values = [v for _, v in points]
    assert values[0] == 1.0 and values[2] == 3.0
    assert values[1] != values[1]  # NaN


def test_query_range_empty_result():
    def handler(request):
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})

    assert query_range(client_for(handler), "http://x", "up", 0, NOW, 60) == []


def test_query_range_unreachable_raises():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(PrometheusQueryError):
        query_range(client_for(handler), "http://x", "up", 0, NOW, 60)


def test_query_range_prometheus_error_raises():
    def handler(request):
        return httpx.Response(400, json={"status": "error", "error": "bad query"})

    with pytest.raises(PrometheusQueryError):
        query_range(client_for(handler), "http://x", "up", 0, NOW, 60)


# ---------- split_history ----------

def test_split_history_excludes_recent_points():
    points = [(NOW - 600, 1.0), (NOW - 400, 2.0), (NOW - 120, 50.0), (NOW, 60.0)]
    history, current = split_history(points, NOW, exclude_recent_minutes=5)
    assert history == [1.0, 2.0]   # the last 5 minutes are not part of "normal"
    assert current == 60.0


def test_split_history_empty():
    assert split_history([], NOW, 5) == ([], None)


# ---------- run_once ----------

def test_run_once_flags_spike_and_not_normal_metrics():
    normal = [25.0, 24.0, 26.0, 25.5, 24.5] * 20  # 100 points
    spike = normal[:-1] + [80.0]

    def handler(request):
        query = request.url.params["query"]
        if "llm_request_latency_seconds_bucket" in query:
            return prom_response(spike)
        return prom_response(normal)

    results = {r.metric: r for r in run_once(client_for(handler), SETTINGS, now=NOW)}

    assert len(results) == len(METRICS)
    assert results["p95_latency_seconds"].is_anomaly is True
    assert results["app_cpu_cores"].is_anomaly is False


def test_run_once_handles_prometheus_down():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    results = run_once(client_for(handler), SETTINGS, now=NOW)
    assert all(r.data_available is False for r in results)
    assert all(r.is_anomaly is False for r in results)


def test_run_once_no_traffic_reports_no_data():
    def handler(request):
        return prom_response(["NaN"] * 100)

    results = run_once(client_for(handler), SETTINGS, now=NOW)
    assert all(r.data_available is False for r in results)
