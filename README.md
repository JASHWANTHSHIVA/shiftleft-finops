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