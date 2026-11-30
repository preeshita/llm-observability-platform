"""
LLM provider layer for the LLM Observability Platform.

The /ask endpoint talks to a provider object instead of a hardcoded model.
Which provider is used is chosen with the LLM_PROVIDER environment variable:

    LLM_PROVIDER=mock          (default) - the original mocked response, no model needed
    LLM_PROVIDER=ollama                  - a local model served by Ollama
    LLM_PROVIDER=azure_openai            - a model deployment in Azure OpenAI (hosted, billed)

Every provider returns an LLMResult, so main.py does not need to know
which provider produced the answer.
"""

import os
import time
from dataclasses import dataclass

import httpx


DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant for software engineering, monitoring and DevOps. "
    "Answer clearly and concisely."
)


@dataclass
class LLMResult:
    answer: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    # True when token counts are estimated from text length,
    # False when the provider/runtime reported them.
    tokens_estimated: bool


class LLMProviderError(Exception):
    """Raised when the LLM provider fails (unreachable, bad response, etc.)."""


class LLMProviderTimeout(LLMProviderError):
    """Raised when the LLM provider does not answer within the timeout."""


def estimate_tokens(text: str) -> int:
    """Rough estimate: about 4 characters per token (minimum 1)."""
    return max(1, len(text) // 4)


class MockProvider:
    """The original mocked behaviour. Used by default and in CI."""

    name = "mock"
    model = "mock-model"
    billable = False  # no API billing

    def generate(self, question: str) -> LLMResult:
        time.sleep(0.1)
        answer = f"This is a mock AI response to: {question}"
        return LLMResult(
            answer=answer,
            provider=self.name,
            model=self.model,
            input_tokens=estimate_tokens(question),
            output_tokens=estimate_tokens(answer),
            tokens_estimated=True,
        )


class OllamaProvider:
    """Calls a local Ollama server through its /api/chat endpoint."""

    name = "ollama"
    billable = False  # local inference: no API billing

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout_seconds: float,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_output_tokens: int | None = None,
        json_output: bool = False,
        client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.system_prompt = system_prompt
        # Upper limit on generated tokens (None = no limit).
        self.max_output_tokens = max_output_tokens
        # Ask the model to answer with a JSON object (used by root-cause analysis).
        self.json_output = json_output
        # A client can be injected in tests; normally we create our own.
        self.client = client or httpx.Client(timeout=timeout_seconds)

    def generate(self, question: str) -> LLMResult:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": question},
            ],
            "stream": False,
        }
        if self.max_output_tokens:
            # Ollama option that caps the number of generated tokens
            payload["options"] = {"num_predict": self.max_output_tokens}
        if self.json_output:
            payload["format"] = "json"

        try:
            response = self.client.post(f"{self.base_url}/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            raise LLMProviderTimeout(
                f"Ollama did not respond within {self.timeout_seconds} seconds"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise LLMProviderError(
                f"Ollama returned HTTP {exc.response.status_code}: {exc.response.text[:200]}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"Could not reach Ollama at {self.base_url}: {exc}"
            ) from exc
        except ValueError as exc:
            raise LLMProviderError("Ollama returned a response that is not valid JSON") from exc

        answer = (data.get("message") or {}).get("content", "").strip()
        if not answer:
            raise LLMProviderError("Ollama returned an empty answer")

        input_tokens = data.get("prompt_eval_count")
        output_tokens = data.get("eval_count")
        tokens_estimated = input_tokens is None or output_tokens is None

        return LLMResult(
            answer=answer,
            provider=self.name,
            model=data.get("model", self.model),
            input_tokens=input_tokens if input_tokens is not None else estimate_tokens(question),
            output_tokens=output_tokens if output_tokens is not None else estimate_tokens(answer),
            tokens_estimated=tokens_estimated,
        )


class AzureOpenAIProvider:
    """
    Calls an Azure OpenAI model deployment through the v1 Chat Completions API:

        POST {endpoint}/openai/v1/chat/completions
        header: api-key: <key>
        body:   {"model": "<deployment name>", "messages": [...]}

    Azure needs the *deployment name* in the "model" field, not the model name.
    Token counts come from the "usage" field of the response (provider-reported).
    """

    name = "azure_openai"
    billable = True  # hosted API: billed per token

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        deployment: str,
        timeout_seconds: float,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_output_tokens: int | None = None,
        json_output: bool = False,
        client: httpx.Client | None = None,
    ):
        self.url = endpoint.rstrip("/") + "/openai/v1/chat/completions"
        self.api_key = api_key
        self.model = deployment
        self.timeout_seconds = timeout_seconds
        self.system_prompt = system_prompt
        self.max_output_tokens = max_output_tokens
        self.json_output = json_output
        self.client = client or httpx.Client(timeout=timeout_seconds)

    def generate(self, question: str) -> LLMResult:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": question},
            ],
        }
        if self.max_output_tokens:
            payload["max_completion_tokens"] = self.max_output_tokens
        if self.json_output:
            payload["response_format"] = {"type": "json_object"}

        try:
            response = self.client.post(
                self.url,
                json=payload,
                headers={"api-key": self.api_key},
            )
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            raise LLMProviderTimeout(
                f"Azure OpenAI did not respond within {self.timeout_seconds} seconds"
            ) from exc
        except httpx.HTTPStatusError as exc:
            # Never include the API key in error messages.
            raise LLMProviderError(
                f"Azure OpenAI returned HTTP {exc.response.status_code}: {exc.response.text[:200]}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Could not reach Azure OpenAI: {exc}") from exc
        except ValueError as exc:
            raise LLMProviderError("Azure OpenAI returned a response that is not valid JSON") from exc

        choices = data.get("choices") or []
        answer = ""
        if choices:
            answer = ((choices[0].get("message") or {}).get("content") or "").strip()
        if not answer:
            raise LLMProviderError("Azure OpenAI returned an empty answer")

        usage = data.get("usage") or {}
        input_tokens = usage.get("prompt_tokens")
        output_tokens = usage.get("completion_tokens")
        tokens_estimated = input_tokens is None or output_tokens is None

        return LLMResult(
            answer=answer,
            provider=self.name,
            model=data.get("model", self.model),
            input_tokens=input_tokens if input_tokens is not None else estimate_tokens(question),
            output_tokens=output_tokens if output_tokens is not None else estimate_tokens(answer),
            tokens_estimated=tokens_estimated,
        )


def _optional_int(value: str | None) -> int | None:
    """Convert an environment variable to int; empty or missing means None."""
    if value is None or value.strip() == "":
        return None
    number = int(value)
    if number <= 0:
        raise ValueError("LLM_MAX_OUTPUT_TOKENS must be a positive integer")
    return number


def get_provider(
    provider_name: str | None = None,
    system_prompt: str | None = None,
    max_output_tokens: int | None = None,
    timeout_seconds: float | None = None,
    json_output: bool = False,
):
    """
    Create an LLM provider.

    Called without arguments (as main.py does), everything comes from the
    environment variables, exactly as before. Other components, such as the
    root-cause analysis service, can override individual settings.
    """
    provider_name = (provider_name or os.getenv("LLM_PROVIDER", "mock")).strip().lower()
    prompt = system_prompt or os.getenv("LLM_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)
    max_tokens = (
        max_output_tokens
        if max_output_tokens is not None
        else _optional_int(os.getenv("LLM_MAX_OUTPUT_TOKENS"))
    )

    if provider_name == "mock":
        return MockProvider()

    if provider_name == "ollama":
        return OllamaProvider(
            base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
            model=os.getenv("OLLAMA_MODEL", "llama3.2:3b"),
            timeout_seconds=(
                timeout_seconds
                if timeout_seconds is not None
                else float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "120"))
            ),
            system_prompt=prompt,
            max_output_tokens=max_tokens,
            json_output=json_output,
        )

    if provider_name == "azure_openai":
        required = ["AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_DEPLOYMENT"]
        missing = [name for name in required if not os.getenv(name, "").strip()]
        if missing:
            raise ValueError(
                "LLM_PROVIDER=azure_openai needs these environment variables: "
                + ", ".join(missing)
            )
        return AzureOpenAIProvider(
            endpoint=os.environ["AZURE_OPENAI_ENDPOINT"].strip(),
            api_key=os.environ["AZURE_OPENAI_API_KEY"].strip(),
            deployment=os.environ["AZURE_OPENAI_DEPLOYMENT"].strip(),
            timeout_seconds=(
                timeout_seconds
                if timeout_seconds is not None
                else float(os.getenv("AZURE_OPENAI_TIMEOUT_SECONDS", "60"))
            ),
            system_prompt=prompt,
            max_output_tokens=max_tokens,
            json_output=json_output,
        )

    raise ValueError(
        f"Unsupported LLM_PROVIDER '{provider_name}'. Use 'mock', 'ollama' or 'azure_openai'."
    )
