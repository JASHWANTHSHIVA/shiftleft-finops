from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient

from apps.api.core.config import get_settings
from apps.api.main import app


async def test_dashboard_overview_and_cors() -> None:
    settings = get_settings()
    mongo: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    db = mongo["shiftleft_finops"]

    est_result = await db["iac_estimates"].insert_one(
        {
            "created_at": datetime.now(UTC),
            "gate_status": "BLOCK",
            "total_monthly_delta_usd": 2681.29,
            "resource_count": 1,
            "violation_count": 2,
        }
    )
    run_result = await db["remediation_runs"].insert_one(
        {
            "created_at": datetime.now(UTC),
            "model_used": "google:gemini-4-hydrogen",
            "requests": 3,
            "input_tokens": 1200,
            "output_tokens": 350,
            "risk_level": "HIGH",
            "action_count": 1,
            "grounded_tool_checks": ["validate_hcl_remediation:gate=PASS:monthly=$140.16"],
        }
    )

    try:
        with TestClient(app) as client:
            resp = client.get(
                "/v1/dashboard/overview?limit=5",
                headers={"Origin": "http://localhost:5173"},
            )
    finally:
        await db["iac_estimates"].delete_one({"_id": est_result.inserted_id})
        await db["remediation_runs"].delete_one({"_id": run_result.inserted_id})
        await mongo.close()

    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    data = resp.json()
    assert data["kpis"]["total_estimates"] >= 1
    assert data["kpis"]["blocked_estimates"] >= 1
    assert data["kpis"]["total_remediation_runs"] >= 1
    assert data["kpis"]["total_input_tokens"] >= 1200
    assert data["kpis"]["total_output_tokens"] >= 350
    assert len(data["recent_estimates"]) >= 1
    assert len(data["recent_remediation_runs"]) >= 1


def test_dashboard_focus_demo_triggers_anomaly() -> None:
    with TestClient(app) as client:
        resp = client.post("/v1/dashboard/focus-demo")

    assert resp.status_code == 200
    body = resp.json()
    assert body["row_count"] == 44
    assert body["effective_cost"] == pytest.approx(499.0, rel=0.05)
    assert body["principal_attribution_pct"] < 100.0
    assert len(body["top_services"]) >= 3
    assert len(body["anomalies"]) >= 1
    assert body["anomalies"][0]["usage_date"] == "2026-12-15"
