"""
Question types the assistant understands (Stage 12.5.1, approach A).

Each question is matched to ONE known type by keywords. For that type the
assistant runs fixed, tested PromQL queries - it never writes queries itself.
Unknown questions get a clear "I can't answer that yet" plus examples.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Intent:
    name: str
    description: str
    example: str
    keywords: tuple[str, ...]


# Order matters: more specific types come first and win ties.
INTENTS = [
    Intent("investigate_first", "What to look at first, based on current alerts and observations",
           "What should I investigate first?",
           ("investigate", "look at first", "priority", "where should i start", "what should i check")),
    Intent("provider_comparison", "Compare providers/models by requests, latency, tokens and cost",
           "Which model or provider is more expensive?",
           ("provider", "model", "expensive", "cheaper", "compare", "comparison")),
    Intent("cost", "Calculated LLM API cost over the last 24 hours",
           "How much did the LLM API cost today?",
           ("cost", "spend", "spent", "price", "bill", "billing", "money", "dollar", "usd")),
    Intent("restarts", "Pod restarts and the reason of the last termination",
           "What caused the recent Pod restart?",
           ("restart", "restarted", "crash", "crashed", "oomkilled", "killed")),
    Intent("alerts", "Pending and firing alerts",
           "Are any Prometheus alerts firing?",
           ("alert", "alerts", "firing", "pending", "alarm")),
    Intent("top_cpu_pod", "CPU usage per Pod",
           "Which Pod is consuming the most CPU?",
           ("cpu", "processor", "cores")),
    Intent("top_memory_pod", "Memory usage per Pod",
           "Which Pod is using the most memory?",
           ("memory", "ram", "mib", "oom")),
    Intent("latency", "Request latency now and over the last hour, with related signals",
           "Why did latency increase?",
           ("latency", "slow", "response time", "p95", "fast", "duration")),
    Intent("error_rate", "Error rate and failed requests",
           "What is the current API error rate?",
           ("error", "errors", "fail", "failed", "failing", "failure", "5xx", "502", "504")),
    Intent("traffic", "Request rate and number of requests",
           "How many requests did the API get in the last hour?",
           ("request", "requests", "traffic", "throughput", "load", "how many", "rps")),
    Intent("health", "Overall health check of the application",
           "Is my application healthy?",
           ("health", "healthy", "status", "ok", "working", "up", "running", "fine", "down")),
]

BY_NAME = {intent.name: intent for intent in INTENTS}


def match_intent(question: str) -> Intent | None:
    """Return the best matching question type, or None if nothing matches."""
    text = " " + re.sub(r"[^a-z0-9 ]+", " ", question.lower()) + " "
    best, best_score = None, 0
    for intent in INTENTS:
        score = sum(1 for keyword in intent.keywords if f" {keyword} " in text)
        if score > best_score:          # strictly greater: earlier (more specific) types win ties
            best, best_score = intent, score
    return best


def supported_questions() -> list[str]:
    return [intent.example for intent in INTENTS]
