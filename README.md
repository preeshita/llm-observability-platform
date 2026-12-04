# LLM Observability Platform

A Kubernetes-deployed observability platform for monitoring an LLM-powered question-answering API. It combines application metrics, LLM tracing, infrastructure monitoring, autoscaling, alerting, service-level objective (SLO) views, statistical anomaly detection, alert-triggered root-cause analysis, and an observability assistant in one local development environment.

> **Project status:** Local portfolio project. The `/ask` endpoint can call a real local LLM through **Ollama** (`llama3.2:3b`, CPU-only), selected with `LLM_PROVIDER=ollama`. The original mock response remains available as the default provider (`LLM_PROVIDER=mock`) and is used in CI. With Ollama, input/output token counts are the counts reported by Ollama; with the mock provider they are estimated from text length. An Azure OpenAI provider (`LLM_PROVIDER=azure_openai`) is implemented and covered by mocked tests, but has not yet been tested against a live Azure deployment. All metrics carry `provider` and `model` labels. A calculated API cost metric exists for hosted providers; it has not yet been validated with live Azure usage.

## Why this project?

AI-backed services can fail in ways that are difficult to diagnose from application logs alone. A service may respond slowly, return errors, consume more resources than expected, restart repeatedly, or become overloaded as traffic increases.

This project demonstrates how to build an observability workflow around an API:

- Measure request volume, throughput, errors, and latency.
- Track input/output token usage per provider and model (reported by Ollama for real requests, estimated for the mock provider).
- Calculate API cost for hosted providers from reported tokens and configured prices.
- Capture request traces with Langfuse instrumentation.
- Discover Kubernetes application Pods dynamically.
- Monitor Pod health, restarts, Deployment replicas, HPA behavior, CPU, and memory.
- Visualize application and infrastructure signals in Grafana.
- Evaluate example availability and latency SLOs.
- Trigger Prometheus alerts and route notifications through Alertmanager to a local webhook receiver.
- Exercise the service with Locust and observe how Kubernetes responds.
- Detect unusual behaviour with a statistical anomaly detector.
- Produce an automatic first-step root-cause analysis when an alert fires.
- Answer questions about the system's state from real monitoring data.

## Architecture

```mermaid
flowchart TB
    U[Client / Locust] -->|HTTP request| S[Kubernetes NodePort Service :30080]
    S --> A[FastAPI application Pods]
    A -->|/api/chat via host.docker.internal:11434| O[Ollama on Windows host<br/>llama3.2:3b, CPU-only]
    A -->|Application metrics :8000/metrics| P[Prometheus :30090]
    A -->|Trace instrumentation| L[Langfuse Cloud]
    P -->|PromQL queries| G[Grafana :3000]
    P -->|Alert rules| AM[Alertmanager :30093]
    AM -->|Webhook POST| W[Local alert receiver :5001]
    K[Kubernetes API] -->|Pod discovery and cluster state| P
    KS[kube-state-metrics] -->|Kubernetes object metrics| P
    MS[Metrics Server] -->|Resource metrics for HPA / kubectl top| K
    H[Horizontal Pod Autoscaler] -->|Scale Deployment| A
    P -->|Range queries every 60 s| AD[Anomaly detector<br/>robust z-score]
    AD -->|Anomaly metrics :9105/metrics| P
    AM -->|Firing alerts webhook| RCA[RCA service<br/>rules + LLM]
    RCA -->|Evidence queries| P
    RCA -->|Analysis prompt| O
    Q[User question] -->|POST /assistant/ask| RCA
```

### Request and monitoring flow

1. A client or Locust sends an HTTP request to the Kubernetes NodePort Service.
2. Kubernetes forwards the request to one of the FastAPI application Pods.
3. FastAPI sends the question to the configured LLM provider. With `LLM_PROVIDER=ollama`, the Pod calls Ollama on the Windows host through `http://host.docker.internal:11434/api/chat`. FastAPI then updates Prometheus counters and latency histograms using the token counts Ollama reports.
4. Prometheus discovers eligible application Pods and scrapes their `/metrics` endpoints.
5. Grafana queries Prometheus using PromQL and renders dashboards.
6. Prometheus evaluates alert rules. Firing alerts are sent to Alertmanager.
7. Alertmanager groups and routes notifications to the in-cluster webhook receiver.
8. Kubernetes monitoring metrics and resource metrics provide context about Pod health, scaling, CPU, and memory.
9. Langfuse receives instrumented traces of each generation (observation name `llm-response`).
10. The anomaly detector queries Prometheus every 60 seconds, compares the latest value of seven key metrics with their recent normal behaviour, and publishes the results as Prometheus metrics, which feed a Grafana dashboard and two alert rules.
11. When an alert fires, Alertmanager also sends it to the root-cause analysis (RCA) service. The service collects evidence from Prometheus, computes rule-based observations, asks an LLM for a structured analysis, validates the answer, and stores a report that a human can read. It only recommends; it never changes the cluster.
12. A person can ask the observability assistant (served by the same Pod) questions such as "Is my application healthy?". It answers from fixed Prometheus queries and adds an AI explanation only where it helps.

## Technology stack

| Technology | Role in this project |
|---|---|
| Python 3.12 | Application and test runtime |
| FastAPI | HTTP API and interactive API documentation |
| Prometheus client | Exposes application metrics |
| Prometheus | Scrapes metrics, stores time series, evaluates alert rules, and serves PromQL |
| Grafana | Dashboards and visual analysis |
| Langfuse SDK | LLM-style request tracing/instrumentation |
| Ollama | Local LLM inference server (`llama3.2:3b`, CPU-only on the development laptop) |
| httpx | HTTP client used by the application to call Ollama |
| Docker | Packages the API into a container image |
| Docker Compose | Runs the initial local container-based stack |
| Kubernetes (Docker Desktop) | Runs and manages the application and monitoring components locally |
| kube-state-metrics | Exposes Kubernetes object-state metrics |
| Metrics Server | Supplies resource metrics used by `kubectl top` and HPA |
| Alertmanager | Groups and routes Prometheus alert notifications |
| Python standard-library HTTP server | Receives Alertmanager webhook notifications |
| Locust | Generates load against the API |
| Pytest | Runs automated application tests |
| Git and GitHub | Source control and repository hosting |
| GitHub Actions | Runs CI checks |
| GitHub Container Registry (GHCR) | Stores the built container image |

## Dashboards

The project includes six Grafana dashboards. Add your actual Grafana screenshots to `docs/images/` using the filenames below. The image references are ready; the screenshots are not fabricated or embedded in this repository automatically.

### 1. LLM Observability Dashboard

![LLM Observability Dashboard](docs/images/llm-observability-dashboard.png)

Shows application-level API behavior, including total requests, request throughput, errors, average latency, P95 latency, and input/output token rates.

**Why it helps:** Quickly answers whether the API is receiving traffic, how quickly it responds, whether errors are occurring, and how request behavior changes under load.

### 2. Kubernetes Observability Dashboard

![Kubernetes Observability Dashboard – part 1](docs/images/kubernetes-observability-dashboard_1.png)

![Kubernetes Observability Dashboard – part 2](docs/images/kubernetes-observability-dashboard_2.png)

Shows running, pending, and failed Pods; Pod restart activity; desired and available Deployment replicas; and HPA current and desired replica counts.

**Why it helps:** Helps identify unhealthy Pods, failed rollouts, restart loops, replica shortages, and autoscaling behavior.

### 3. Kubernetes Resource Monitoring Dashboard

![Kubernetes Resource Monitoring Dashboard](docs/images/kubernetes-resource-monitoring-dashboard.png)

Shows total application CPU usage, total application memory working set, CPU usage per Pod, and memory usage per Pod.

**Why it helps:** Helps investigate resource consumption, compare Pods, identify unusually high CPU or memory use, and understand whether resource limits or scaling settings may need attention.

### 4. LLM Service Level Objectives (SLO) Dashboard

![LLM Service Level Objectives Dashboard](docs/images/llm-slo-dashboard.png)

Tracks example service indicators, including availability, requests completed within 60 seconds, estimated availability error-budget remaining, total requests, P95 latency, and successful versus failed requests.

**Why it helps:** Turns raw telemetry into service-level indicators that can be compared with explicit targets. The current demonstration targets are 99% availability and 95% of requests completed within 60 seconds; they are portfolio-demo targets, not contractual production SLAs.

> **Why 60 seconds?** The original latency target (one second, bucket `le="1.0"`) suited the mock provider (~0.1 s). Real CPU-only inference with `llama3.2:3b` takes roughly 8–45 seconds for a single short answer, so the latency SLI now uses the `le="60.0"` histogram bucket. The latency histogram was extended with 15, 20, 30, 45, 60, 90 and 120 second buckets; the original buckets, including `le="1.0"`, are unchanged.

> **SLO data note:** The latency panel uses a 1-day window. Requests recorded before the real LLM was introduced have no `le="60.0"` bucket, so a 7-day window that still contains those requests reports a misleadingly low value. The window can return to 7 days once it contains only real-LLM traffic. The displayed values are based only on samples Prometheus has actually collected.

### 5. LLM Provider Comparison Dashboard

![LLM Provider Comparison Dashboard](docs/images/llm-provider-comparison-dashboard.png)

Compares providers and models side by side: successful requests, P95 latency, average output tokens per request, error rate, and calculated API cost. Every query groups by the `provider` and `model` labels, so a newly configured provider appears automatically.

**Why it helps:** Shows the trade-off between providers, for example local inference (no API cost, higher latency on CPU) versus a hosted API (lower latency, cost per token). The cost panel shows no data while only local providers are in use.

### 6. LLM Anomaly Detection Dashboard

![LLM Anomaly Detection Dashboard](docs/images/llm-anomaly-detection-dashboard.png)

Shows the anomaly detector's results: anomaly status per metric, anomaly score over time with the 3.5 threshold line, whether enough data was available, P95 latency compared with its normal level, and the time since the detector's last check.

**Why it helps:** Fixed thresholds only catch values above a chosen number. This dashboard shows values that are unusual compared with the system's own recent behaviour, even when they are below a fixed alert threshold.

## Anomaly detection

A separate component (`anomaly_detector/`) runs as its own Kubernetes Deployment in the `monitoring` namespace. It reuses the application image with a different start command.

**Method: robust z-score.** For each metric, the detector reads the last 6 hours from Prometheus (1-minute resolution) and compares the latest value with that baseline:

```text
score = 0.6745 × (current − median(baseline)) / MAD(baseline)
MAD   = median(|x − median(baseline)|)
```

A score above **3.5** is flagged as an anomaly. The median and the median absolute deviation (MAD) are used instead of the mean and standard deviation because a few old spikes in the baseline do not distort them. The most recent 5 minutes are excluded from the baseline, so an ongoing anomaly does not immediately become "normal". If MAD is zero, the mean absolute deviation is used; if the baseline is completely constant, any change receives a fixed score of 10.

**Why this method:** It is simple, explainable ("latency is 4.2 typical deviations above normal"), and works with little data. Machine-learning methods such as Isolation Forest need large amounts of steady training data, which this test environment does not have. This is statistical anomaly detection, not a trained ML model.

**Watched metrics** (only unusually high values are flagged):

| Metric | Source |
|---|---|
| `p95_latency_seconds` | P95 of `llm_request_latency_seconds` |
| `error_ratio` | Failed share of `llm_requests_total` |
| `request_rate` | Requests per second |
| `output_tokens_per_request` | Output tokens per successful request |
| `cost_usd_per_hour` | Rate of `llm_cost_usd_total` (hosted providers only) |
| `app_cpu_cores` | Total CPU of all application Pods |
| `app_memory_bytes` | Total memory working set of all application Pods |

CPU and memory are watched as totals across all Pods (whole-system behaviour). Individual Pods are still covered by the per-Pod `HighApplicationCPU`, `HighApplicationMemory` and `ApplicationPodRestart` alerts.

**Exported metrics:** `llm_anomaly_score{metric}`, `llm_anomaly_detected{metric}`, `llm_anomaly_data_available{metric}`, `llm_anomaly_current_value{metric}`, `llm_anomaly_baseline_median{metric}`, `llm_anomaly_last_run_timestamp_seconds`, `llm_anomaly_query_errors_total{metric}`.

When a metric has no current value (for example, latency while there is no traffic) or fewer than 30 baseline samples, the detector reports "not enough data" instead of guessing.

**Settings:** `PROMETHEUS_URL`, `ANOMALY_BASELINE_HOURS` (6), `ANOMALY_STEP_SECONDS` (60), `ANOMALY_EXCLUDE_RECENT_MINUTES` (5), `ANOMALY_THRESHOLD` (3.5), `ANOMALY_MIN_SAMPLES` (30), `ANOMALY_INTERVAL_SECONDS` (60), `ANOMALY_PORT` (9105).

Run a single check locally against Kubernetes Prometheus:

```powershell
python -m anomaly_detector.service --once
```

### Induced anomaly test

A CPU-bound loop was run inside one application Pod for 10 minutes to simulate a runaway process:

```powershell
kubectl exec deploy/llm-app -- python -c "import time; end=time.time()+600; exec('while time.time()<end: pass')"
```

Observed results:

- The `app_cpu_cores` anomaly score reached about **210** (threshold 3.5).
- `LLMMetricAnomaly` fired for `app_cpu_cores` and was delivered through Alertmanager to the webhook receiver.
- The fixed-threshold `HighApplicationCPU` alert entered the Pending state.
- The HPA scaled the Deployment from 2 to 5 replicas (CPU 103% of the 70% target) and returned to 2 replicas after the load ended.
- `LLMMetricAnomaly` also fired for `app_memory_bytes`. This was a side effect of scaling: five Pods use more total memory than two. Because CPU and memory are watched as totals, scaling events can appear as anomalies.
- After the HPA scaled down, the anomaly alerts resolved.

These are results from one local test run.

## Root-cause analysis

The RCA service (`rca/`) runs as its own Kubernetes Deployment (`rca-service`, namespace `monitoring`) and is triggered automatically by Alertmanager. It produces a report for a human to review. **It recommends only: it never runs commands or changes the cluster.**

```text
Alertmanager (firing alert)
  → 1. Evidence: facts from Prometheus and kube-state-metrics, each with an ID (E1, E2, …)   [no AI]
  → 2. Key observations: simple rules over the facts                                        [no AI]
  → 3. LLM analysis: summary, possible causes, next steps as JSON                           [AI]
  → 4. Validation: causes must cite existing fact IDs; risky commands are flagged            [no AI]
  → report at http://localhost:30110/reports/latest
```

**Evidence collected:** active alerts with labels, P95 latency, error ratio, request rate, total and per-Pod CPU and memory, desired and available replicas, HPA current and maximum replicas, Pod restarts in the last 30 minutes, flagged anomalies, and whether the LLM backend responds. If a source cannot be read, the report says so instead of failing.

**Rule-based key observations** (computed without AI) include: which alerts are active, whether one Pod uses most of the application CPU, whether the HPA is at its maximum, missing replicas, restarted Pods, anomalous metrics, and an unreachable LLM backend.

**Safety checks on the LLM output:**

- A possible cause must cite fact IDs that exist. Causes without valid evidence are listed as discarded.
- Commands that would change the system (`delete`, `scale`, `rollout restart`, `apply`, …) are marked for review; commands with placeholders such as `<namespace>` and commands that are not recognised read-only `kubectl` commands are also marked.
- If the LLM fails or returns invalid JSON, a facts-only report is produced.

The report separates **confirmed facts (from monitoring)** from **possible causes (AI interpretation, not confirmed)**.

**Automatic triggering:** Alertmanager sends notifications to `POST /alertmanager` in addition to the existing webhook receiver. Only firing alerts are analysed. The same alert group is analysed at most once per 15-minute cooldown, and at most five analyses wait in the queue; one runs at a time.

**Settings:** `RCA_LLM_PROVIDER` (`ollama` now; `azure_openai` is supported), `RCA_MAX_OUTPUT_TOKENS` (700), `RCA_TIMEOUT_SECONDS` (240), `RCA_COOLDOWN_MINUTES` (15), `RCA_MAX_QUEUE` (5), `RCA_ENVIRONMENT_CONTEXT` (optional prompt context), `PROMETHEUS_URL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`.

**Service metrics:** `llm_rca_webhooks_total{result}`, `llm_rca_runs_total{llm_status}`, `llm_rca_duration_seconds`, `llm_rca_queue_size`.

Run locally:

```powershell
$env:RCA_LLM_PROVIDER = "ollama"
python -m rca.analysis                                  # one analysis of the current state
python -m uvicorn rca.service:app --port 9110           # the webhook service
```

### End-to-end test

The same CPU-bound loop as in the anomaly test was run inside one application Pod. Observed results (one local run, `llama3.2:3b` on CPU):

- `HighApplicationCPU` fired for Pod `llm-app-…-qqb2w`. Alertmanager delivered it to the RCA service, which queued it (`llm_rca_webhooks_total{result="queued"} = 1`) and started the analysis automatically.
- The rule-based observations identified the cause: the Pod used **94% of application CPU (0.438 of 0.468 cores)**, and the HPA was at its maximum (5 of 5 replicas).
- The LLM step took about **187 seconds**. Its summary was weak: it described the system as healthy while an alert was firing, and it proposed no evidence-backed cause.
- `LLMMetricAnomaly` did not fire during this run. The laptop had been asleep overnight, so the anomaly detector did not yet have its minimum of 30 baseline samples and reported "not enough data". The fixed-threshold `HighApplicationCPU` alert covered the gap, which shows why both alert types are kept.

**Finding:** with a small CPU-only model, the reliable part of the analysis comes from the evidence collection and the rule-based observations. The LLM adds a narrative of limited quality. Citing a real fact ID proves the evidence exists, not that the reasoning is correct; this is why AI interpretation is labelled as unconfirmed and a human makes the decision. A larger hosted model (Azure OpenAI) is expected to improve the narrative and will be compared.

## Observability assistant

The assistant (`assistant/`) answers questions about the running system from real monitoring data. It is served by the `rca-service` Pod (`POST http://localhost:30110/assistant/ask`) and is also available as a command-line tool.

**Approach: fixed question types, AI only for explanation.** Each question is matched by keywords to one of 11 question types. For that type, the assistant runs fixed, tested PromQL queries; it never writes queries itself. Code computes a short answer from the data, and an LLM explanation is added only for "why" questions and non-trivial situations.

| Question type | Example |
|---|---|
| `health` | Is my application healthy? |
| `error_rate` | What is the current API error rate? |
| `top_cpu_pod` / `top_memory_pod` | Which Pod is consuming the most CPU? |
| `alerts` | Are any Prometheus alerts firing? |
| `latency` | Why did latency increase? |
| `restarts` | What caused the recent Pod restart? (includes the last termination reason) |
| `cost` | How much did the LLM API cost today? |
| `provider_comparison` | Which model or provider is more expensive? |
| `traffic` | How many requests did the API get in the last hour? |
| `investigate_first` | What should I investigate first? (ranks the RCA's rule-based observations) |

Unsupported questions receive "I can't answer that yet" and a list of supported questions.

**Every answer is labelled by source:**

- `ANSWER (computed from data, no AI)` – a short answer computed by code
- `DATA (retrieved from Prometheus)` – the retrieved values
- `INTERPRETATION (AI, not confirmed)` – the LLM's explanation, based only on that data

**Number check:** every number in the AI explanation must appear in the retrieved data. Numbers that do not are listed as unverified, so invented figures are visible. If the LLM fails, the data answer is still returned.

Simple factual questions (alerts, error rate, CPU, cost, traffic) are answered in well under a second without the LLM. With `llama3.2:3b` on CPU, an explained answer takes roughly one to two minutes.

```powershell
python -m assistant.ask "Which pod is using the most CPU?"
python -m assistant.ask --explain "Is my application healthy?"
python -m assistant.ask --list
```

```powershell
$body = @{ question = "Is my application healthy?" } | ConvertTo-Json
Invoke-RestMethod -Uri "http://localhost:30110/assistant/ask" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 300
```

**Settings:** `ASSISTANT_LLM_PROVIDER` (falls back to `RCA_LLM_PROVIDER`), `ASSISTANT_MAX_OUTPUT_TOKENS` (250), `ASSISTANT_TIMEOUT_SECONDS` (180), `PROMETHEUS_URL`.

### Validation

On the idle system, the assistant reported a healthy application, an evenly spread CPU load, no alerts and no API cost (only local providers were used); an unsupported question was declined. After a CPU-load test, the health question returned "Not healthy: 1 alert(s) firing; anomalies in app_cpu_cores", and "What should I investigate first?" pointed to the firing `LLMMetricAnomaly` alert. The AI explanations restated the retrieved data correctly and contained no unverified numbers; their advice was generic. These are results from local test runs.

## Alerting

Prometheus evaluates these example alert rules:

| Alert | Condition (high-level) | Purpose |
|---|---|---|
| `HighAPIErrorRate` | Error ratio exceeds 5% over the configured evaluation window, with a minimum request volume | Detects elevated API failures |
| `HighAPILatency` | P95 latency exceeds 60 seconds for 5 minutes (raised from 1 second for CPU-only local LLM inference) | Detects unusually slow API responses |
| `ApplicationPodRestart` | Application container restart activity is detected | Flags container instability |
| `ApplicationReplicasUnavailable` | Available Deployment replicas remain below desired replicas | Detects reduced service capacity |
| `HighApplicationCPU` | Application CPU usage exceeds the configured threshold | Flags high CPU consumption |
| `HighApplicationMemory` | Application memory working set exceeds the configured threshold | Flags high memory consumption |
| `LLMMetricAnomaly` | The anomaly detector flags a metric for 5 minutes | Detects unusual behaviour compared with recent normal values |
| `AnomalyDetectorDown` | The detector is unreachable, missing, or has not completed a check for more than 5 minutes | Prevents a broken detector from silently reporting "no anomalies" |

Firing alerts are routed through Alertmanager to a local webhook receiver. The receiver logs the notification payload. This demonstrates the alert delivery path; it is not currently connected to email, Slack, PagerDuty, or another external incident-management service.

## API and local endpoints

The project is configured for local development on Docker Desktop.

| Component | URL | Purpose |
|---|---|---|
| FastAPI application | `http://localhost:30080` | Kubernetes NodePort entry point |
| Health endpoint | `http://localhost:30080/health` | Application health check |
| Metrics endpoint | `http://localhost:30080/metrics` | Prometheus metrics exposition |
| Swagger / OpenAPI docs | `http://localhost:30080/docs` | Interactive API documentation |
| ReDoc | `http://localhost:30080/redoc` | Alternative API documentation |
| Kubernetes Prometheus | `http://localhost:30090` | Prometheus UI and query interface |
| Prometheus targets | `http://localhost:30090/targets` | Scrape target health |
| Prometheus rules API | `http://localhost:30090/api/v1/rules` | Loaded alert rules |
| Prometheus alerts API | `http://localhost:30090/api/v1/alerts` | Current alert state |
| Alertmanager | `http://localhost:30093` | Alert grouping and routing UI |
| RCA reports | `http://localhost:30110/reports` | Recent root-cause analysis reports (JSON) |
| Latest RCA report | `http://localhost:30110/reports/latest` | Latest report as readable text |
| Assistant | `http://localhost:30110/assistant/ask` | Ask a question (POST, JSON `{"question": "..."}`) |
| Assistant questions | `http://localhost:30110/assistant/questions` | Supported example questions |
| Grafana | `http://localhost:3000` | Dashboards |
| Locust | `http://localhost:8089` | Load-test UI |
| Docker Compose Prometheus | `http://localhost:9090` | Original Docker-based Prometheus instance |

Grafana data sources used in the project:

- `Kubernetes-Prometheus`: `http://host.docker.internal:30090`
- Docker Compose Prometheus: `http://prometheus:9090` when Grafana runs in the Compose network.

Langfuse Cloud project: `https://us.cloud.langfuse.com/project` (requires the configured account and credentials).

## Running the project locally

### Prerequisites

- Windows with Docker Desktop and its Kubernetes cluster enabled, or an appropriately configured local Kubernetes environment.
- Python 3.12.
- Git.
- `kubectl`.
- A GitHub account if you want to build and publish the image through the included CI workflow.
- Langfuse credentials only if you want to enable trace export.

### 1. Clone the repository

```bash
git clone https://github.com/preeshita/llm-observability-platform.git
cd llm-observability-platform
```

### 2. Create a Python environment and install dependencies

PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 3. Configure local environment variables

Create a local `.env` file using the variable names expected by the application and Langfuse integration. Obtain your own credentials from the relevant provider. Never commit `.env` or Kubernetes Secret manifests containing credentials.

LLM provider settings (none of these are secrets):

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `mock` | `mock` (no model needed), `ollama` or `azure_openai` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama API address. Use `http://host.docker.internal:11434` from Docker Compose containers or Kubernetes Pods |
| `OLLAMA_MODEL` | `llama3.2:3b` | Ollama model tag |
| `OLLAMA_TIMEOUT_SECONDS` | `120` | Request timeout; a timeout returns HTTP 504 |
| `LLM_MAX_OUTPUT_TOKENS` | not set (no limit) | Maximum generated tokens, sent to Ollama as `num_predict` |
| `LLM_SYSTEM_PROMPT` | built-in DevOps assistant prompt | System prompt sent with every question |
| `AZURE_OPENAI_ENDPOINT` | — | Azure OpenAI resource endpoint, e.g. `https://<resource>.openai.azure.com` |
| `AZURE_OPENAI_API_KEY` | — | **Secret.** Store only in `.env` or a Kubernetes Secret |
| `AZURE_OPENAI_DEPLOYMENT` | — | Azure deployment name (sent as the `model` field) |
| `AZURE_OPENAI_TIMEOUT_SECONDS` | `60` | Request timeout for Azure OpenAI |
| `LLM_INPUT_PRICE_PER_MILLION_TOKENS` | not set | USD per 1M input tokens, used for cost calculation (hosted providers only) |
| `LLM_OUTPUT_PRICE_PER_MILLION_TOKENS` | not set | USD per 1M output tokens, used for cost calculation (hosted providers only) |

The Azure provider calls the Azure OpenAI v1 Chat Completions API (`POST {endpoint}/openai/v1/chat/completions`) with the `api-key` header and reads token counts from the response's `usage` field. Prices are configuration, not code, because they depend on the model, region and deployment type and change over time. No cost is calculated for the mock or Ollama providers.

### Running with a local Ollama model (optional)

1. Install Ollama for Windows and pull the model: `ollama pull llama3.2:3b`.
2. Confirm the server is running: `Invoke-RestMethod http://localhost:11434/`.
3. Start the API with the Ollama provider:

```powershell
$env:LLM_PROVIDER = "ollama"
python -m uvicorn main:app --port 8001
```

The `/ask` response then includes `provider: ollama` and `tokens_estimated: false`. Provider failures return HTTP 502 and timeouts return HTTP 504; both increment the error metrics.

### 4. Run tests

```powershell
python -m pytest -v
```

### 5. Run with Docker Compose (if using the Compose setup)

```powershell
docker compose up --build -d
docker compose ps
```

Use `docker compose logs -f` to inspect service logs. The Compose setup is the initial container-based development environment; the Kubernetes NodePort URLs in this document refer to the Kubernetes deployment.

### 6. Deploy to Kubernetes with Helm

The Kubernetes deployment is packaged as two Helm charts under `charts/`:

- `charts/llm-app`: the FastAPI application (Deployment, Service on NodePort 30080, ConfigMap, HPA).
- `charts/monitoring`: Prometheus, Alertmanager, the alert receiver, the anomaly detector, and the RCA/assistant service.

Some resources are deliberately kept outside Helm, so uninstalling a release can never delete them: the `monitoring` namespace and the Prometheus PVC (`k8s/prerequisites/`), the application Secret (created locally, never committed), kube-state-metrics, and metrics-server.

First-time setup:

```powershell
kubectl apply -f k8s/prerequisites/
kubectl apply -f k8s/app-secret.yaml   # local Secret, not in Git
helm install llm-app charts/llm-app -n default
helm install monitoring charts/monitoring -n monitoring
```

Changing configuration, and rolling it back:

```powershell
helm upgrade llm-app charts/llm-app -n default --set config.LLM_MAX_OUTPUT_TOKENS=150
helm history llm-app -n default
helm rollback llm-app <revision> -n default
```

Configuration and alert-rule changes restart the affected pods automatically (checksum annotations). Both charts are validated with `helm lint` and `helm template` in CI.

Useful checks:

```powershell
kubectl get pods -A
kubectl get pods -n default
kubectl get svc -A
kubectl get hpa -n default
kubectl top pods -n default
```

Do not commit secret manifests or real credentials. Use your own locally generated Kubernetes Secret.

### 7. Logs with Loki and Grafana Alloy

All pod logs are collected in one place and can be searched in Grafana next to the metrics.

- **Loki** (`grafana-community/loki` chart 21.6.5, single-binary mode) stores logs on a 5 Gi PVC for 72 hours. Settings: `logging/loki-values.yaml`; Grafana reaches it at `http://host.docker.internal:31100` (NodePort).
- **Grafana Alloy** (`grafana/alloy` chart 1.16.0, DaemonSet) reads every pod's logs through the Kubernetes API and adds the labels `namespace`, `pod`, `container` and `app`. Settings: `logging/alloy-values.yaml`.
- The application, RCA service and anomaly detector write **structured JSON logs** (`LOG_FORMAT=json`, set in the Helm charts). Each `/ask` request produces one `llm_request` line with `status`, `http_status`, `error_type`, `provider`, `model`, `latency_seconds` and token counts. The question text is never logged. `/health` and `/metrics` access lines are dropped.
- The **LLM Logs (Loki)** dashboard (`dashboards/llm-logs.json`) shows requests, failures by error type, latency percentiles and warnings per service, all computed from logs.
- The **RCA service** adds log evidence to every analysis (failed requests by error type, recent failures, warning counts) when `LOKI_URL` is set.

```powershell
helm install loki grafana-community/loki --version 21.6.5 -n logging --create-namespace -f logging/loki-values.yaml
helm install alloy grafana/alloy --version 1.16.0 -n logging -f logging/alloy-values.yaml
```

Example queries (Grafana → Explore → Loki):

```logql
{app="llm-app"} | json | event="llm_request" | status="error"
{app="llm-app"} | json | event="llm_request" | latency_seconds > 30
{app="anomaly-detector"} | json | event="anomaly_run"
```
### 8. Traces with OpenTelemetry and Grafana Tempo

Every request is traced end to end, so slow requests show where the time is spent.

- The application and the RCA service use **OpenTelemetry** (`tracing.py`): incoming FastAPI requests (except `/health` and `/metrics`) and outgoing httpx calls to Ollama, Azure OpenAI, Prometheus and Loki become spans. Langfuse's `@observe` span joins the same trace; prompt and answer attributes are removed before export and stay in Langfuse only. Each RCA analysis is one `rca_analysis` trace.
- Tracing is enabled only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (in the Helm charts), so tests and local runs are unchanged.
- Spans go **service → Grafana Alloy (OTLP, ports 4317/4318) → Tempo**. Alloy already collects logs, so no separate collector is needed.
- **Tempo** (`grafana-community/tempo` chart 3.2.1, single binary) keeps traces for 24 hours on a 2 Gi PVC. Settings: `tracing/tempo-values.yaml`. Grafana queries it at `http://host.docker.internal:31200` through `tracing/tempo-grafana-nodeport.yaml`.
- JSON log lines written during a request contain `trace_id`, so Grafana links each log line to its trace and each trace to its logs.

```powershell
helm install tempo grafana-community/tempo --version 3.2.1 -n tracing --create-namespace -f tracing/tempo-values.yaml
kubectl apply -f tracing/tempo-grafana-nodeport.yaml
helm upgrade alloy grafana/alloy --version 1.16.0 -n logging -f logging/alloy-values.yaml
```

Grafana setup: a Tempo data source (`http://host.docker.internal:31200`) with *Trace to logs* → Loki (tag `service.name` as `app`, filter by trace ID), and on the Loki data source a derived field `TraceID` with regex `"trace_id": "(\w+)"` linking internally to Tempo.

Example: a `/ask` request of 46 s spent 45.7 s in the Ollama call and about 0.2 s in the application itself.

## Example Prometheus metrics

The application exposes metrics such as:

- `llm_requests_total{status, provider, model}` — request counter.
- `llm_request_latency_seconds{provider, model}` — request latency histogram (buckets up to 120 seconds), exposed as `_bucket`, `_sum`, and `_count` time series.
- `llm_tokens_total{token_type, provider, model}` — token counter (provider-reported counts for real requests; estimates for the mock provider).
- `llm_errors_total{provider, model}` — application error counter.
- `llm_cost_usd_total{provider, model}` — calculated API cost in USD (reported tokens × configured price), hosted providers only.

The `model` label is the configured model (for Azure, the deployment name). Series recorded before these labels were added have no `provider` or `model` label.

Example queries:

```promql
# Average output tokens per successful request, per provider
sum by (provider, model) (increase(llm_tokens_total{token_type="output"}[1h]))
  / sum by (provider, model) (increase(llm_requests_total{status="success"}[1h]))

# Calculated API cost per provider over 24 hours
sum by (provider, model) (increase(llm_cost_usd_total[24h]))
```

Kubernetes monitoring includes kube-state-metrics series such as `kube_pod_status_phase`, `kube_pod_container_status_restarts_total`, Deployment replica metrics, and HPA status metrics. Resource monitoring uses container CPU and memory series exposed through the Kubernetes resource metrics endpoint.

## Repository layout

```text
llm-observability-platform/
├── .github/
│   └── workflows/
│       └── ci.yml                 # tests, Helm lint, Docker image build
├── anomaly_detector/              # robust z-score anomaly detection service
│   ├── config.py
│   ├── detector.py
│   ├── prometheus_api.py
│   └── service.py
├── assistant/                     # observability assistant (POST /assistant/ask)
│   ├── api.py
│   ├── ask.py
│   ├── data.py
│   ├── explain.py
│   ├── intents.py
│   └── prometheus.py
├── charts/                        # Helm charts
│   ├── llm-app/                   # FastAPI application
│   └── monitoring/                # Prometheus, Alertmanager, anomaly detector, RCA service
├── dashboards/
│   └── llm-logs.json              # Grafana logs dashboard (Loki)
├── docs/
│   └── images/                    # README screenshots
├── k8s/
│   └── prerequisites/             # kept outside Helm on purpose
│       ├── namespace.yaml
│       └── prometheus-pvc.yaml
├── logging/                       # Helm values: Loki and Grafana Alloy (logs + trace forwarding)
│   ├── alloy-values.yaml
│   └── loki-values.yaml
├── monitoring/
│   └── prometheus/
│       └── prometheus.yml         # Docker Compose Prometheus only
├── rca/                           # automatic root-cause analysis
│   ├── analysis.py
│   ├── evidence.py
│   └── service.py
├── tests/
├── tracing/                       # Grafana Tempo (traces)
│   ├── tempo-grafana-nodeport.yaml
│   └── tempo-values.yaml
├── .dockerignore
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── json_logging.py                # structured JSON logging setup
├── llm_cost.py
├── llm_providers.py
├── locustfile.py
├── main.py
├── requirements.txt
└── tracing.py                     # OpenTelemetry tracing setup
```

The local Kubernetes Secret manifest (`k8s/app-secret.yaml`) and `.env` file are intentionally excluded from source control.

## Load testing with a real local LLM

Locust was run against the Kubernetes deployment (`http://localhost:30080`) using `locustfile.py` (one fixed question, 1–3 s wait between requests). Hardware: Intel Core i5-8250U (4 cores / 8 threads), 16 GB RAM, CPU-only inference; Docker Desktop, Kubernetes, both Prometheus instances, and Grafana running on the same laptop.

| Run | Model | Users | Max output tokens | Requests | Failures (HTTP 504) | Avg latency | Median |
|---|---|---|---|---|---|---|---|
| A | llama3.2:3b | 3 | no limit | 7 | 4 (57%) | 110 s | 120 s |
| B | llama3.2:1b | 3 | no limit | 7 | 3 (43%) | 102 s | 118 s |
| C | llama3.2:3b | 3 | 200 | 7 | 3 (43%) | 105 s | 117 s |

These are results from specific local test runs on one machine, not general performance characteristics. A clean single-user baseline with the 200-token limit has not been recorded yet.

**Findings:**

- **Saturation:** With three concurrent users, requests arrived faster than one CPU-only Ollama server could complete them (about 0.02 requests per second in every three-user run). Requests queued until they reached the 120-second timeout and returned HTTP 504.
- **Answer length:** Without a limit, answers averaged about 280 output tokens (measured from `llm_tokens_total`). `LLM_MAX_OUTPUT_TOKENS=200` capped every answer at exactly 200 tokens, but did not materially change the three-user results because the system was already saturated. Answers that reach the limit are truncated.
- **Model size:** Switching to `llama3.2:1b` improved the failure rate only slightly.
- **Autoscaling:** The CPU-based HPA stayed at 2 replicas (CPU about 7% of the 70% target). The application Pods mostly wait on network I/O to the single Ollama server, so adding Pods would not add inference capacity. CPU utilisation is not a useful scaling signal for this workload.
- **Memory pressure:** During testing only about 1.3 GB of RAM was free and Windows memory compression held several GB, which further slowed inference.
- **Alerting:** `HighAPILatency` entered the Pending state during the three-user test, as expected.

## Current limitations and future improvements

This repository demonstrates an end-to-end local observability design. It is not yet a production-ready managed platform.

- **Azure OpenAI not live-tested:** The Azure provider is verified with mocked HTTP responses only.
- **Inference capacity:** One CPU-only Ollama server supports roughly one concurrent user at acceptable latency on the development laptop; more concurrent users cause queueing and timeouts. A GPU would be needed for meaningfully higher throughput.
- **Calculated, not billed, cost:** `llm_cost_usd_total` multiplies reported tokens by configured prices. It does not read the provider's invoice and ignores discounts such as cached-input pricing. It has not yet been validated against live Azure usage. Local Ollama inference has no API cost.
- **Trace validation:** Model name and token usage are attached to each Langfuse generation; this has not yet been verified with a live Azure call.
- **Rate limits:** A provider HTTP 429 (rate limit) is currently returned to the client as HTTP 502.
- **Local Kubernetes:** The cluster runs on Docker Desktop, not a production-managed Kubernetes service.
- **Alert notifications:** Alertmanager currently delivers to a local webhook receiver that logs payloads; external notification channels are future work.
- **Alertmanager persistence:** Its current single-replica setup uses ephemeral storage; state is not preserved through Pod recreation.
- **Metrics Server TLS:** The local Docker Desktop configuration uses `--kubelet-insecure-tls` to make local metrics collection work. This is not an appropriate production security setting.
- **SLO history:** The rolling seven-day views need sufficient retained Prometheus history before they represent a full seven-day window.
- **Anomaly detection and scaling:** CPU and memory are watched as totals across all Pods, so HPA scale-ups can appear as anomalies. Check `kubectl get hpa` when `LLMMetricAnomaly` fires for `app_cpu_cores` or `app_memory_bytes`.
- **Anomaly detection after downtime:** After the cluster or laptop has been off or asleep, the detector needs at least 30 minutes of new data before it can flag anomalies. Fixed-threshold alerts still work during this warm-up.
- **Anomaly detection with sporadic traffic:** Latency, error, token and cost metrics only have values while requests arrive. With irregular test traffic they often report "not enough data", and a baseline that is mostly idle makes any traffic burst look unusual for `request_rate`.
- **Anomaly method:** The robust z-score does not model daily or weekly patterns and evaluates each metric separately. A single slowly growing problem can gradually become part of the 6-hour baseline.
- **RCA quality with a small local model:** `llama3.2:3b` on CPU takes about 2–3 minutes per analysis and often produces weak or contradictory summaries. The rule-based observations carry the reliable findings. Live comparison with Azure OpenAI is pending.
- **RCA inputs:** The RCA uses metrics and alerts only. Application logs are not collected centrally, so they are not part of the evidence.
- **RCA reports are kept in memory:** Reports are lost when the `rca-service` Pod restarts, and there is no notification of a finished report.
- **Assistant scope:** The assistant only answers the 11 defined question types, matched by keywords; unusual wording can be matched to the wrong type or not at all. It has no conversation memory and no user interface beyond the API and command line. A tool-calling agent mode (the LLM choosing queries itself) is planned for use with a larger hosted model.

Potential next steps include live Azure OpenAI validation, a tool-calling agent mode for the assistant, a chat interface, persistent RCA reports, log aggregation, seasonality-aware or multivariate anomaly detection, durable monitoring storage, external alert routing, dashboards-as-code, production-grade authentication and secrets management, and deployment to a managed Kubernetes cluster.

## What this project demonstrates

- Instrumenting an API with application metrics and traces.
- Building Prometheus scrape and Kubernetes service-discovery configuration.
- Writing PromQL queries and alert rules.
- Creating Grafana dashboards for application, cluster, resource, and SLO visibility.
- Deploying and scaling a containerized service with Kubernetes.
- Monitoring autoscaling and recovery behavior.
- Routing alert notifications with Alertmanager and a webhook receiver.
- Testing API behavior with Pytest and Locust.
- Integrating a real local LLM and a hosted LLM API behind a configurable provider abstraction, with timeouts and error handling.
- Tracking tokens and calculated API cost per provider and model with labelled Prometheus metrics.
- Load testing an LLM workload, identifying its saturation point, and explaining why CPU-based autoscaling does not help an I/O-bound service.
- Building a tested statistical anomaly detection service, deploying it to Kubernetes, and validating it end to end with an induced anomaly.
- Automating first-step incident analysis: an alert-triggered RCA service that combines deterministic evidence and rules with an LLM, validates the model's output, and never acts on the system.
- Building a grounded observability assistant that answers from fixed monitoring queries, labels data and AI interpretation separately, and flags numbers the model did not get from the data.
- Automating checks and image publishing with GitHub Actions.

## Screenshots: how to add them

Create the folder `docs/images/` and save screenshots of the six actual Grafana dashboards using these exact names:

```text
docs/images/llm-observability-dashboard.png
docs/images/kubernetes-observability-dashboard_1.png
docs/images/kubernetes-observability-dashboard_2.png
docs/images/kubernetes-resource-monitoring-dashboard.png
docs/images/llm-slo-dashboard.png
docs/images/llm-provider-comparison-dashboard.png
docs/images/llm-anomaly-detection-dashboard.png
```

Capture each dashboard in Grafana with a readable time range and no open edit panels. Then commit the image files along with this README. The image links above will render automatically on GitHub once those files exist.

---

## Author

**Preeshita**
GitHub: [@preeshita](https://github.com/preeshita)

This project was developed as a hands-on portfolio project to explore application observability, Kubernetes operations, and monitoring for AI-style services.
