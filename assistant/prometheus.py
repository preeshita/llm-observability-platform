"""Small read-only Prometheus client used by the assistant."""

import math

import httpx


class PrometheusError(Exception):
    """Prometheus could not be reached or returned an error."""


def instant(client: httpx.Client, base_url: str, query: str) -> list[tuple[dict, float]]:
    """Run an instant PromQL query. Returns [(labels, value)] with NaN/inf values removed."""
    try:
        response = client.get(base_url.rstrip("/") + "/api/v1/query", params={"query": query})
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PrometheusError(f"query failed: {exc}") from exc
    if body.get("status") != "success":
        raise PrometheusError(str(body.get("error")))
    out = []
    for series in body.get("data", {}).get("result", []):
        value = float(series["value"][1])
        if math.isfinite(value):
            out.append((series.get("metric", {}), value))
    return out


def single(client: httpx.Client, base_url: str, query: str) -> float | None:
    """First value of an instant query, or None when there is no data."""
    result = instant(client, base_url, query)
    return result[0][1] if result else None


def alerts(client: httpx.Client, base_url: str) -> list[dict]:
    """Pending and firing alerts from Prometheus."""
    try:
        response = client.get(base_url.rstrip("/") + "/api/v1/alerts")
        response.raise_for_status()
        return response.json().get("data", {}).get("alerts", [])
    except (httpx.HTTPError, ValueError) as exc:
        raise PrometheusError(f"alerts query failed: {exc}") from exc
