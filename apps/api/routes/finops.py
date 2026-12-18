import asyncio
import hashlib
import json
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import duckdb
from fastapi import APIRouter, File, Header, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field, model_validator
from pymongo.errors import DuplicateKeyError

from apps.api.core.aws import get_queue_url, get_s3_client, get_sqs_client
from apps.api.core.config import Settings
from apps.api.engines.focus_duckdb import FocusDuckDBEngine, FocusSummary
from apps.api.engines.iac_parser import (
    IaCCostEstimator,
    IaCEstimateReport,
    parse_hcl2,
    parse_terraform_plan_json,
)

MAX_PARQUET_UPLOAD_BYTES = 25 * 1024 * 1024

router = APIRouter(prefix="/v1", tags=["finops"])


class IaCEstimateRequest(BaseModel):
    plan_json: dict[str, Any] | None = None
    hcl_text: str | None = None
    monthly_budget_threshold_usd: float = Field(default=500.0, gt=0)

    @model_validator(mode="after")
    def validate_single_source(self) -> "IaCEstimateRequest":
        if (self.plan_json is None) == (self.hcl_text is None):
            raise ValueError("Provide exactly one of 'plan_json' or 'hcl_text'")
        return self


class IngestAcceptedResponse(BaseModel):
    job_id: str
    status: str
    s3_key: str
    deduplicated: bool


class IngestJobStatus(BaseModel):
    job_id: str
    status: str
    s3_key: str
    attempts: int
    last_error: str | None = None
    summary: FocusSummary | None = None


def _analyze_parquet_bytes(payload: bytes, settings: Settings) -> FocusSummary:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
            tmp.write(payload)
            tmp_path = Path(tmp.name)
        engine = FocusDuckDBEngine(
            memory_limit=settings.duckdb_memory_limit,
            threads=settings.duckdb_threads,
        )
        return engine.analyze_parquet(tmp_path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _upload_and_enqueue(
    settings: Settings,
    job_id: str,
    s3_key: str,
    payload: bytes,
) -> None:
    s3 = get_s3_client(settings)
    sqs = get_sqs_client(settings)
    s3.put_object(Bucket=settings.s3_raw_bucket, Key=s3_key, Body=payload)
    queue_url = get_queue_url(sqs, settings.sqs_ingest_queue)
    sqs.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps(
            {
                "job_id": job_id,
                "s3_bucket": settings.s3_raw_bucket,
                "s3_key": s3_key,
            }
        ),
    )


async def _read_validated_parquet(file: UploadFile) -> bytes:
    filename = (file.filename or "").lower()
    if not filename.endswith(".parquet"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .parquet FOCUS files are supported",
        )
    payload = await file.read()
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded Parquet file is empty",
        )
    if len(payload) > MAX_PARQUET_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File exceeds {MAX_PARQUET_UPLOAD_BYTES} byte limit",
        )
    return payload


@router.post("/focus/analyze", response_model=FocusSummary)
async def analyze_focus(
    request: Request,
    file: Annotated[UploadFile, File(...)],
) -> FocusSummary:
    payload = await _read_validated_parquet(file)
    settings: Settings = request.app.state.settings
    try:
        return await asyncio.to_thread(_analyze_parquet_bytes, payload, settings)
    except (ValueError, duckdb.Error) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/iac/estimate", response_model=IaCEstimateReport)
async def estimate_iac(
    request: Request,
    body: IaCEstimateRequest,
) -> IaCEstimateReport:
    try:
        if body.plan_json is not None:
            resources = parse_terraform_plan_json(body.plan_json)
        else:
            assert body.hcl_text is not None
            resources = parse_hcl2(body.hcl_text)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to parse IaC input: {exc}",
        ) from exc

    estimator = IaCCostEstimator(request.app.state.pricing_client)
    report = await estimator.estimate_resources(
        resources,
        monthly_budget_threshold_usd=body.monthly_budget_threshold_usd,
    )

    await request.app.state.db["iac_estimates"].insert_one(
        {
            "created_at": datetime.now(UTC),
            "gate_status": report.gate_status,
            "total_monthly_delta_usd": report.total_monthly_delta_usd,
            "resource_count": report.resource_count,
            "violation_count": len(report.violations),
        }
    )
    return report


@router.post(
    "/ingest/focus",
    response_model=IngestAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_focus(
    request: Request,
    file: Annotated[UploadFile, File(...)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> IngestAcceptedResponse:
    payload = await _read_validated_parquet(file)
    settings: Settings = request.app.state.settings
    jobs = request.app.state.db["ingestion_jobs"]

    cleaned_key = idempotency_key.strip() if idempotency_key else ""
    idem_key = cleaned_key or hashlib.sha256(payload).hexdigest()

    existing = await jobs.find_one({"idempotency_key": idem_key})
    if existing is not None:
        return IngestAcceptedResponse(
            job_id=str(existing["job_id"]),
            status=str(existing["status"]),
            s3_key=str(existing["s3_key"]),
            deduplicated=True,
        )

    job_id = uuid.uuid4().hex
    s3_key = f"focus/{job_id}.parquet"
    now = datetime.now(UTC)
    doc: dict[str, Any] = {
        "job_id": job_id,
        "idempotency_key": idem_key,
        "status": "queued",
        "s3_bucket": settings.s3_raw_bucket,
        "s3_key": s3_key,
        "attempts": 0,
        "last_error": None,
        "summary": None,
        "created_at": now,
        "updated_at": now,
    }

    try:
        await jobs.insert_one(doc)
    except DuplicateKeyError:
        existing = await jobs.find_one({"idempotency_key": idem_key})
        assert existing is not None
        return IngestAcceptedResponse(
            job_id=str(existing["job_id"]),
            status=str(existing["status"]),
            s3_key=str(existing["s3_key"]),
            deduplicated=True,
        )

    try:
        await asyncio.to_thread(_upload_and_enqueue, settings, job_id, s3_key, payload)
    except Exception as exc:
        await jobs.delete_one({"job_id": job_id})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to enqueue ingestion job: {exc}",
        ) from exc

    return IngestAcceptedResponse(
        job_id=job_id,
        status="queued",
        s3_key=s3_key,
        deduplicated=False,
    )


@router.get("/ingest/jobs/{job_id}", response_model=IngestJobStatus)
async def get_ingest_job(request: Request, job_id: str) -> IngestJobStatus:
    doc = await request.app.state.db["ingestion_jobs"].find_one({"job_id": job_id})
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ingestion job '{job_id}' not found",
        )
    summary_raw = doc.get("summary")
    return IngestJobStatus(
        job_id=str(doc["job_id"]),
        status=str(doc["status"]),
        s3_key=str(doc["s3_key"]),
        attempts=int(doc.get("attempts", 0)),
        last_error=doc.get("last_error"),
        summary=FocusSummary.model_validate(summary_raw) if summary_raw else None,
    )
