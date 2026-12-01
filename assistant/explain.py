"""
AI interpretation for assistant answers (Stage 12.5.2).

The LLM only EXPLAINS data that code has already retrieved. It is used for
"why" questions and non-trivial situations; simple factual questions are
answered from data alone (fast, no AI).

Grounding check: every number in the AI text must appear in the retrieved
data. Numbers that do not are listed as "unverified".
"""

import os
import re

from assistant.data import Answer
from llm_providers import LLMProviderError, get_provider

ASSISTANT_SYSTEM_PROMPT = """You are an observability assistant for an LLM API running on Kubernetes
(Deployment "llm-app", namespace "default"; monitoring in namespace "monitoring"; Ollama on the host, CPU-only).
Rules:
- Explain the DATA you are given in 2-4 short sentences. Use ONLY that data.
- Never invent numbers, Pods, alerts or events. If the data is not enough, say so.
- "no data" for latency or errors means there were no requests - that is not a fault.
- Do not repeat every value; explain what it means and what a person could check next.
- Plain text only."""

# Question types that need an explanation; others are answered from data alone.
EXPLAIN_ALWAYS = {"latency", "investigate_first"}
NUMBER = re.compile(r"\d+(?:\.\d+)?")


def needs_explanation(answer: Answer) -> bool:
    if answer.intent == "unknown" or answer.errors and not answer.data:
        return False
    if answer.intent in EXPLAIN_ALWAYS or "why" in answer.question.lower().split():
        return True
    if answer.intent == "health" and answer.headline.startswith("Not healthy"):
        return True
    if answer.intent == "restarts" and "restarted in the last hour" in answer.headline \
            and not answer.headline.startswith("No "):
        return True
    return False


def get_assistant_provider():
    name = os.getenv("ASSISTANT_LLM_PROVIDER") or os.getenv("RCA_LLM_PROVIDER") or None
    return get_provider(
        provider_name=name,
        system_prompt=ASSISTANT_SYSTEM_PROMPT,
        max_output_tokens=int(os.getenv("ASSISTANT_MAX_OUTPUT_TOKENS", "250")),
        timeout_seconds=float(os.getenv("ASSISTANT_TIMEOUT_SECONDS", "180")),
    )


def build_prompt(answer: Answer) -> str:
    data = "\n".join(f"- {line}" for line in answer.data)
    return (f"Question: {answer.question}\n\n"
            f"Answer computed from data: {answer.headline}\n\n"
            f"DATA:\n{data}\n\n"
            "Explain this for the person who asked.")


def unverified_numbers(text: str, answer: Answer) -> list[str]:
    """Numbers in the AI text that do not appear anywhere in the retrieved data."""
    source = answer.headline + "\n" + "\n".join(answer.data) + "\n" + answer.question
    known = set(NUMBER.findall(source))
    # Accept a number written without trailing zeros, e.g. "0.44" for "0.440".
    known |= {n.rstrip("0").rstrip(".") for n in known if "." in n}
    found = []
    for number in NUMBER.findall(text):
        normalized = number.rstrip("0").rstrip(".") if "." in number else number
        if number not in known and normalized not in known and number not in found:
            found.append(number)
    return found


def add_interpretation(answer: Answer, provider=None, force: bool | None = None) -> Answer:
    """Add an AI explanation if needed (or forced). Never raises."""
    wanted = needs_explanation(answer) if force is None else force
    if not wanted or answer.intent == "unknown":
        return answer
    try:
        provider = provider or get_assistant_provider()
        text = provider.generate(build_prompt(answer)).answer.strip()
        answer.interpretation = text
        answer.interpretation_status = "ok"
        answer.unverified_numbers = unverified_numbers(text, answer)
    except (LLMProviderError, ValueError) as exc:
        answer.interpretation_status = f"failed: {exc}"[:200]
    return answer
