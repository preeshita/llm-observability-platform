import logging
import time
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from langfuse import observe, get_client
from llm_providers import (
    LLMProviderError,
    LLMProviderTimeout,
    LLMResult,
    get_provider,
)
from llm_cost import calculate_cost, load_prices_from_env
from dotenv import load_dotenv
from json_logging import log_event, setup_logging
from tracing import setup_tracing
load_dotenv()

# Structured logs (LOG_FORMAT=json in Kubernetes, readable text locally).
setup_logging("llm-app")
log = logging.getLogger("llm_app")


from prometheus_client import (
    Counter,
    Histogram,
    make_asgi_app
)

app = FastAPI(
    title="LLM Observability Platform",
    description="AI API with performance monitoring",
    version="1.0.0"
)

# OpenTelemetry traces to Tempo (only when OTEL_EXPORTER_OTLP_ENDPOINT is set).
# Must run before the first Langfuse call so both use the same TracerProvider.
setup_tracing("llm-app", app)

# Prometheus metrics
# "provider" and "model" labels show which LLM handled each request.
REQUEST_COUNT = Counter(
    "llm_requests_total",
    "Total number of LLM API requests",
    ["status", "provider", "model"]
)

# Latency buckets: Prometheus defaults (up to 10 s) plus larger buckets,
# because real local LLM responses can take 10-120 seconds.
LATENCY_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0,
    2.5, 5.0, 7.5, 10.0, 15.0, 20.0, 30.0, 45.0, 60.0, 90.0, 120.0
)

REQUEST_LATENCY = Histogram(
    "llm_request_latency_seconds",
    "Time taken to process LLM requests",
    ["provider", "model"],
    buckets=LATENCY_BUCKETS
)

TOKEN_COUNT = Counter(
    "llm_tokens_total",
    "Total tokens processed",
    ["token_type", "provider", "model"]
)

ERROR_COUNT = Counter(
    "llm_errors_total",
    "Total number of LLM API errors",
    ["provider", "model"]
)

COST_TOTAL = Counter(
    "llm_cost_usd_total",
    "Calculated API cost in USD (reported tokens x configured price). Hosted providers only.",
    ["provider", "model"]
)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


@app.get("/")
def home():
    return {
        "message": "LLM Observability Platform is running!"
    }


@app.get("/health")
def health():
    return {"status": "healthy"}


# The LLM provider is chosen once at startup from the LLM_PROVIDER
# environment variable ("mock" by default, "ollama" or "azure_openai").
provider = get_provider()

# Prices are only used for hosted, billed providers (not mock or Ollama).
prices = load_prices_from_env() if getattr(provider, "billable", False) else None


def provider_labels():
    """Provider and configured model name, used as metric labels."""
    return (
        getattr(provider, "name", "unknown"),
        getattr(provider, "model", "unknown"),
    )


def initialise_metrics():
    """Create the labelled series at startup so dashboards show 0 instead of 'No data'."""
    provider_name, model = provider_labels()
    for status in ("success", "error"):
        REQUEST_COUNT.labels(status=status, provider=provider_name, model=model)
    for token_type in ("input", "output"):
        TOKEN_COUNT.labels(token_type=token_type, provider=provider_name, model=model)
    ERROR_COUNT.labels(provider=provider_name, model=model)
    REQUEST_LATENCY.labels(provider=provider_name, model=model)
    if prices is not None:
        COST_TOTAL.labels(provider=provider_name, model=model)


initialise_metrics()


def record_error(start_time: float, http_status: int, error: Exception):
    provider_name, model = provider_labels()
    REQUEST_COUNT.labels(status="error", provider=provider_name, model=model).inc()
    ERROR_COUNT.labels(provider=provider_name, model=model).inc()
    # The question text and the error message are not logged (they may contain user data).
    log_event(
        log, logging.WARNING, "LLM request failed",
        event="llm_request",
        status="error",
        http_status=http_status,
        error_type=type(error).__name__,
        provider=provider_name,
        model=model,
        latency_seconds=round(time.perf_counter() - start_time, 3),
    )


@observe(name="llm-response", as_type="generation")
def generate_llm_response(question: str) -> LLMResult:
    result = provider.generate(question)

    # Attach model and token usage to the Langfuse generation.
    # Tracing problems must never break the API, so errors are ignored here.
    try:
        get_client().update_current_generation(
            model=result.model,
            usage_details={
                "input": result.input_tokens,
                "output": result.output_tokens,
            },
            metadata={
                "provider": result.provider,
                "tokens_estimated": result.tokens_estimated,
            },
        )
    except Exception:
        pass

    return result


@app.post("/ask")
def ask(payload: Question):
    start_time = time.perf_counter()

    try:
        # Generate the response and capture it in Langfuse
        result = generate_llm_response(payload.question)

    except LLMProviderTimeout as error:
        record_error(start_time, 504, error)
        raise HTTPException(
            status_code=504,
            detail="LLM provider timed out"
        )

    except LLMProviderError as error:
        record_error(start_time, 502, error)
        raise HTTPException(
            status_code=502,
            detail="LLM provider request failed"
        )

    except Exception as error:
        record_error(start_time, 500, error)
        raise HTTPException(
            status_code=500,
            detail="Request processing failed"
        )

    latency = time.perf_counter() - start_time
    provider_name, model = provider_labels()

    REQUEST_COUNT.labels(status="success", provider=provider_name, model=model).inc()
    REQUEST_LATENCY.labels(provider=provider_name, model=model).observe(latency)

    TOKEN_COUNT.labels(token_type="input", provider=provider_name, model=model).inc(result.input_tokens)
    TOKEN_COUNT.labels(token_type="output", provider=provider_name, model=model).inc(result.output_tokens)

    cost_usd = None
    if prices is not None:
        cost_usd = calculate_cost(result.input_tokens, result.output_tokens, prices)
        COST_TOTAL.labels(provider=provider_name, model=model).inc(cost_usd)

    log_event(
        log, logging.INFO, "LLM request completed",
        event="llm_request",
        status="success",
        http_status=200,
        provider=result.provider,
        model=result.model,
        latency_seconds=round(latency, 3),
        question_chars=len(payload.question),
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        tokens_estimated=result.tokens_estimated,
        cost_usd=round(cost_usd, 8) if cost_usd is not None else None,
    )

    return {
        "answer": result.answer,
        "model": result.model,
        "provider": result.provider,
        "latency_ms": round(latency * 1000, 2),
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "total_tokens": result.input_tokens + result.output_tokens,
        "tokens_estimated": result.tokens_estimated,
        # None for local providers (mock, Ollama): no API billing.
        "cost_usd": round(cost_usd, 8) if cost_usd is not None else None
    }


# Expose Prometheus metrics
metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)
