"""
Automatic root-cause analysis service (Stage 12.4.3).

Alertmanager sends alert notifications (webhooks) to POST /alertmanager.
For each FIRING alert group the service:
  1. skips it if the same group was analysed recently (cooldown)
  2. puts it in a small queue (analyses are slow with a local LLM)
  3. a single background worker collects evidence, runs the analysis,
     logs the report and keeps the latest reports in memory

Endpoints:
  POST /alertmanager      webhook target for Alertmanager
  GET  /reports           list of recent reports (JSON)
  GET  /reports/latest    latest report as readable text
  GET  /reports/{id}      one report as readable text
  GET  /health            liveness/readiness
  GET  /metrics           Prometheus metrics of the RCA service itself
  POST /assistant/ask     observability assistant (see assistant/api.py)

Run locally:  python -m uvicorn rca.service:app --port 9110
The service only RECOMMENDS. It never runs commands or changes the cluster.
"""

import logging
import os
import queue
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from opentelemetry import trace
from prometheus_client import Counter, Gauge, Histogram, make_asgi_app

from assistant.api import router as assistant_router
from json_logging import log_event, setup_logging
from tracing import setup_tracing
from rca.analysis import RCAReport, analyze, render_text
from rca.evidence import collect_evidence, default_settings, loki_url_from_env

setup_logging("rca-service")
log = logging.getLogger("rca")
tracer = trace.get_tracer("rca")

WEBHOOKS = Counter("llm_rca_webhooks_total", "Alertmanager notifications received", ["result"])
RUNS = Counter("llm_rca_runs_total", "Completed root-cause analyses", ["llm_status"])
DURATION = Histogram("llm_rca_duration_seconds", "Duration of one analysis",
                     buckets=(5, 15, 30, 60, 90, 120, 180, 240, 300, 600))
QUEUE_SIZE = Gauge("llm_rca_queue_size", "Analyses waiting in the queue")
for result in ("queued", "ignored_resolved", "cooldown", "queue_full", "invalid"):
    WEBHOOKS.labels(result)


@dataclass
class Job:
    group_key: str
    trigger: list[str]
    received_at: float


def describe_alerts(payload: dict) -> list[str]:
    """Firing alerts as short strings, e.g. 'LLMMetricAnomaly (metric=app_cpu_cores)'."""
    names = []
    for alert in payload.get("alerts", []):
        if alert.get("status") != "firing":
            continue
        labels = alert.get("labels", {})
        extra = {k: v for k, v in labels.items() if k not in ("alertname", "severity")}
        text = labels.get("alertname", "?")
        if extra:
            text += " (" + ", ".join(f"{k}={v}" for k, v in sorted(extra.items())) + ")"
        if text not in names:
            names.append(text)
    return names


class RCAService:
    def __init__(self, run_analysis=None, cooldown_seconds: float = 900, max_queue: int = 5,
                 keep_reports: int = 20):
        # run_analysis(trigger) -> RCAReport ; injectable for tests
        self.run_analysis = run_analysis or self._default_analysis
        self.cooldown_seconds = cooldown_seconds
        self.jobs: queue.Queue[Job] = queue.Queue(maxsize=max_queue)
        self.reports: deque[tuple[int, RCAReport]] = deque(maxlen=keep_reports)
        self.last_run: dict[str, float] = {}      # group_key -> time the job was accepted
        self.next_id = 1
        self.lock = threading.Lock()
        self.worker: threading.Thread | None = None

    @staticmethod
    def _default_analysis(trigger: list[str]) -> RCAReport:
        prometheus_url, backend = default_settings()
        with httpx.Client(timeout=15) as client:
            evidence = collect_evidence(client, prometheus_url, backend, loki_url_from_env())
        return analyze(evidence, trigger)

    # ---- webhook handling ----
    def submit(self, payload: dict, now: float | None = None) -> str:
        now = now if now is not None else time.time()
        if payload.get("status") != "firing":
            return "ignored_resolved"
        trigger = describe_alerts(payload)
        if not trigger:
            return "ignored_resolved"
        group_key = str(payload.get("groupKey", ",".join(trigger)))
        with self.lock:
            last = self.last_run.get(group_key)
            if last is not None and now - last < self.cooldown_seconds:
                return "cooldown"
            try:
                self.jobs.put_nowait(Job(group_key, trigger, now))
            except queue.Full:
                return "queue_full"
            self.last_run[group_key] = now
        QUEUE_SIZE.set(self.jobs.qsize())
        return "queued"

    # ---- background worker ----
    def process_one(self, timeout: float | None = None) -> RCAReport | None:
        try:
            job = self.jobs.get(timeout=timeout)
        except queue.Empty:
            return None
        # One trace per analysis: the Prometheus, Loki and LLM calls become its child spans.
        # (A no-op when tracing is off.)
        with tracer.start_as_current_span("rca_analysis", attributes={"rca.trigger": ", ".join(job.trigger)}):
            return self._run_job(job)

    def _run_job(self, job: Job) -> RCAReport | None:
        QUEUE_SIZE.set(self.jobs.qsize())
        log_event(log, logging.INFO, "RCA started for " + ", ".join(job.trigger),
                  event="rca_started", trigger=job.trigger,
                  queued_seconds=round(time.time() - job.received_at, 1))
        start = time.perf_counter()
        try:
            report = self.run_analysis(job.trigger)
        except Exception as exc:  # the worker must never die
            log.exception("RCA failed unexpectedly: %s", exc)
            RUNS.labels("error").inc()
            return None
        finally:
            DURATION.observe(time.perf_counter() - start)
            self.jobs.task_done()
        RUNS.labels(report.llm_status.split(":")[0]).inc()
        with self.lock:
            report_id = self.next_id
            self.next_id += 1
            self.reports.appendleft((report_id, report))
        log_event(log, logging.INFO, f"RCA report #{report_id}\n{render_text(report)}",
                  event="rca_report", report_id=report_id, trigger=job.trigger,
                  llm_status=report.llm_status,
                  duration_seconds=round(time.perf_counter() - start, 1))
        return report

    def start(self) -> None:
        if self.worker is None:
            self.worker = threading.Thread(target=self._loop, daemon=True, name="rca-worker")
            self.worker.start()

    def _loop(self) -> None:
        while True:
            self.process_one(timeout=1.0)


service = RCAService(
    cooldown_seconds=float(os.getenv("RCA_COOLDOWN_MINUTES", "15")) * 60,
    max_queue=int(os.getenv("RCA_MAX_QUEUE", "5")),
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    service.start()
    yield


app = FastAPI(title="LLM Observability – Root-cause analysis and assistant", lifespan=lifespan)
# Traces of webhook/assistant requests and of the Prometheus, Loki and Ollama calls (Stage 16).
setup_tracing("rca-service", app)
app.mount("/metrics", make_asgi_app())
# Observability assistant (Stage 12.5): POST /assistant/ask, GET /assistant/questions
app.include_router(assistant_router)


@app.get("/health")
def health():
    return {"status": "healthy", "queue": service.jobs.qsize(), "reports": len(service.reports)}


@app.post("/alertmanager", status_code=202)
async def alertmanager_webhook(request: Request):
    try:
        payload = await request.json()
    except ValueError:
        WEBHOOKS.labels("invalid").inc()
        raise HTTPException(status_code=400, detail="invalid JSON")
    result = service.submit(payload)
    WEBHOOKS.labels(result).inc()
    alerts = describe_alerts(payload)
    log_event(log, logging.INFO, f"webhook {result}: {', '.join(alerts) or payload.get('status')}",
              event="rca_webhook", result=result, alerts=alerts)
    return {"result": result}


@app.get("/reports")
def list_reports():
    return [
        {
            "id": report_id,
            "created_at": report.created_at,
            "trigger": report.trigger,
            "llm_status": report.llm_status,
            "duration_seconds": report.duration_seconds,
            "summary": report.summary,
            "observations": [f"{e.name}: {e.value}" for e in report.facts if e.source == "observation"],
        }
        for report_id, report in list(service.reports)
    ]


@app.get("/reports/latest", response_class=PlainTextResponse)
def latest_report():
    if not service.reports:
        raise HTTPException(status_code=404, detail="no reports yet")
    return render_text(service.reports[0][1])


@app.get("/reports/{report_id}", response_class=PlainTextResponse)
def get_report(report_id: int):
    for rid, report in list(service.reports):
        if rid == report_id:
            return render_text(report)
    raise HTTPException(status_code=404, detail="report not found")
