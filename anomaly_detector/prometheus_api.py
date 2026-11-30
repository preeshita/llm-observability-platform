"""Minimal client for the Prometheus HTTP API (range queries)."""

import httpx


class PrometheusQueryError(Exception):
    """Raised when Prometheus cannot be reached or returns an error."""


def query_range(
    client: httpx.Client,
    base_url: str,
    query: str,
    start: float,
    end: float,
    step_seconds: int,
) -> list[tuple[float, float]]:
    """
    Run a PromQL range query and return [(timestamp, value), ...] for the
    first series. Returns [] when the query has no data.
    "NaN" values are kept as float('nan') and filtered later by the detector.
    """
    try:
        response = client.get(
            base_url.rstrip("/") + "/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "step": step_seconds},
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PrometheusQueryError(f"Prometheus query failed: {exc}") from exc

    if body.get("status") != "success":
        raise PrometheusQueryError(f"Prometheus returned an error: {body.get('error')}")

    results = body.get("data", {}).get("result", [])
    if not results:
        return []
    return [(float(ts), float(value)) for ts, value in results[0].get("values", [])]
