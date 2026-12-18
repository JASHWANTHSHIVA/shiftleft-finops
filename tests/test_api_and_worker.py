import json
import uuid
from pathlib import Path
from typing import Any

import duckdb
import httpx2
import pytest
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient

from apps.api.core.aws import get_queue_url, get_sqs_client
from apps.api.core.config import get_settings
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.main import app
from apps.worker.ingest_worker import FocusIngestionWorker


def _build_valid_focus_parquet(path: Path) -> bytes:
    with duckdb.connect(":memory:") as con:
        con.execute(
            """
            CREATE TABLE focus_sample (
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
        con.execute(
            """
            INSERT INTO focus_sample VALUES
            (25.0, 20.0, 'Usage', 'Container Apps', '2026-12-01 00:00:00', 2.0, 'Hours', 'svc-api')
            """
        )
        con.execute(f"COPY focus_sample TO '{path.as_posix()}' (FORMAT PARQUET)")
    return path.read_bytes()


def test_focus_analyze_endpoint(tmp_path: Path) -> None:
    parquet_bytes = _build_valid_focus_parquet(tmp_path / "valid.parquet")
    with TestClient(app) as client:
        response = client.post(
            "/v1/focus/analyze",
            files={"file": ("valid.parquet", parquet_bytes, "application/octet-stream")},
        )
        bad_ext = client.post(
            "/v1/focus/analyze",
            files={"file": ("notes.csv", b"a,b\n1,2", "text/csv")},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["row_count"] == 1
    assert body["billed_cost"] == pytest.approx(25.0)
    assert body["effective_cost"] == pytest.approx(20.0)
    assert body["principal_attribution_pct"] == pytest.approx(100.0)
    assert bad_ext.status_code == 400


def test_iac_estimate_endpoint_persists_audit() -> None:
    def mock_azure(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            request=request,
            json={
                "Items": [
                    {
                        "retailPrice": 0.0416,
                        "unitOfMeasure": "1 Hour",
                        "meterName": "B2s",
                        "skuName": "Standard_B2s",
                        "productName": "Virtual Machines BS Series",
                    }
                ]
            },
        )

    hcl = """
    resource "azurerm_linux_virtual_machine" "api" {
      name     = "finops-api"
      location = "eastus"
      size     = "Standard_B2s"
      tags = {
        owner       = "platform"
        cost_center = "cc-101"
        environment = "dev"
      }
    }
    """

    with TestClient(app) as client:
        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(mock_azure))
        app.state.pricing_client = AzurePricingClient(http_client=http_client)
        response = client.post("/v1/iac/estimate", json={"hcl_text": hcl})

    assert response.status_code == 200
    data = response.json()
    assert data["gate_status"] == "PASS"
    assert data["total_after_monthly_usd"] == pytest.approx(30.37)


async def test_localstack_ingest_idempotency_and_worker_e2e(tmp_path: Path) -> None:
    parquet_bytes = _build_valid_focus_parquet(tmp_path / "ingest.parquet")
    idem_key = f"test-idem-{uuid.uuid4().hex}"
    settings = get_settings()

    with TestClient(app) as client:
        first = client.post(
            "/v1/ingest/focus",
            headers={"Idempotency-Key": idem_key},
            files={"file": ("ingest.parquet", parquet_bytes, "application/octet-stream")},
        )
        duplicate = client.post(
            "/v1/ingest/focus",
            headers={"Idempotency-Key": idem_key},
            files={"file": ("ingest.parquet", parquet_bytes, "application/octet-stream")},
        )

    assert first.status_code == 202
    assert duplicate.status_code == 202
    first_data = first.json()
    dup_data = duplicate.json()
    assert first_data["deduplicated"] is False
    assert dup_data["deduplicated"] is True
    assert dup_data["job_id"] == first_data["job_id"]

    job_id = first_data["job_id"]
    mongo: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    try:
        worker = FocusIngestionWorker(db=mongo["shiftleft_finops"], settings=settings)
        processed = await worker.process_once(wait_time_seconds=2)
        assert processed is True
    finally:
        await mongo.close()

    with TestClient(app) as client:
        job_resp = client.get(f"/v1/ingest/jobs/{job_id}")

    assert job_resp.status_code == 200
    job_data = job_resp.json()
    assert job_data["status"] == "completed"
    assert job_data["attempts"] == 1
    assert job_data["summary"]["effective_cost"] == pytest.approx(20.0)


async def test_poison_pill_redrives_to_localstack_dlq() -> None:
    settings = get_settings()
    idem_key = f"poison-{uuid.uuid4().hex}"

    with TestClient(app) as client:
        resp = client.post(
            "/v1/ingest/focus",
            headers={"Idempotency-Key": idem_key},
            files={"file": ("corrupt.parquet", b"not-a-valid-parquet", "application/octet-stream")},
        )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]

    mongo: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    try:
        worker = FocusIngestionWorker(db=mongo["shiftleft_finops"], settings=settings)
        # 3 failed receives hit maxReceiveCount=3; 4th poll triggers SQS DLQ redrive
        for _ in range(4):
            await worker.process_once(wait_time_seconds=1, visibility_timeout=0)
    finally:
        await mongo.close()

    sqs = get_sqs_client(settings)
    dlq_url = get_queue_url(sqs, "finops-ingest-dlq")
    dlq_resp = sqs.receive_message(QueueUrl=dlq_url, MaxNumberOfMessages=10, WaitTimeSeconds=2)
    dlq_messages = dlq_resp.get("Messages", [])

    matched = [m for m in dlq_messages if json.loads(m["Body"]).get("job_id") == job_id]
    assert len(matched) == 1
    sqs.delete_message(QueueUrl=dlq_url, ReceiptHandle=matched[0]["ReceiptHandle"])

    with TestClient(app) as client:
        job_resp = client.get(f"/v1/ingest/jobs/{job_id}")
    assert job_resp.json()["status"] == "failed"
    assert job_resp.json()["attempts"] == 3
