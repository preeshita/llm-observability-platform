"""
Data retrieval for each question type (Stage 12.5.1).

Every handler returns an Answer with:
  headline  - a short answer computed by code from the data (no AI)
  data      - the retrieved values, as readable lines (labelled "Data" to the user)
The LLM explanation is added in a later step and is always labelled separately.
"""

from dataclasses import dataclass, field

import httpx

from assistant import prometheus as prom
from assistant.intents import Intent

APP = 'namespace="default", container="llm-app"'
DEPLOY = 'namespace="default", deployment="llm-app"'


@dataclass
class Answer:
    question: str
    intent: str
    headline: str
    data: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    interpretation: str = ""             # AI explanation (labelled separately)
    interpretation_status: str = "skipped"   # skipped | ok | failed: ...
    unverified_numbers: list[str] = field(default_factory=list)


def _fmt(value: float | None, unit: str = "", digits: int = 2, pct: bool = False) -> str:
    if value is None:
        return "no data"
    if pct:
        return f"{value * 100:.1f} %"
    return f"{value:.{digits}f}{unit}"


def _alert_text(alert: dict) -> str:
    labels = alert.get("labels", {})
    extra = {k: v for k, v in labels.items() if k not in ("alertname", "severity")}
    text = f"{labels.get('alertname', '?')} ({alert.get('state', '?')}, {labels.get('severity', '?')}"
    if extra:
        text += ", " + ", ".join(f"{k}={v}" for k, v in sorted(extra.items()))
    return text + ")"


# ---------------- handlers ----------------

def health(c, url, a):
    firing = [x for x in prom.alerts(c, url) if x.get("state") == "firing"]
    desired = prom.single(c, url, f'sum(kube_deployment_spec_replicas{{{DEPLOY}}})')
    available = prom.single(c, url, f'sum(kube_deployment_status_replicas_available{{{DEPLOY}}})')
    restarts = prom.single(c, url, f'sum(increase(kube_pod_container_status_restarts_total{{{APP}}}[30m]))')
    errors = prom.single(c, url, 'sum(rate(llm_requests_total{status="error"}[5m])) / sum(rate(llm_requests_total[5m]))')
    p95 = prom.single(c, url, 'histogram_quantile(0.95, sum by (le) (rate(llm_request_latency_seconds_bucket[5m])))')
    anomalies = prom.instant(c, url, 'llm_anomaly_detected == 1')

    problems = []
    if firing:
        problems.append(f"{len(firing)} alert(s) firing")
    if desired is not None and available is not None and available < desired:
        problems.append(f"only {available:.0f} of {desired:.0f} replicas available")
    if restarts and restarts >= 1:
        problems.append(f"{restarts:.0f} restart(s) in the last 30 minutes")
    if errors is not None and errors > 0.05:
        problems.append(f"error rate {errors * 100:.1f} %")
    if anomalies:
        problems.append("anomalies in " + ", ".join(l.get("metric", "?") for l, _ in anomalies))

    a.headline = ("Not healthy: " + "; ".join(problems) + ".") if problems else \
        "Healthy: no firing alerts, all replicas available, no recent restarts, no anomalies."
    a.data += [
        "Firing alerts: " + (", ".join(_alert_text(x) for x in firing) or "none"),
        f"Replicas available / desired: {_fmt(available, digits=0)} / {_fmt(desired, digits=0)}",
        f"Restarts (last 30 min): {_fmt(restarts, digits=0)}",
        f"Error rate (5 min): {_fmt(errors, pct=True)}" + (" (no traffic)" if errors is None else ""),
        f"P95 latency (5 min): {_fmt(p95, ' s', 1)}" + (" (no traffic)" if p95 is None else ""),
        "Anomalies: " + (", ".join(l.get("metric", "?") for l, _ in anomalies) or "none"),
    ]


def error_rate(c, url, a):
    ratio = prom.single(c, url, 'sum(rate(llm_requests_total{status="error"}[5m])) / sum(rate(llm_requests_total[5m]))')
    failed_1h = prom.single(c, url, 'sum(increase(llm_requests_total{status="error"}[1h]))')
    total_1h = prom.single(c, url, 'sum(increase(llm_requests_total[1h]))')
    if ratio is None:
        a.headline = "No requests in the last 5 minutes, so there is no current error rate."
    else:
        a.headline = f"The current error rate is {ratio * 100:.1f} % (last 5 minutes)."
    a.data += [
        f"Error rate (5 min): {_fmt(ratio, pct=True)}",
        f"Failed requests (1 h): {_fmt(failed_1h, digits=0)} of {_fmt(total_1h, digits=0)}",
    ]


def _per_pod(c, url, query, unit, scale=1.0, digits=3):
    rows = sorted(prom.instant(c, url, query), key=lambda r: r[1], reverse=True)
    return [(labels.get("pod", "?"), value * scale) for labels, value in rows], unit, digits


def top_cpu_pod(c, url, a):
    rows, unit, digits = _per_pod(c, url, f'sum by (pod) (rate(container_cpu_usage_seconds_total{{{APP}}}[5m]))', " cores")
    if not rows:
        a.headline = "No CPU data for the application Pods."
        return
    total = sum(v for _, v in rows)
    pod, value = rows[0]
    share = value / total if total > 0 else 0
    if len(rows) > 1 and share < 0.6:
        # No single Pod stands out - say so instead of naming a "winner".
        a.headline = (f"CPU is spread fairly evenly across {len(rows)} Pods ({total:.3f} cores in total); "
                      f"the highest is {pod} with {value:.3f} cores.")
    else:
        a.headline = f"Pod {pod} uses the most CPU: {value:.3f} cores ({share * 100:.0f} % of application CPU)."
    a.data += [f"{p}: {v:.{digits}f}{unit}" for p, v in rows] + [f"Total: {total:.3f} cores"]


def top_memory_pod(c, url, a):
    rows, unit, digits = _per_pod(c, url, f'sum by (pod) (container_memory_working_set_bytes{{{APP}}})',
                                  " MiB", scale=1 / 1024 / 1024, digits=0)
    if not rows:
        a.headline = "No memory data for the application Pods."
        return
    pod, value = rows[0]
    a.headline = f"Pod {pod} uses the most memory: {value:.0f} MiB."
    a.data += [f"{p}: {v:.{digits}f}{unit}" for p, v in rows]


def alerts(c, url, a):
    active = prom.alerts(c, url)
    firing = [x for x in active if x.get("state") == "firing"]
    pending = [x for x in active if x.get("state") == "pending"]
    if not active:
        a.headline = "No alerts are firing or pending."
    else:
        a.headline = f"{len(firing)} alert(s) firing and {len(pending)} pending."
    a.data += [_alert_text(x) + f", since {x.get('activeAt', '?')}" for x in active] or ["No active alerts"]


def latency(c, url, a):
    p95_5m = prom.single(c, url, 'histogram_quantile(0.95, sum by (le) (rate(llm_request_latency_seconds_bucket[5m])))')
    p95_1h = prom.single(c, url, 'histogram_quantile(0.95, sum by (le) (rate(llm_request_latency_seconds_bucket[1h])))')
    rate = prom.single(c, url, 'sum(rate(llm_requests_total[5m]))')
    cpu = prom.single(c, url, f'sum(rate(container_cpu_usage_seconds_total{{{APP}}}[5m]))')
    replicas = prom.single(c, url, 'sum(kube_horizontalpodautoscaler_status_current_replicas{namespace="default"})')
    score = prom.single(c, url, 'llm_anomaly_score{metric="p95_latency_seconds"}')
    tokens = prom.single(c, url, 'sum(rate(llm_tokens_total{token_type="output"}[15m])) / sum(rate(llm_requests_total{status="success"}[15m]))')
    if p95_5m is None and p95_1h is None:
        a.headline = "No requests recently, so there is no latency to report."
    elif p95_5m is None:
        a.headline = f"No requests in the last 5 minutes; P95 latency over the last hour was {p95_1h:.1f} s."
    else:
        change = ""
        if p95_1h:
            change = f", {'higher' if p95_5m > p95_1h else 'not higher'} than the 1-hour P95 of {p95_1h:.1f} s"
        a.headline = f"P95 latency is {p95_5m:.1f} s (last 5 minutes){change}."
    a.data += [
        f"P95 latency (5 min): {_fmt(p95_5m, ' s', 1)}",
        f"P95 latency (1 h): {_fmt(p95_1h, ' s', 1)}",
        f"Request rate (5 min): {_fmt(rate, ' req/s', 3)}",
        f"Output tokens per request (15 min): {_fmt(tokens, '', 0)}",
        f"Application CPU: {_fmt(cpu, ' cores', 3)}",
        f"HPA replicas: {_fmt(replicas, digits=0)}",
        f"Latency anomaly score: {_fmt(score, '', 1)} (anomaly above 3.5)",
    ]


def restarts(c, url, a):
    rows = prom.instant(c, url, f'sum by (pod) (increase(kube_pod_container_status_restarts_total{{{APP}}}[1h])) > 0')
    reasons = prom.instant(c, url, f'kube_pod_container_status_last_terminated_reason{{{APP}}} == 1')
    reason_by_pod = {l.get("pod"): l.get("reason", "?") for l, _ in reasons}
    if not rows:
        a.headline = "No application Pod restarted in the last hour."
    else:
        a.headline = f"{len(rows)} Pod(s) restarted in the last hour."
    a.data += [f"{l.get('pod', '?')}: {v:.0f} restart(s), last termination reason: "
               f"{reason_by_pod.get(l.get('pod'), 'unknown')}" for l, v in rows] or ["No restarts in the last hour"]
    if reasons and not rows:
        a.data += [f"Older last termination: {pod} - {reason}" for pod, reason in reason_by_pod.items()]


def cost(c, url, a):
    rows = prom.instant(c, url, 'sum by (provider, model) (increase(llm_cost_usd_total[24h]))')
    if not rows:
        a.headline = ("No API cost in the last 24 hours. Only local providers (Ollama/mock) were used, "
                      "which have no API billing.")
    else:
        total = sum(v for _, v in rows)
        a.headline = f"Calculated API cost in the last 24 hours: ${total:.4f}."
        a.data += [f"{l.get('provider', '?')} / {l.get('model', '?')}: ${v:.4f}" for l, v in rows]
    a.data.append("Cost = reported tokens x configured price; not the provider's invoice.")


def provider_comparison(c, url, a):
    req = prom.instant(c, url, 'sum by (provider, model) (increase(llm_requests_total{status="success"}[24h]))')
    p95 = prom.instant(c, url, 'histogram_quantile(0.95, sum by (le, provider, model) (rate(llm_request_latency_seconds_bucket[24h])))')
    out = prom.instant(c, url, 'sum by (provider, model) (increase(llm_tokens_total{token_type="output"}[24h]))')
    cst = prom.instant(c, url, 'sum by (provider, model) (increase(llm_cost_usd_total[24h]))')

    def key(labels):
        return f"{labels.get('provider', '?')} / {labels.get('model', '?')}"

    table: dict[str, dict] = {}
    for name, rows in (("requests", req), ("p95", p95), ("tokens", out), ("cost", cst)):
        for labels, value in rows:
            table.setdefault(key(labels), {})[name] = value
    if not table:
        a.headline = "No provider data in the last 24 hours."
        return
    used = [k for k, v in table.items() if v.get("requests", 0) >= 1]
    if len(used) < 2:
        a.headline = (f"Only one provider was used in the last 24 hours ({used[0] if used else 'none'}), "
                      "so there is nothing to compare yet.")
    else:
        priced = {k: v.get("cost", 0) for k, v in table.items() if k in used}
        a.headline = f"Most expensive in the last 24 hours: {max(priced, key=priced.get)}."
    for name, v in table.items():
        a.data.append(f"{name}: {_fmt(v.get('requests'), digits=0)} requests, "
                      f"P95 {_fmt(v.get('p95'), ' s', 1)}, {_fmt(v.get('tokens'), digits=0)} output tokens, "
                      f"cost {'$' + format(v['cost'], '.4f') if 'cost' in v else 'none (no API billing)'}")


def traffic(c, url, a):
    rate = prom.single(c, url, 'sum(rate(llm_requests_total[5m]))')
    total_1h = prom.single(c, url, 'sum(increase(llm_requests_total[1h]))')
    ok_1h = prom.single(c, url, 'sum(increase(llm_requests_total{status="success"}[1h]))')
    a.headline = f"{_fmt(total_1h, digits=0)} requests in the last hour; current rate {_fmt(rate, ' req/s', 3)}."
    a.data += [f"Requests (1 h): {_fmt(total_1h, digits=0)} ({_fmt(ok_1h, digits=0)} successful)",
               f"Request rate (5 min): {_fmt(rate, ' req/s', 3)}"]


def investigate_first(c, url, a):
    """Reuse the RCA evidence and its rule-based observations to rank what to check."""
    from rca.evidence import collect_evidence
    bundle = collect_evidence(c, url)
    observations = [e for e in bundle.items if e.source == "observation"]
    firing = [x for x in bundle.alerts if x[1] == "firing"]
    if not observations:
        a.headline = "Nothing stands out: no active alerts, anomalies, restarts or unusual CPU distribution."
    else:
        order = ["llm_backend_down", "replicas_missing", "pods_restarted", "active_alerts_summary",
                 "cpu_concentrated_in_one_pod", "anomalous_metrics", "hpa_at_maximum"]
        observations.sort(key=lambda e: order.index(e.name) if e.name in order else len(order))
        first = observations[0]
        a.headline = f"Start with: {first.name.replace('_', ' ')} - {first.value}"
        if firing:
            a.headline += f" ({len(firing)} alert(s) firing)"
    a.data += [f"{e.name}: {e.value}" for e in observations] or ["No observations"]
    a.errors += bundle.errors


HANDLERS = {
    "health": health, "error_rate": error_rate, "top_cpu_pod": top_cpu_pod,
    "top_memory_pod": top_memory_pod, "alerts": alerts, "latency": latency,
    "restarts": restarts, "cost": cost, "provider_comparison": provider_comparison,
    "traffic": traffic, "investigate_first": investigate_first,
}


def retrieve(intent: Intent, question: str, client: httpx.Client, prometheus_url: str) -> Answer:
    """Run the fixed queries for this question type. Never raises."""
    answer = Answer(question=question, intent=intent.name, headline="")
    try:
        HANDLERS[intent.name](client, prometheus_url, answer)
    except prom.PrometheusError as exc:
        answer.errors.append(str(exc))
        answer.headline = "Prometheus could not be read, so this question cannot be answered right now."
    return answer
