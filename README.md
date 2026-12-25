## Live Demo

- **Live App:** [shiftleft-finops-web.onrender.com](https://shiftleft-finops-web.onrender.com)
- **API Docs (Swagger):** [shiftleft-finops-api.onrender.com/docs](https://shiftleft-finops-api.onrender.com/docs)

> Hosted on Render Free Tier, initial API request may take ~50 seconds to cold-start.
![ShiftLeft FinOps Live Grounded Remediation Plan](docs/Live-test1.png)

# Shift-Left Cloud & AI FinOps Platform

[![CI](https://github.com/JASHWANTHSHIVA/shiftleft-finops/actions/workflows/ci.yml/badge.svg)](https://github.com/JASHWANTHSHIVA/shiftleft-finops/actions/workflows/ci.yml)

A full-stack, zero-cloud-cost FinOps engineering platform that shifts cloud and AI cost governance left into Pull Requests—combining **FOCUS 1.5/1.4 DuckDB analytics**, **live Azure Retail Prices caching**, **deterministic Terraform HCL/Plan policy gates**, a **grounded Pydantic AI V2 remediation agent**, **OpenTelemetry tracing**, and a **React + Tailwind CSS v4 dashboard**.

---

## Architecture

```mermaid
flowchart TB
    subgraph ShiftLeft["Shift-Left PR Gate"]
        PR["GitHub PR / Terraform HCL"] -->|CLI & Action| Gate["IaC Cost Estimator & Policy Gate<br/>FINOPS-001 to FINOPS-004"]
        Gate -->|Live SKU Lookup| Azure["Azure Retail Prices API"]
        Azure <-->|24h TTL Cache| Mongo[("MongoDB 8.0")]
    end

    subgraph Ingestion["FOCUS 1.5 / 1.4 Analytics Pipeline"]
        Billing["FOCUS Parquet Billing"] -->|Idempotent POST| API["FastAPI API<br/>Python 3.13 + Pydantic v2"]
        API -->|Upload + Enqueue| AWS["LocalStack S3 &rarr; SQS &rarr; DLQ"]
        AWS -->|Async Worker| DuckDB["DuckDB 2.0.1 LTS<br/>Variance, Attribution & Z-Score"]
        DuckDB -->|Persist Audits| Mongo
    end

    subgraph Remediation["Grounded AI & Dashboard"]
        Gate -->|Violations| Agent["Pydantic AI V2 Agent<br/>Gemini + Grounded Tools"]
        DuckDB -->|Anomalies| Agent
        Agent -->|Verify Price & HCL| Gate
        Agent -->|Usage & Spans| OTel["OpenTelemetry OTLP"]
        UI["React + Vite + Tailwind v4"] <-->|REST + CORS| API
    end
```

---

## Core Engineering Highlights

| Pillar | Implementation |
| :--- | :--- |
| **FOCUS 1.5 / 1.4 Analytics** | In-memory DuckDB `2.0.1 LTS` engine computing `BilledCost` vs. `EffectiveCost` variance, `PrincipalId` attribution %, AI token/cache efficiency, and rolling Z-score spend anomaly detection. |
| **Deterministic Shift-Left Policy Gate** | Parses Terraform Plan JSON and HCL2 against live Azure Retail Prices (`httpx2` + 24h MongoDB TTL cache), enforcing `FINOPS-001` (required tags), `FINOPS-002` (non-prod GPU block), `FINOPS-003` (Container Apps scale-to-zero), and `FINOPS-004` (PR monthly budget cap). |
| **Grounded AI Remediation Agent** | Typed Pydantic AI V2 agent bound to deterministic pricing (`lookup_azure_sku_price`) and Terraform validation (`validate_hcl_remediation`) tools with an output validator stamping `grounded_tool_checks`, hard `UsageLimits` (`429`) guardrails, and graceful PR fallback if the upstream LLM hits `429`/`503`. |
| **Automated AI Evals & Observability** | `pydantic-evals` golden dataset graded by 4 deterministic evaluators (rule coverage, tool grounding, zero hallucinated savings, PR markdown quality) plus OpenTelemetry span instrumentation across FastAPI and Pydantic AI. |
| **Event-Driven Ingestion Pipeline** | `Idempotency-Key` deduplication on `POST /v1/ingest/focus`, S3-to-SQS async worker processing, and 3-attempt Dead-Letter Queue (DLQ) poison-pill redrive on LocalStack. |
| **CI/CD & Quality Gates** | GitHub Actions running `Ruff`, `ty` strict type-checking, `pytest` (unit, integration, and resilience suites), `Oxlint`, `tsc`, Vite production builds, and an automated sticky **FinOps PR Gate** workflow. |

---

## Live Demo & Screenshots

* **Live Pull Request Bot Showcase:** [Demo PR #1 — Automated `BLOCK` & Shift-Left Cost Diff](https://github.com/JASHWANTHSHIVA/shiftleft-finops/pull/1)

### Shift-Left IaC Studio & Grounded AI Remediation
![IaC Policy Gate](docs/images/iac-studio-gate.png)
![Grounded AI Remediation Plan](docs/images/ai-remediation-plan.png)

### FOCUS 1.5 Spend & Z-Score Anomaly Explorer
![FOCUS 1.5 Explorer](docs/images/focus-explorer.png)

### Automated GitHub PR Gate Comment
![GitHub PR Gate Comment](docs/images/pr-gate-comment.png)

---

## Local Quickstart

### Prerequisites
* Python `3.13+` with [`uv`](https://docs.astral.sh/uv/)
* Node.js `22+`
* Docker Desktop & [Doppler CLI](https://docs.doppler.com/) (or `.env` variables for `GOOGLE_API_KEY` and `LOCALSTACK_AUTH_TOKEN`)

### 1. Start Local Infrastructure (MongoDB 8.0 + LocalStack S3/SQS/DLQ)
```bash
doppler run -- docker compose -f infra/docker-compose.yml up -d
```

### 2. Run the FastAPI Backend (from Repo Root)
```bash
uv sync --frozen
doppler run -- uv run uvicorn apps.api.main:app --reload --port 8000
```

### 3. Run the React + Tailwind v4 Dashboard
```bash
cd apps/web
npm ci
npm run dev
```
Open `http://localhost:5173` to explore the **Overview & Token Ledger**, **Shift-Left IaC Studio**, and **FOCUS 1.5 Explorer**.

---

## Testing, Evals & CLI Usage

```bash
# Backend lint, type-check, and full test suite (with coverage)
doppler run -- uv run ruff check .
doppler run -- uv run ty check
doppler run -- uv run pytest -v --cov=apps --cov-report=term-missing

# Offline pydantic-evals remediation benchmark (add --live to benchmark Gemini live)
doppler run -- uv run python -m evals.remediation_evals

# Run the Shift-Left PR Gate CLI locally
doppler run -- uv run python -m apps.cli.pr_gate --input examples/terraform/sample_dev.tf --budget 500 --with-agent

# Frontend lint and production build
cd apps/web && npm run lint && npm run build
```
