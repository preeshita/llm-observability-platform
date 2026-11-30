"""
Cost calculation for hosted (billed) LLM providers.

Cost = input_tokens  x input price  / 1,000,000
     + output_tokens x output price / 1,000,000

Prices are NOT hardcoded, because provider prices differ by model, region and
deployment type, and they change over time. They are configured with:

    LLM_INPUT_PRICE_PER_MILLION_TOKENS    e.g. "0.15"  (USD per 1M input tokens)
    LLM_OUTPUT_PRICE_PER_MILLION_TOKENS   e.g. "0.60"  (USD per 1M output tokens)

The result is a *calculated* cost (reported tokens x configured price),
not the provider's invoice. Local providers (mock, Ollama) have no API
billing, so no cost is calculated for them.
"""

import os
from dataclasses import dataclass


@dataclass
class TokenPrices:
    input_per_million: float
    output_per_million: float


def _price(name: str) -> float | None:
    value = os.getenv(name, "").strip()
    if value == "":
        return None
    number = float(value)
    if number < 0:
        raise ValueError(f"{name} must not be negative")
    return number


def load_prices_from_env() -> TokenPrices | None:
    """Return the configured prices, or None if no prices are configured."""
    input_price = _price("LLM_INPUT_PRICE_PER_MILLION_TOKENS")
    output_price = _price("LLM_OUTPUT_PRICE_PER_MILLION_TOKENS")

    if input_price is None and output_price is None:
        return None
    if input_price is None or output_price is None:
        raise ValueError(
            "Set both LLM_INPUT_PRICE_PER_MILLION_TOKENS and "
            "LLM_OUTPUT_PRICE_PER_MILLION_TOKENS, or neither"
        )
    return TokenPrices(input_per_million=input_price, output_per_million=output_price)


def calculate_cost(input_tokens: int, output_tokens: int, prices: TokenPrices) -> float:
    """Calculated cost in USD for one request."""
    return (
        input_tokens * prices.input_per_million
        + output_tokens * prices.output_per_million
    ) / 1_000_000
