"""
Tests for Stage 12.2: provider/model metric labels and cost calculation.
No real LLM, Azure account or API key is used.
"""

import pytest
from fastapi.testclient import TestClient

import main
from llm_cost import TokenPrices, calculate_cost, load_prices_from_env
from llm_providers import LLMResult


# ---------- Cost calculation ----------

def test_calculate_cost():
    prices = TokenPrices(input_per_million=0.15, output_per_million=0.60)
    # 1,000,000 input tokens = $0.15, 500,000 output tokens = $0.30
    assert calculate_cost(1_000_000, 500_000, prices) == pytest.approx(0.45)


def test_no_prices_configured_returns_none(monkeypatch):
    monkeypatch.delenv("LLM_INPUT_PRICE_PER_MILLION_TOKENS", raising=False)
    monkeypatch.delenv("LLM_OUTPUT_PRICE_PER_MILLION_TOKENS", raising=False)
    assert load_prices_from_env() is None


def test_prices_loaded_from_env(monkeypatch):
    monkeypatch.setenv("LLM_INPUT_PRICE_PER_MILLION_TOKENS", "0.15")
    monkeypatch.setenv("LLM_OUTPUT_PRICE_PER_MILLION_TOKENS", "0.60")
    prices = load_prices_from_env()
    assert prices.input_per_million == 0.15
    assert prices.output_per_million == 0.60


def test_only_one_price_raises(monkeypatch):
    monkeypatch.setenv("LLM_INPUT_PRICE_PER_MILLION_TOKENS", "0.15")
    monkeypatch.delenv("LLM_OUTPUT_PRICE_PER_MILLION_TOKENS", raising=False)
    with pytest.raises(ValueError):
        load_prices_from_env()


def test_negative_price_raises(monkeypatch):
    monkeypatch.setenv("LLM_INPUT_PRICE_PER_MILLION_TOKENS", "-1")
    monkeypatch.setenv("LLM_OUTPUT_PRICE_PER_MILLION_TOKENS", "0.60")
    with pytest.raises(ValueError):
        load_prices_from_env()


# ---------- Metric labels ----------

def test_metrics_have_provider_and_model_labels():
    client = TestClient(main.app)
    client.post("/ask", json={"question": "label check"})
    text = client.get("/metrics").text

    assert 'llm_requests_total{model="mock-model",provider="mock",status="success"}' in text
    assert 'llm_tokens_total{model="mock-model",provider="mock",token_type="input"}' in text
    assert 'llm_errors_total{model="mock-model",provider="mock"}' in text
    assert 'llm_request_latency_seconds_bucket{le="60.0",model="mock-model",provider="mock"}' in text


def test_mock_provider_has_no_cost():
    response = TestClient(main.app).post("/ask", json={"question": "cost check"})
    assert response.status_code == 200
    assert response.json()["cost_usd"] is None


# ---------- Cost for a billable provider ----------

class _FakeBillableProvider:
    name = "azure_openai"
    model = "test-deployment"
    billable = True

    def generate(self, question):
        return LLMResult(
            answer="ok",
            provider=self.name,
            model=self.model,
            input_tokens=1000,
            output_tokens=500,
            tokens_estimated=False,
        )


def test_billable_provider_cost_in_response_and_metric(monkeypatch):
    monkeypatch.setattr(main, "provider", _FakeBillableProvider())
    monkeypatch.setattr(main, "prices", TokenPrices(input_per_million=0.15, output_per_million=0.60))

    client = TestClient(main.app)
    response = client.post("/ask", json={"question": "cost"})

    # 1000 x 0.15 / 1M + 500 x 0.60 / 1M = 0.00015 + 0.0003 = 0.00045
    assert response.status_code == 200
    assert response.json()["cost_usd"] == pytest.approx(0.00045)

    text = client.get("/metrics").text
    assert 'llm_cost_usd_total{model="test-deployment",provider="azure_openai"}' in text
