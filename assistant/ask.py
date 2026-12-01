"""
Command-line observability assistant.

    python -m assistant.ask "Which pod is using the most CPU?"
    python -m assistant.ask --explain "Is my application healthy?"     # force an AI explanation
    python -m assistant.ask --no-explain "Why did latency increase?"   # data only
    python -m assistant.ask --list
"""

import argparse
import os

import httpx

from assistant.data import Answer, retrieve
from assistant.intents import match_intent, supported_questions


def answer_question(question: str, client: httpx.Client, prometheus_url: str) -> Answer:
    intent = match_intent(question)
    if intent is None:
        return Answer(question=question, intent="unknown",
                      headline="I can't answer that yet. I can answer questions like: "
                               + "; ".join(supported_questions()))
    return retrieve(intent, question, client, prometheus_url)


def render(answer: Answer) -> str:
    label = "ANSWER" if answer.intent == "unknown" else "ANSWER (computed from data, no AI)"
    lines = [f"Q: {answer.question}", f"Question type: {answer.intent}", "", f"{label}: {answer.headline}"]
    if answer.data:
        lines += ["", "DATA (retrieved from Prometheus):"] + [f"  - {line}" for line in answer.data]
    if answer.interpretation_status == "ok":
        lines += ["", f"INTERPRETATION (AI, not confirmed): {answer.interpretation}"]
        if answer.unverified_numbers:
            lines.append("  [warning: these numbers are not in the data: "
                         + ", ".join(answer.unverified_numbers) + "]")
    elif answer.interpretation_status.startswith("failed"):
        lines += ["", f"INTERPRETATION (AI): unavailable ({answer.interpretation_status})"]
    if answer.errors:
        lines += ["", "Could not read: " + "; ".join(answer.errors)]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask the observability assistant")
    parser.add_argument("question", nargs="*", help="your question")
    parser.add_argument("--list", action="store_true", help="show supported question types")
    parser.add_argument("--explain", dest="explain", action="store_true", default=None,
                        help="always add an AI explanation")
    parser.add_argument("--no-explain", dest="explain", action="store_false",
                        help="never add an AI explanation")
    args = parser.parse_args()
    if args.list or not args.question:
        print("Supported questions:\n" + "\n".join(f"  - {q}" for q in supported_questions()))
        return
    prometheus_url = os.getenv("PROMETHEUS_URL", "http://localhost:30090")
    from assistant.explain import add_interpretation
    with httpx.Client(timeout=15) as client:
        answer = answer_question(" ".join(args.question), client, prometheus_url)
    if answer.interpretation_status == "skipped":
        add_interpretation(answer, force=args.explain)
    print(render(answer))


if __name__ == "__main__":
    main()
