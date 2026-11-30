"""
Tests for the LLM provider layer.

These tests never call a real Ollama server. Ollama's HTTP responses are
simulated with httpx.MockTransport, so the tests also run in GitHub Actions.
"""

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from llm_providers import (
    LLMProviderError,
    LLMProviderTimeout,
    MockProvider,
    OllamaProvider,
    get_provider,
)


def make_ollama(handler) -> OllamaProvider:
    """Build an OllamaProvider whose HTTP calls go to a fake handler."""
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OllamaProvider(
        base_url="http://fake-ollama:11434",
        model="llama3.2:3b",
        timeout_seconds=5,
        client=client,
    )


# ---------- Provider selection ----------

def test_default_provider_is_mock(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert isinstance(get_provider(), MockProvider)


def test_ollama_provider_selected_from_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:1b")
    provider = get_provider()
    assert isinstance(provider, OllamaProvider)
    assert provider.model == "llama3.2:1b"


def test_unknown_provider_raises(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "does-not-exist")
    with pytest.raises(ValueError):
        get_provider()


# ---------- Ollama provider ----------

def test_ollama_success_uses_reported_tokens():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        return httpx.Response(200, json={
            "model": "llama3.2:3b",
            "message": {"role": "assistant", "content": "Prometheus collects metrics."},
            "prompt_eval_count": 46,
            "eval_count": 75,
        })

    result = make_ollama(handler).generate("What is Prometheus?")

    assert result.answer == "Prometheus collects metrics."
    assert result.provider == "ollama"
    assert result.model == "llama3.2:3b"
    assert result.input_tokens == 46
    assert result.output_tokens == 75
    assert result.tokens_estimated is False


def test_ollama_sends_system_prompt():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "message": {"content": "ok"},
            "prompt_eval_count": 1,
            "eval_count": 1,
        })

    make_ollama(handler).generate("hello")

    roles = [m["role"] for m in captured["body"]["messages"]]
    assert roles == ["system", "user"]
    assert captured["body"]["stream"] is False


def test_ollama_missing_token_counts_fall_back_to_estimate():
    def handler(request):
        return httpx.Response(200, json={"message": {"content": "An answer"}})

    result = make_ollama(handler).generate("A question")
    assert result.tokens_estimated is True
    assert result.input_tokens > 0
    assert result.output_tokens > 0


def test_ollama_timeout_raises_timeout_error():
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(LLMProviderTimeout):
        make_ollama(handler).generate("hello")


def test_ollama_unreachable_raises_provider_error():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(LLMProviderError):
        make_ollama(handler).generate("hello")


def test_ollama_http_error_raises_provider_error():
    def handler(request):
        return httpx.Response(404, json={"error": "model not found"})

    with pytest.raises(LLMProviderError):
        make_ollama(handler).generate("hello")


def test_ollama_empty_answer_raises_provider_error():
    def handler(request):
        return httpx.Response(200, json={"message": {"content": ""}})

    with pytest.raises(LLMProviderError):
        make_ollama(handler).generate("hello")


# ---------- /ask endpoint error handling ----------

class _FailingProvider:
    def __init__(self, error):
        self.error = error

    def generate(self, question):
        raise self.error


def test_ask_returns_504_on_provider_timeout(monkeypatch):
    monkeypatch.setattr(main, "provider", _FailingProvider(LLMProviderTimeout("slow")))
    response = TestClient(main.app).post("/ask", json={"question": "hi"})
    assert response.status_code == 504


def test_ask_returns_502_on_provider_error(monkeypatch):
    monkeypatch.setattr(main, "provider", _FailingProvider(LLMProviderError("down")))
    response = TestClient(main.app).post("/ask", json={"question": "hi"})
    assert response.status_code == 502



# ---------- Latency histogram buckets ----------

def test_latency_histogram_has_long_llm_buckets():
    client = TestClient(main.app)
    client.post("/ask", json={"question": "bucket check"})
    text = client.get("/metrics").text
    # SLO dashboard depends on these exact bucket labels
    # (the series also carry provider and model labels)
    assert 'llm_request_latency_seconds_bucket{le="1.0",' in text
    assert 'llm_request_latency_seconds_bucket{le="60.0",' in text
    # New buckets for slow local LLM responses
    assert 'llm_request_latency_seconds_bucket{le="30.0",' in text
    assert 'llm_request_latency_seconds_bucket{le="120.0",' in text



# ---------- Maximum output tokens ----------

def test_max_output_tokens_sent_as_num_predict(monkeypatch):
    import json
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "message": {"content": "ok"},
            "prompt_eval_count": 1,
            "eval_count": 1,
        })

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "200")
    provider = get_provider()
    provider.client = httpx.Client(transport=httpx.MockTransport(handler))
    provider.generate("hello")

    assert captured["body"]["options"] == {"num_predict": 200}


def test_no_max_output_tokens_by_default():
    import json
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "message": {"content": "ok"},
            "prompt_eval_count": 1,
            "eval_count": 1,
        })

    make_ollama(handler).generate("hello")
    assert "options" not in captured["body"]


def test_invalid_max_output_tokens_raises(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "0")
    with pytest.raises(ValueError):
        get_provider()

# ---------- Azure OpenAI provider ----------
# These tests use a fake Azure endpoint. No real API key or Azure call is used.

from llm_providers import AzureOpenAIProvider


def make_azure(handler, max_output_tokens=None) -> AzureOpenAIProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return AzureOpenAIProvider(
        endpoint="https://fake-resource.openai.azure.com/",
        api_key="test-key-not-real",
        deployment="my-deployment",
        timeout_seconds=5,
        max_output_tokens=max_output_tokens,
        client=client,
    )


def azure_ok_response():
    return httpx.Response(200, json={
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", "content": "Grafana shows dashboards."}}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
    })


def test_azure_success_uses_reported_usage():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        captured["url"] = str(request.url)
        captured["headers"] = request.headers
        captured["body"] = json.loads(request.content)
        return azure_ok_response()

    result = make_azure(handler, max_output_tokens=200).generate("What is Grafana?")

    # Request format
    assert captured["url"] == "https://fake-resource.openai.azure.com/openai/v1/chat/completions"
    assert captured["headers"]["api-key"] == "test-key-not-real"
    assert "authorization" not in captured["headers"]
    assert captured["body"]["model"] == "my-deployment"
    assert captured["body"]["max_completion_tokens"] == 200
    assert [m["role"] for m in captured["body"]["messages"]] == ["system", "user"]

    # Parsed result
    assert result.answer == "Grafana shows dashboards."
    assert result.provider == "azure_openai"
    assert result.model == "gpt-4o-mini"
    assert result.input_tokens == 40
    assert result.output_tokens == 12
    assert result.tokens_estimated is False


def test_azure_no_max_tokens_by_default():
    captured = {}

    def handler(request):
        import json
        captured["body"] = json.loads(request.content)
        return azure_ok_response()

    make_azure(handler).generate("hi")
    assert "max_completion_tokens" not in captured["body"]


def test_azure_rate_limit_raises_provider_error():
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "Rate limit reached"}})

    with pytest.raises(LLMProviderError):
        make_azure(handler).generate("hi")


def test_azure_auth_error_does_not_leak_key():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Access denied"}})

    with pytest.raises(LLMProviderError) as exc_info:
        make_azure(handler).generate("hi")
    assert "test-key-not-real" not in str(exc_info.value)


def test_azure_timeout_raises_timeout_error():
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(LLMProviderTimeout):
        make_azure(handler).generate("hi")


def test_azure_empty_choices_raises_provider_error():
    def handler(request):
        return httpx.Response(200, json={"choices": [], "usage": {}})

    with pytest.raises(LLMProviderError):
        make_azure(handler).generate("hi")


def test_azure_selected_from_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "azure_openai")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://fake-resource.openai.azure.com")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "my-deployment")
    provider = get_provider()
    assert isinstance(provider, AzureOpenAIProvider)
    assert provider.model == "my-deployment"


def test_azure_missing_settings_raise_clear_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "azure_openai")
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT", raising=False)
    with pytest.raises(ValueError) as exc_info:
        get_provider()
    assert "AZURE_OPENAI_API_KEY" in str(exc_info.value)


# ---------- JSON output mode and factory overrides (used by root-cause analysis) ----------

def test_ollama_json_output_sets_format():
    import json
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "{}"}, "prompt_eval_count": 1, "eval_count": 1})

    provider = OllamaProvider(
        base_url="http://fake-ollama:11434", model="llama3.2:3b", timeout_seconds=5,
        json_output=True, client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    provider.generate("hi")
    assert captured["body"]["format"] == "json"


def test_azure_json_output_sets_response_format():
    import json
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return azure_ok_response()

    provider = AzureOpenAIProvider(
        endpoint="https://fake-resource.openai.azure.com", api_key="test-key-not-real",
        deployment="my-deployment", timeout_seconds=5, json_output=True,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    provider.generate("hi")
    assert captured["body"]["response_format"] == {"type": "json_object"}


def test_get_provider_overrides(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "200")
    provider = get_provider(
        provider_name="ollama", system_prompt="RCA prompt",
        max_output_tokens=800, timeout_seconds=240, json_output=True,
    )
    assert isinstance(provider, OllamaProvider)
    assert provider.system_prompt == "RCA prompt"
    assert provider.max_output_tokens == 800
    assert provider.timeout_seconds == 240
    assert provider.json_output is True


def test_get_provider_without_arguments_is_unchanged(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "200")
    provider = get_provider()
    assert provider.max_output_tokens == 200
    assert provider.json_output is False
