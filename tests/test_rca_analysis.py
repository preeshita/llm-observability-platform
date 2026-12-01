"""Tests for the RCA analysis and its safety checks (Stage 12.4.2). No real LLM is used."""

import json

from llm_providers import LLMProviderError, LLMResult
from rca.analysis import analyze, parse_json, render_text
from rca.evidence import EvidenceBundle


def bundle():
    b = EvidenceBundle()
    b.add("prometheus:alerts", "alert LLMMetricAnomaly", "firing", "labels=metric=app_cpu_cores")
    b.add("prometheus:query", "app_cpu_total", "0.520 cores")
    b.add("prometheus:query", "pod_cpu [llm-app-a]", "0.510 cores")
    b.add("prometheus:query", "hpa_current_replicas", "5")
    return b


class FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.prompt = answer, error, None

    def generate(self, prompt):
        self.prompt = prompt
        if self.error:
            raise self.error
        return LLMResult(self.answer, "fake", "fake-model", 10, 10, False)


GOOD = {
    "summary": "One pod is using unusually high CPU.",
    "possible_causes": [
        {"cause": "Runaway process in llm-app-a", "confidence": "high",
         "evidence_ids": ["E1", "E3"], "reasoning": "That pod uses 0.51 cores."},
        {"cause": "Database outage", "confidence": "medium",
         "evidence_ids": ["E99"], "reasoning": "made up"},
        {"cause": "Network problem", "confidence": "low", "evidence_ids": []},
    ],
    "recommended_steps": [
        {"step": "Check the busy pod", "command": "kubectl top pods -l app=llm-app"},
        {"step": "Restart the deployment", "command": "kubectl rollout restart deployment llm-app"},
    ],
    "data_gaps": ["Application logs are not collected"],
}


def test_valid_causes_kept_and_invented_ones_discarded():
    report = analyze(bundle(), ["LLMMetricAnomaly"], FakeProvider(json.dumps(GOOD)))
    assert report.llm_status == "ok"
    assert [c.cause for c in report.possible_causes] == ["Runaway process in llm-app-a"]
    # E99 does not exist and an empty evidence list is not allowed
    assert {c.cause for c in report.unsupported_causes} == {"Database outage", "Network problem"}


def test_changing_commands_are_flagged():
    report = analyze(bundle(), ["LLMMetricAnomaly"], FakeProvider(json.dumps(GOOD)))
    flags = {s.step: s.changes_system for s in report.recommended_steps}
    assert flags["Check the busy pod"] is False
    assert flags["Restart the deployment"] is True


def test_prompt_contains_only_collected_evidence_and_trigger():
    provider = FakeProvider(json.dumps(GOOD))
    analyze(bundle(), ["LLMMetricAnomaly"], provider)
    assert "[E3] (prometheus:query) pod_cpu [llm-app-a] = 0.510 cores" in provider.prompt
    assert "Alerts that triggered this analysis: LLMMetricAnomaly" in provider.prompt


def test_invalid_json_gives_facts_only_report():
    report = analyze(bundle(), ["X"], FakeProvider("Sorry, I cannot help."))
    assert report.llm_status.startswith("invalid_json")
    assert report.possible_causes == []
    assert len(report.facts) == 4
    assert "Automatic analysis unavailable" in report.summary


def test_provider_failure_gives_facts_only_report():
    report = analyze(bundle(), ["X"], FakeProvider(error=LLMProviderError("Ollama down")))
    assert report.llm_status.startswith("failed")
    assert len(report.facts) == 4


def test_json_in_code_fence_is_parsed():
    assert parse_json('```json\n{"summary": "ok"}\n```') == {"summary": "ok"}
    assert parse_json('Here you go: {"summary": "ok"} thanks') == {"summary": "ok"}


def test_unknown_confidence_becomes_low():
    data = {"summary": "s", "possible_causes": [
        {"cause": "c", "confidence": "certain", "evidence_ids": ["E2"]}]}
    report = analyze(bundle(), [], FakeProvider(json.dumps(data)))
    assert report.possible_causes[0].confidence == "low"


def test_rendered_report_separates_facts_from_interpretation():
    text = render_text(analyze(bundle(), ["LLMMetricAnomaly"], FakeProvider(json.dumps(GOOD))))
    assert "CONFIRMED FACTS (from monitoring)" in text
    assert "POSSIBLE CAUSES (AI interpretation - not confirmed)" in text
    assert "recommendations only - nothing was changed" in text
    assert "[CHANGES THE SYSTEM - review before running]" in text
    assert "Discarded (no valid evidence)" in text


def test_prompt_contains_environment_context():
    provider = FakeProvider(json.dumps(GOOD))
    analyze(bundle(), [], provider)
    assert 'Deployment "llm-app" in namespace "default"' in provider.prompt
    assert "is NOT a fault" in provider.prompt


def test_placeholder_commands_are_flagged():
    data = {"summary": "s", "recommended_steps": [
        {"step": "Check pods", "command": "kubectl top pod llm-app-x --namespace=<namespace>"},
        {"step": "Check HPA", "command": "kubectl get hpa llm-app-hpa -n default"}]}
    report = analyze(bundle(), [], FakeProvider(json.dumps(data)))
    flags = {s.step: s.has_placeholder for s in report.recommended_steps}
    assert flags == {"Check pods": True, "Check HPA": False}
    assert "[contains placeholders - fill in before running]" in render_text(report)


def test_unrecognised_commands_are_marked_unverified():
    data = {"summary": "s", "recommended_steps": [
        {"step": "odd", "command": "kubectl describe -f https://monitoring Prometheus:anomaly"},
        {"step": "nonsense", "command": "check prometheus anomaly_score"},
        {"step": "ok", "command": "kubectl top pods -n default"}]}
    report = analyze(bundle(), [], FakeProvider(json.dumps(data)))
    flags = {s.step: s.unverified for s in report.recommended_steps}
    # "kubectl describe ..." is read-only by verb, so it is not flagged; free text is.
    assert flags == {"odd": False, "nonsense": True, "ok": False}


def test_render_shows_observations_and_alert_details():
    b = bundle()
    b.add("observation", "cpu_concentrated_in_one_pod", "pod llm-app-a uses 98% of application CPU", "from E3")
    text = render_text(analyze(b, ["LLMMetricAnomaly"], FakeProvider(json.dumps(GOOD))))
    assert "KEY OBSERVATIONS (computed from the facts by rules, no AI)" in text
    assert "cpu_concentrated_in_one_pod: pod llm-app-a uses 98%" in text
    assert "alert LLMMetricAnomaly = firing  (labels=metric=app_cpu_cores)" in text
