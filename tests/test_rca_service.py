"""Tests for the automatic RCA service (Stage 12.4.3). No real LLM, Prometheus or Alertmanager."""

from fastapi.testclient import TestClient

import rca.service as svc
from rca.analysis import RCAReport
from rca.evidence import EvidenceBundle


def firing(group="g1", metric="app_cpu_cores"):
    return {
        "status": "firing",
        "groupKey": group,
        "alerts": [
            {"status": "firing", "labels": {"alertname": "LLMMetricAnomaly", "severity": "warning", "metric": metric}},
            {"status": "resolved", "labels": {"alertname": "HighApplicationCPU"}},
        ],
    }


def fake_report(trigger):
    b = EvidenceBundle()
    b.add("observation", "cpu_concentrated_in_one_pod", "pod llm-app-a uses 90% of application CPU", "from E1")
    return RCAReport(created_at=0, trigger=trigger, facts=b.items, source_errors=[], llm_status="ok",
                     summary="One pod uses most CPU.")


def new_service(**kwargs):
    return svc.RCAService(run_analysis=fake_report, **kwargs)


def test_firing_alert_is_queued_with_readable_trigger():
    s = new_service()
    assert s.submit(firing(), now=1000) == "queued"
    report = s.process_one(timeout=0)
    # only FIRING alerts are part of the trigger
    assert report.trigger == ["LLMMetricAnomaly (metric=app_cpu_cores)"]
    assert len(s.reports) == 1


def test_resolved_notifications_are_ignored():
    s = new_service()
    assert s.submit({"status": "resolved", "groupKey": "g1", "alerts": []}, now=1000) == "ignored_resolved"
    assert s.jobs.qsize() == 0


def test_same_group_within_cooldown_is_skipped():
    s = new_service(cooldown_seconds=900)
    assert s.submit(firing("g1"), now=1000) == "queued"
    assert s.submit(firing("g1"), now=1300) == "cooldown"      # 5 minutes later
    assert s.submit(firing("g2"), now=1300) == "queued"        # different alert group
    assert s.submit(firing("g1"), now=2000) == "queued"        # after 15+ minutes


def test_queue_full():
    s = new_service(max_queue=1)
    assert s.submit(firing("g1"), now=1000) == "queued"
    assert s.submit(firing("g2"), now=1000) == "queue_full"


def test_worker_survives_analysis_crash():
    def broken(trigger):
        raise RuntimeError("boom")
    s = svc.RCAService(run_analysis=broken)
    s.submit(firing(), now=1000)
    assert s.process_one(timeout=0) is None   # no exception escapes


def test_http_endpoints(monkeypatch):
    s = new_service()
    monkeypatch.setattr(svc, "service", s)
    client = TestClient(svc.app)

    assert client.get("/reports/latest").status_code == 404
    response = client.post("/alertmanager", json=firing())
    assert response.status_code == 202
    assert response.json() == {"result": "queued"}

    s.process_one(timeout=1)

    listing = client.get("/reports").json()
    assert listing[0]["trigger"] == ["LLMMetricAnomaly (metric=app_cpu_cores)"]
    assert listing[0]["observations"] == ["cpu_concentrated_in_one_pod: pod llm-app-a uses 90% of application CPU"]
    text = client.get("/reports/latest").text
    assert "KEY OBSERVATIONS" in text and "pod llm-app-a" in text
    assert client.get(f"/reports/{listing[0]['id']}").status_code == 200
    assert client.get("/health").json()["status"] == "healthy"
    assert "llm_rca_webhooks_total" in client.get("/metrics/").text


def test_invalid_json_rejected(monkeypatch):
    monkeypatch.setattr(svc, "service", new_service())
    response = TestClient(svc.app).post("/alertmanager", content=b"not json",
                                        headers={"content-type": "application/json"})
    assert response.status_code == 400
