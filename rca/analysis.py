"""
Root-cause analysis (Stage 12.4.2).

1. The facts (EvidenceBundle) are given to an LLM together with strict rules.
2. The LLM must answer with JSON: summary, possible causes, recommended steps.
3. The answer is CHECKED by code:
   - every possible cause must reference real evidence IDs (E1, E2, ...);
     causes without valid evidence are moved to "unsupported_causes"
   - commands that would change the system are flagged for human review
4. If the LLM fails or returns invalid JSON, a facts-only report is produced.

The analysis only RECOMMENDS. Nothing here runs commands or changes the cluster.
"""

import json
import os
import re
import time
from dataclasses import dataclass, field

from llm_providers import LLMProviderError, get_provider
from rca.evidence import EvidenceBundle

RCA_SYSTEM_PROMPT = """You are a site reliability engineer analysing an incident in an LLM API running on Kubernetes.
Rules:
- Use ONLY the evidence provided. Never invent metrics, values, pods or events.
- Every possible cause must list the evidence IDs (like "E3") that support it.
- Say clearly when the evidence is not enough to find a cause.
- If there are no alerts and nothing unusual, say the system appears healthy.
- Recommended steps are suggestions for a human. Prefer read-only checks
  (kubectl get, kubectl describe, kubectl logs, kubectl top, PromQL queries).
- Answer with a single JSON object and nothing else."""

# Facts about this environment, so the model reads the evidence correctly and
# suggests commands with real names. Can be replaced with RCA_ENVIRONMENT_CONTEXT.
DEFAULT_ENVIRONMENT_CONTEXT = """Environment:
- Application: Deployment "llm-app" in namespace "default", Pods named llm-app-*, HPA "llm-app-hpa" (2-5 replicas, CPU target 70%).
- Monitoring: Prometheus, Alertmanager and the anomaly detector run in namespace "monitoring".
- LLM backend: Ollama on the host machine, CPU-only; normal answers take 10-60 seconds.
How to read the evidence:
- "no data" for latency, error ratio or tokens means there were no requests in the last 5 minutes. This is normal when idle and is NOT a fault.
- "anomaly_score = none" means no metric is currently anomalous. "pod_restarts_30m = none" means no restarts.
- If there are no firing alerts, no anomalies and no restarts, return an empty "possible_causes" list and say the system appears healthy.
- Facts with source "observation" are computed by rules from the other facts. Start from them.
- If alerts are pending or firing, the system is NOT healthy: explain them.
- Use the real names above in commands. Do not use placeholders such as <namespace>."""

JSON_INSTRUCTIONS = """Return JSON with exactly this structure:
{
  "summary": "one or two sentences",
  "possible_causes": [
    {"cause": "...", "confidence": "high|medium|low", "evidence_ids": ["E1"], "reasoning": "..."}
  ],
  "recommended_steps": [
    {"step": "...", "command": "optional command or PromQL"}
  ],
  "data_gaps": ["information that would help but is missing"]
}"""

# Words that indicate a command would CHANGE something (flagged for review).
CHANGING_COMMAND = re.compile(
    r"\b(delete|apply|scale|patch|edit|replace|drain|cordon|uncordon|rollout\s+restart|rollout\s+undo|exec|rm|set\s+env|label|annotate|taint)\b",
    re.IGNORECASE,
)


# Commands we recognise as read-only. Anything else is marked as unverified.
READ_ONLY_COMMAND = re.compile(r"^\s*kubectl\s+(get|describe|logs|top|explain)\b", re.IGNORECASE)

# Placeholders such as <namespace> mean the command cannot be run as written.
PLACEHOLDER = re.compile(r"<[^<>]+>")


@dataclass
class Cause:
    cause: str
    confidence: str
    evidence_ids: list[str]
    reasoning: str = ""


@dataclass
class Step:
    step: str
    command: str = ""
    changes_system: bool = False   # True = review carefully before running
    has_placeholder: bool = False  # True = contains <...> that must be filled in
    unverified: bool = False       # True = not a recognised read-only kubectl command


@dataclass
class RCAReport:
    created_at: float
    trigger: list[str]                      # alert names that started the analysis
    facts: list                             # Evidence items (confirmed, from monitoring)
    source_errors: list[str]                # monitoring sources that could not be read
    llm_status: str                         # "ok", "failed: ...", "invalid_json: ..."
    provider: str = ""
    model: str = ""
    duration_seconds: float = 0.0
    summary: str = ""
    possible_causes: list[Cause] = field(default_factory=list)
    unsupported_causes: list[Cause] = field(default_factory=list)
    recommended_steps: list[Step] = field(default_factory=list)
    data_gaps: list[str] = field(default_factory=list)


def get_rca_provider():
    """LLM provider for RCA. RCA_LLM_PROVIDER overrides LLM_PROVIDER (e.g. ollama now, azure_openai later)."""
    return get_provider(
        provider_name=os.getenv("RCA_LLM_PROVIDER") or None,
        system_prompt=RCA_SYSTEM_PROMPT,
        max_output_tokens=int(os.getenv("RCA_MAX_OUTPUT_TOKENS", "700")),
        timeout_seconds=float(os.getenv("RCA_TIMEOUT_SECONDS", "240")),
        json_output=True,
    )


def build_prompt(bundle: EvidenceBundle, trigger: list[str]) -> str:
    alerts = ", ".join(trigger) if trigger else "none (manual analysis)"
    context = os.getenv("RCA_ENVIRONMENT_CONTEXT", DEFAULT_ENVIRONMENT_CONTEXT)
    return (
        f"{context}\n\n"
        f"Alerts that triggered this analysis: {alerts}\n\n"
        f"Evidence:\n{bundle.as_text()}\n\n"
        f"{JSON_INSTRUCTIONS}"
    )


def parse_json(text: str) -> dict:
    """Parse the model output; tolerate ```json fences or text around the object."""
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise
        data = json.loads(cleaned[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def validate(data: dict, bundle: EvidenceBundle, report: RCAReport) -> None:
    """Copy the model's answer into the report, keeping only evidence-backed causes."""
    valid_ids = bundle.ids()
    report.summary = str(data.get("summary", "")).strip()

    for raw in _as_list(data.get("possible_causes")):
        if not isinstance(raw, dict):
            continue
        ids = [str(i).strip() for i in _as_list(raw.get("evidence_ids"))]
        confidence = str(raw.get("confidence", "low")).lower()
        cause = Cause(
            cause=str(raw.get("cause", "")).strip(),
            confidence=confidence if confidence in ("high", "medium", "low") else "low",
            evidence_ids=ids,
            reasoning=str(raw.get("reasoning", "")).strip(),
        )
        if not cause.cause:
            continue
        if ids and all(i in valid_ids for i in ids):
            report.possible_causes.append(cause)
        else:
            report.unsupported_causes.append(cause)

    for raw in _as_list(data.get("recommended_steps")):
        if isinstance(raw, str):
            raw = {"step": raw}
        if not isinstance(raw, dict) or not str(raw.get("step", "")).strip():
            continue
        command = str(raw.get("command") or "").strip()
        report.recommended_steps.append(Step(
            step=str(raw["step"]).strip(),
            command=command,
            changes_system=bool(CHANGING_COMMAND.search(command)),
            has_placeholder=bool(PLACEHOLDER.search(command)),
            unverified=bool(command) and not CHANGING_COMMAND.search(command)
            and not READ_ONLY_COMMAND.search(command),
        ))

    report.data_gaps = [str(g).strip() for g in _as_list(data.get("data_gaps")) if str(g).strip()]


def analyze(bundle: EvidenceBundle, trigger: list[str], provider=None) -> RCAReport:
    """Run the analysis. Never raises: on LLM problems a facts-only report is returned."""
    start = time.perf_counter()
    report = RCAReport(
        created_at=time.time(),
        trigger=trigger,
        facts=bundle.items,
        source_errors=bundle.errors,
        llm_status="ok",
    )
    try:
        provider = provider or get_rca_provider()
        report.provider = getattr(provider, "name", "")
        report.model = getattr(provider, "model", "")
        result = provider.generate(build_prompt(bundle, trigger))
        validate(parse_json(result.answer), bundle, report)
    except (LLMProviderError, ValueError) as exc:   # JSONDecodeError is a ValueError
        status = "invalid_json" if isinstance(exc, ValueError) else "failed"
        report.llm_status = f"{status}: {exc}"[:300]
        report.summary = "Automatic analysis unavailable. Review the confirmed facts below."
    report.duration_seconds = round(time.perf_counter() - start, 2)
    return report


def render_text(report: RCAReport) -> str:
    """Human-readable report. Facts and AI interpretation are clearly separated."""
    lines = [
        "=== Root-cause analysis (recommendations only - nothing was changed) ===",
        f"Triggered by: {', '.join(report.trigger) or 'manual run'}",
        f"Analysis: {report.llm_status} | provider={report.provider or '-'} model={report.model or '-'} "
        f"| {report.duration_seconds} s",
        "",
        f"SUMMARY (AI): {report.summary or '-'}",
        "",
        "KEY OBSERVATIONS (computed from the facts by rules, no AI):",
    ]
    observations = [e for e in report.facts if e.source == "observation"]
    lines += [f"  [{e.id}] {e.name}: {e.value}  ({e.detail})" for e in observations] or ["  - none"]
    lines += ["", "CONFIRMED FACTS (from monitoring):"]
    for e in report.facts:
        if e.source == "observation":
            continue
        line = f"  [{e.id}] {e.name} = {e.value}"
        if e.source == "prometheus:alerts" and e.detail:
            line += f"  ({e.detail})"
        lines.append(line)
    if report.source_errors:
        lines.append("  Could not read: " + "; ".join(report.source_errors))

    lines += ["", "POSSIBLE CAUSES (AI interpretation - not confirmed):"]
    if report.possible_causes:
        for c in report.possible_causes:
            lines.append(f"  - [{c.confidence}] {c.cause} (evidence: {', '.join(c.evidence_ids)})")
            if c.reasoning:
                lines.append(f"      why: {c.reasoning}")
    else:
        lines.append("  - none supported by the evidence")
    if report.unsupported_causes:
        lines.append("  Discarded (no valid evidence): " + "; ".join(c.cause for c in report.unsupported_causes))

    lines += ["", "RECOMMENDED NEXT STEPS (for a human to decide):"]
    for s in report.recommended_steps or []:
        flag = "  [CHANGES THE SYSTEM - review before running]" if s.changes_system else ""
        if s.has_placeholder:
            flag += "  [contains placeholders - fill in before running]"
        if s.unverified:
            flag += "  [not a recognised read-only kubectl command - check it first]"
        lines.append(f"  - {s.step}" + (f"\n      {s.command}{flag}" if s.command else ""))
    if not report.recommended_steps:
        lines.append("  - none")
    if report.data_gaps:
        lines += ["", "MISSING INFORMATION:"] + [f"  - {g}" for g in report.data_gaps]
    return "\n".join(lines)


if __name__ == "__main__":
    # Local run: $env:RCA_LLM_PROVIDER="ollama"; python -m rca.analysis
    import httpx
    from rca.evidence import collect_evidence, default_settings

    prometheus_url, backend = default_settings()
    evidence = collect_evidence(httpx.Client(timeout=15), prometheus_url, backend or "http://localhost:11434")
    print(render_text(analyze(evidence, trigger=[])))
