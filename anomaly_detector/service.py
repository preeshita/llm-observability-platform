"""
Anomaly detection service (Stage 12.3.2).

Every interval it:
  1. Queries Prometheus for each metric over the baseline window
  2. Splits the data into history (baseline) and the current (latest) value
  3. Runs the robust z-score detector
  4. Publishes the results as Prometheus metrics on its own /metrics endpoint

Run once and print a table (local check):
    python -m anomaly_detector.service --once
Run continuously (exposes http://localhost:9105/metrics):
    python -m anomaly_detector.service
"""

import argparse
import logging
import math
import time

import httpx
from prometheus_client import Counter, Gauge, start_http_server

from anomaly_detector.config import METRICS, MetricSpec, Settings, load_settings
from anomaly_detector.detector import AnomalyResult, evaluate
from anomaly_detector.prometheus_api import PrometheusQueryError, query_range
from json_logging import log_event, setup_logging

log = logging.getLogger("anomaly_detector")

ANOMALY_SCORE = Gauge(
    "llm_anomaly_score", "Robust z-score of the current value (NaN when not enough data)", ["metric"]
)
ANOMALY_DETECTED = Gauge(
    "llm_anomaly_detected", "1 if the current value is anomalous, otherwise 0", ["metric"]
)
DATA_AVAILABLE = Gauge(
    "llm_anomaly_data_available", "1 if there was enough data to evaluate, otherwise 0", ["metric"]
)
CURRENT_VALUE = Gauge(
    "llm_anomaly_current_value", "Latest value of the watched metric", ["metric"]
)
BASELINE_MEDIAN = Gauge(
    "llm_anomaly_baseline_median", "Median of the baseline window (what is normal)", ["metric"]
)
LAST_RUN = Gauge(
    "llm_anomaly_last_run_timestamp_seconds", "Unix time of the last completed detection run"
)
QUERY_ERRORS = Counter(
    "llm_anomaly_query_errors_total", "Failed Prometheus queries", ["metric"]
)


def split_history(
    points: list[tuple[float, float]], now: float, exclude_recent_minutes: int
) -> tuple[list[float], float | None]:
    """
    current  = the latest point
    history  = points older than (now - exclude_recent_minutes)
    """
    if not points:
        return [], None
    cutoff = now - exclude_recent_minutes * 60
    history = [value for ts, value in points if ts < cutoff]
    current = points[-1][1]
    return history, current


def evaluate_metric(
    client: httpx.Client, settings: Settings, spec: MetricSpec, now: float
) -> AnomalyResult:
    start = now - settings.baseline_hours * 3600
    points = query_range(client, settings.prometheus_url, spec.query, start, now, settings.step_seconds)
    history, current = split_history(points, now, settings.exclude_recent_minutes)
    return evaluate(
        spec.name,
        history,
        current,
        threshold=settings.threshold,
        min_samples=settings.min_samples,
        direction=spec.direction,
    )


def publish(result: AnomalyResult) -> None:
    nan = float("nan")
    ANOMALY_SCORE.labels(result.metric).set(result.score if result.score is not None else nan)
    ANOMALY_DETECTED.labels(result.metric).set(1 if result.is_anomaly else 0)
    DATA_AVAILABLE.labels(result.metric).set(1 if result.data_available else 0)
    CURRENT_VALUE.labels(result.metric).set(result.current if result.current is not None else nan)
    BASELINE_MEDIAN.labels(result.metric).set(
        result.baseline_median if result.baseline_median is not None else nan
    )


def run_once(client: httpx.Client, settings: Settings, now: float | None = None) -> list[AnomalyResult]:
    now = now if now is not None else time.time()
    results = []
    for spec in METRICS:
        try:
            result = evaluate_metric(client, settings, spec, now)
        except PrometheusQueryError as exc:
            QUERY_ERRORS.labels(spec.name).inc()
            log_event(log, logging.WARNING, f"Prometheus query failed for {spec.name}",
                      event="anomaly_query_error", metric=spec.name, error=str(exc))
            result = AnomalyResult(spec.name, False, None, None, None, False, str(exc))
        publish(result)
        results.append(result)
    LAST_RUN.set(now)
    return results


def print_table(results: list[AnomalyResult]) -> None:
    print(f"{'metric':28} {'data':5} {'anomaly':8} {'score':>8}  details")
    for r in results:
        score = f"{r.score:.2f}" if r.score is not None and math.isfinite(r.score) else "-"
        print(f"{r.metric:28} {'yes' if r.data_available else 'no':5} "
              f"{'YES' if r.is_anomaly else 'no':8} {score:>8}  {r.reason}")


def main() -> None:
    parser = argparse.ArgumentParser(description="LLM metrics anomaly detector")
    parser.add_argument("--once", action="store_true", help="run one detection and print the results")
    args = parser.parse_args()

    settings = load_settings()
    client = httpx.Client(timeout=30)

    if args.once:
        print_table(run_once(client, settings))
        return

    setup_logging("anomaly-detector")
    start_http_server(settings.port)
    log_event(log, logging.INFO,
              f"Anomaly detector running: metrics on port {settings.port}, "
              f"Prometheus {settings.prometheus_url}, every {settings.interval_seconds}s",
              event="anomaly_detector_started", port=settings.port,
              interval_seconds=settings.interval_seconds)
    while True:
        results = run_once(client, settings)
        flagged = [r.metric for r in results if r.is_anomaly]
        log_event(log, logging.WARNING if flagged else logging.INFO,
                  f"run complete; anomalies: {flagged or 'none'}",
                  event="anomaly_run", anomalies=flagged,
                  evaluated=sum(1 for r in results if r.data_available),
                  metrics=len(results))
        time.sleep(settings.interval_seconds)


if __name__ == "__main__":
    main()
