import asyncio
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import duckdb
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from apps.api.core.config import Settings
from apps.api.engines.focus_duckdb import FocusDuckDBEngine, FocusSummary

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


class EstimateAuditItem(BaseModel):
    created_at: datetime
    gate_status: str
    total_monthly_delta_usd: float
    resource_count: int
    violation_count: int


class RemediationAuditItem(BaseModel):
    created_at: datetime
    model_used: str
    requests: int
    input_tokens: int
    output_tokens: int
    risk_level: str
    action_count: int
    grounded_tool_checks: list[str] = Field(default_factory=list)


class IngestJobAuditItem(BaseModel):
    job_id: str
    status: str
    s3_key: str
    attempts: int
    last_error: str | None = None
    updated_at: datetime | None = None


class DashboardKpis(BaseModel):
    total_estimates: int
    blocked_estimates: int
    warn_estimates: int
    total_remediation_runs: int
    total_input_tokens: int
    total_output_tokens: int
    completed_ingest_jobs: int
    failed_ingest_jobs: int


class DashboardOverviewResponse(BaseModel):
    kpis: DashboardKpis
    recent_estimates: list[EstimateAuditItem]
    recent_remediation_runs: list[RemediationAuditItem]
    recent_ingest_jobs: list[IngestJobAuditItem]


def _run_synthetic_focus_demo(settings: Settings) -> FocusSummary:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        rows: list[tuple[float, float, str, str, str, float, str, str | None]] = []
        for day in range(1, 15):
            ts = f"2026-12-{day:02d} 12:00:00"
            jitter = (day % 3) * 0.75
            rows.append(
                (
                    round(14.0 + jitter, 2),
                    round(12.0 + jitter, 2),
                    "Usage",
                    "Azure OpenAI",
                    ts,
                    450_000.0 + day * 10_000.0,
                    "Tokens",
                    "svc-remediation-agent",
                )
            )
            rows.append(
                (
                    9.5,
                    8.0,
                    "Usage",
                    "Container Apps",
                    ts,
                    24.0,
                    "Hours",
                    "svc-finops-api",
                )
            )
            rows.append(
                (
                    2.5,
                    2.0,
                    "Usage",
                    "Storage Accounts",
                    ts,
                    120.0,
                    "GB",
                    None if day == 14 else "svc-focus-worker",
                )
            )

        # Day 15 spend anomaly spike to trigger rolling Z-score detection
        spike_ts = "2026-12-15 12:00:00"
        rows.append(
            (
                195.0,
                172.0,
                "Usage",
                "Azure OpenAI",
                spike_ts,
                6_800_000.0,
                "Tokens",
                "svc-remediation-agent",
            )
        )
        rows.append(
            (
                10.0,
                8.5,
                "Usage",
                "Container Apps",
                spike_ts,
                24.0,
                "Hours",
                "svc-finops-api",
            )
        )

        with duckdb.connect(":memory:") as con:
            con.execute(
                """
                CREATE TABLE focus_demo (
                    BilledCost DOUBLE,
                    EffectiveCost DOUBLE,
                    ChargeCategory VARCHAR,
                    ServiceName VARCHAR,
                    ChargePeriodStart TIMESTAMP,
                    ConsumedQuantity DOUBLE,
                    ConsumedUnit VARCHAR,
                    PrincipalId VARCHAR
                )
                """
            )
            con.executemany(
                "INSERT INTO focus_demo VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            con.execute(f"COPY focus_demo TO '{tmp_path.as_posix()}' (FORMAT PARQUET)")

        engine = FocusDuckDBEngine(
            memory_limit=settings.duckdb_memory_limit,
            threads=settings.duckdb_threads,
        )
        return engine.analyze_parquet(tmp_path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


@router.get("/overview", response_model=DashboardOverviewResponse)
async def get_dashboard_overview(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> DashboardOverviewResponse:
    db = request.app.state.db
    estimates_col = db["iac_estimates"]
    runs_col = db["remediation_runs"]
    jobs_col = db["ingestion_jobs"]

    (
        total_estimates,
        blocked_estimates,
        warn_estimates,
        total_runs,
        completed_jobs,
        failed_jobs,
    ) = await asyncio.gather(
        estimates_col.count_documents({}),
        estimates_col.count_documents({"gate_status": "BLOCK"}),
        estimates_col.count_documents({"gate_status": "WARN"}),
        runs_col.count_documents({}),
        jobs_col.count_documents({"status": "completed"}),
        jobs_col.count_documents({"status": "failed"}),
    )

    total_input_tokens = 0
    total_output_tokens = 0
    token_pipeline: list[dict[str, Any]] = [
        {
            "$group": {
                "_id": None,
                "input_tokens": {"$sum": "$input_tokens"},
                "output_tokens": {"$sum": "$output_tokens"},
            }
        }
    ]
    async with await runs_col.aggregate(token_pipeline) as agg_cursor:
        async for row in agg_cursor:
            total_input_tokens = int(row.get("input_tokens") or 0)
            total_output_tokens = int(row.get("output_tokens") or 0)

    recent_estimates: list[EstimateAuditItem] = []
    async for doc in estimates_col.find().sort("created_at", -1).limit(limit):
        recent_estimates.append(
            EstimateAuditItem(
                created_at=doc.get("created_at") or datetime.now(UTC),
                gate_status=str(doc.get("gate_status", "UNKNOWN")),
                total_monthly_delta_usd=float(doc.get("total_monthly_delta_usd", 0.0)),
                resource_count=int(doc.get("resource_count", 0)),
                violation_count=int(doc.get("violation_count", 0)),
            )
        )

    recent_runs: list[RemediationAuditItem] = []
    async for doc in runs_col.find().sort("created_at", -1).limit(limit):
        recent_runs.append(
            RemediationAuditItem(
                created_at=doc.get("created_at") or datetime.now(UTC),
                model_used=str(doc.get("model_used", "unknown")),
                requests=int(doc.get("requests", 0)),
                input_tokens=int(doc.get("input_tokens", 0)),
                output_tokens=int(doc.get("output_tokens", 0)),
                risk_level=str(doc.get("risk_level", "LOW")),
                action_count=int(doc.get("action_count", 0)),
                grounded_tool_checks=[str(c) for c in doc.get("grounded_tool_checks", [])],
            )
        )

    recent_jobs: list[IngestJobAuditItem] = []
    async for doc in jobs_col.find().sort("updated_at", -1).limit(limit):
        recent_jobs.append(
            IngestJobAuditItem(
                job_id=str(doc.get("job_id", "")),
                status=str(doc.get("status", "unknown")),
                s3_key=str(doc.get("s3_key", "")),
                attempts=int(doc.get("attempts", 0)),
                last_error=doc.get("last_error"),
                updated_at=doc.get("updated_at"),
            )
        )

    return DashboardOverviewResponse(
        kpis=DashboardKpis(
            total_estimates=total_estimates,
            blocked_estimates=blocked_estimates,
            warn_estimates=warn_estimates,
            total_remediation_runs=total_runs,
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            completed_ingest_jobs=completed_jobs,
            failed_ingest_jobs=failed_jobs,
        ),
        recent_estimates=recent_estimates,
        recent_remediation_runs=recent_runs,
        recent_ingest_jobs=recent_jobs,
    )


@router.post("/focus-demo", response_model=FocusSummary)
async def run_focus_demo(request: Request) -> FocusSummary:
    settings: Settings = request.app.state.settings
    return await asyncio.to_thread(_run_synthetic_focus_demo, settings)
