"""Tests for the observability assistant (Stage 12.5.1). Prometheus is faked; no LLM is used."""

import httpx
import pytest

from assistant.ask import answer_question, render
from assistant.intents import match_intent

PROM = "http://fake-prometheus:9090"


# ---------- question matching ----------

@pytest.mark.parametrize("question, expected", [
    ("Is my application healthy?", "health"),
    ("What is the current API error rate?", "error_rate"),
    ("Which Pod is consuming the most CPU?", "top_cpu_pod"),
    ("Why did latency increase?", "latency"),
    ("Are any Prometheus alerts firing?", "alerts"),
    ("What caused the recent Pod restart?", "restarts"),
    ("How much did the LLM API cost today?", "cost"),
    ("Which model or provider is more expensive?", "provider_comparison"),
    ("What should I investigate first?", "investigate_first"),
    ("Which pod uses the most memory?", "top_memory_pod"),
    ("How many requests did we get?", "traffic"),
])
def test_example_questions_are_matched(question, expected):
    assert match_intent(question).name == expected


def test_unknown_question():
    assert match_intent("Tell me a joke about cats") is None


# ---------- fake Prometheus ----------

def vector(*samples):
    return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": labels, "value": [1800000000, str(v)]} for labels, v in samples]}})


def client(values=None, alerts=None, down=False):
    values = values or {}

    def handler(request):
        if down:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": "success", "data": {"alerts": alerts or []}})
        query = request.url.params["query"]
        for key, samples in values.items():
            if key in query:
                return vector(*samples)
        return vector()
    return httpx.Client(transport=httpx.MockTransport(handler))


FIRING = [{"labels": {"alertname": "HighApplicationCPU", "severity": "warning", "pod": "llm-app-busy"},
           "state": "firing", "activeAt": "2026-12-01T13:54:10Z"}]


# ---------- answers ----------

def test_healthy_system():
    values = {"kube_deployment_spec_replicas": [({}, 2)], "kube_deployment_status_replicas_available": [({}, 2)]}
    a = answer_question("Is my application healthy?", client(values), PROM)
    assert a.headline.startswith("Healthy")
    assert "Replicas available / desired: 2 / 2" in a.data


def test_unhealthy_system_lists_reasons():
    values = {"kube_deployment_spec_replicas": [({}, 2)], "kube_deployment_status_replicas_available": [({}, 1)]}
    a = answer_question("Is my application healthy?", client(values, FIRING), PROM)
    assert a.headline.startswith("Not healthy")
    assert "1 alert(s) firing" in a.headline
    assert "only 1 of 2 replicas available" in a.headline


def test_top_cpu_pod():
    values = {"container_cpu_usage_seconds_total": [({"pod": "llm-app-a"}, 0.01), ({"pod": "llm-app-busy"}, 0.44)]}
    a = answer_question("Which Pod is consuming the most CPU?", client(values), PROM)
    assert a.headline.startswith("Pod llm-app-busy uses the most CPU: 0.440 cores")
    assert "98 % of application CPU" in a.headline
    assert a.data[0].startswith("llm-app-busy")   # sorted, busiest first


def test_alerts():
    a = answer_question("Are any alerts firing?", client(alerts=FIRING), PROM)
    assert a.headline == "1 alert(s) firing and 0 pending."
    assert "HighApplicationCPU (firing, warning, pod=llm-app-busy)" in a.data[0]


def test_error_rate_without_traffic():
    a = answer_question("What is the error rate?", client(), PROM)
    assert "No requests in the last 5 minutes" in a.headline


def test_cost_with_only_local_providers():
    a = answer_question("How much did the LLM API cost today?", client(), PROM)
    assert "No API cost in the last 24 hours" in a.headline
    assert any("not the provider's invoice" in line for line in a.data)


def test_cost_with_azure():
    values = {"llm_cost_usd_total": [({"provider": "azure_openai", "model": "my-deployment"}, 0.0123)]}
    a = answer_question("How much did we spend?", client(values), PROM)
    assert a.headline == "Calculated API cost in the last 24 hours: $0.0123."


def test_provider_comparison_with_one_provider():
    values = {'llm_requests_total{status="success"}': [({"provider": "ollama", "model": "llama3.2:3b"}, 12)]}
    a = answer_question("Which provider is more expensive?", client(values), PROM)
    assert "Only one provider was used" in a.headline
    assert "none (no API billing)" in a.data[0]


def test_restarts_with_reason():
    values = {"kube_pod_container_status_restarts_total": [({"pod": "llm-app-a"}, 2)],
              "last_terminated_reason": [({"pod": "llm-app-a", "reason": "OOMKilled"}, 1)]}
    a = answer_question("What caused the recent Pod restart?", client(values), PROM)
    assert a.headline == "1 Pod(s) restarted in the last hour."
    assert "llm-app-a: 2 restart(s), last termination reason: OOMKilled" in a.data


def test_investigate_first_uses_rca_observations():
    values = {"sum by (pod) (rate(container_cpu": [({"pod": "llm-app-busy"}, 0.44), ({"pod": "llm-app-b"}, 0.01)]}
    a = answer_question("What should I investigate first?", client(values, FIRING), PROM)
    assert a.headline.startswith("Start with: active alerts summary")
    assert any("cpu_concentrated_in_one_pod: pod llm-app-busy" in line for line in a.data)


def test_prometheus_down():
    a = answer_question("Which Pod is consuming the most CPU?", client(down=True), PROM)
    assert "Prometheus could not be read" in a.headline
    assert a.errors


def test_render_labels_data_source():
    text = render(answer_question("Are any alerts firing?", client(alerts=FIRING), PROM))
    assert "ANSWER (computed from data, no AI)" in text
    assert "DATA (retrieved from Prometheus)" in text


def test_even_cpu_spread_is_not_reported_as_one_busy_pod():
    values = {"container_cpu_usage_seconds_total": [({"pod": "llm-app-a"}, 0.011), ({"pod": "llm-app-b"}, 0.010)]}
    a = answer_question("Which Pod is consuming the most CPU?", client(values), PROM)
    assert a.headline.startswith("CPU is spread fairly evenly across 2 Pods")


def test_unknown_question_label_is_not_called_data():
    text = render(answer_question("Tell me a joke", client(), PROM))
    assert "ANSWER: I can't answer that yet" in text


# ---------- AI interpretation (Stage 12.5.2) ----------

from fastapi.testclient import TestClient  # noqa: E402

import assistant.api as api  # noqa: E402
import assistant.explain as explain  # noqa: E402
from assistant.data import Answer  # noqa: E402
from llm_providers import LLMProviderError, LLMResult  # noqa: E402


class FakeLLM:
    name, model = "fake", "fake-model"

    def __init__(self, text="", error=None):
        self.text, self.error, self.prompt = text, error, None

    def generate(self, prompt):
        self.prompt = prompt
        if self.error:
            raise self.error
        return LLMResult(self.text, "fake", "fake-model", 1, 1, False)


def latency_answer():
    return Answer(question="Why did latency increase?", intent="latency",
                  headline="P95 latency is 54.2 s (last 5 minutes), higher than the 1-hour P95 of 20.1 s.",
                  data=["P95 latency (5 min): 54.2 s", "Application CPU: 0.468 cores", "HPA replicas: 5"])


def test_simple_questions_skip_the_llm():
    a = Answer(question="Are any alerts firing?", intent="alerts", headline="No alerts are firing or pending.")
    llm = FakeLLM("should not be used")
    explain.add_interpretation(a, provider=llm)
    assert a.interpretation_status == "skipped" and llm.prompt is None


def test_why_questions_get_an_interpretation_from_data_only():
    llm = FakeLLM("Latency rose to 54.2 s while CPU was 0.468 cores and the HPA was at 5 replicas.")
    a = explain.add_interpretation(latency_answer(), provider=llm)
    assert a.interpretation_status == "ok"
    assert a.unverified_numbers == []
    assert "P95 latency (5 min): 54.2 s" in llm.prompt


def test_invented_numbers_are_flagged():
    llm = FakeLLM("Latency is 54.2 s because 80 % of requests hit a slow database.")
    a = explain.add_interpretation(latency_answer(), provider=llm)
    assert a.unverified_numbers == ["80"]
    assert "not in the data: 80" in render(a)


def test_llm_failure_keeps_the_data_answer():
    a = explain.add_interpretation(latency_answer(), provider=FakeLLM(error=LLMProviderError("Ollama down")))
    assert a.interpretation_status.startswith("failed")
    assert a.headline.startswith("P95 latency is 54.2 s")
    assert "INTERPRETATION (AI): unavailable" in render(a)


def test_explanation_can_be_forced_off():
    llm = FakeLLM("x")
    a = explain.add_interpretation(latency_answer(), provider=llm, force=False)
    assert a.interpretation_status == "skipped" and llm.prompt is None


def test_api_endpoint(monkeypatch):
    monkeypatch.setattr(api, "answer_question", lambda q, c, u: latency_answer())
    monkeypatch.setattr(explain, "get_assistant_provider", lambda: FakeLLM("Latency is 54.2 s."))
    import rca.service as svc
    response = TestClient(svc.app).post("/assistant/ask", json={"question": "Why did latency increase?"})
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "latency"
    assert body["interpretation_status"] == "ok"
    assert body["interpretation"] == "Latency is 54.2 s."
    assert TestClient(svc.app).get("/assistant/questions").status_code == 200
