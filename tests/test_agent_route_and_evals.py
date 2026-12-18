import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic_ai import models
from pydantic_ai.models.test import TestModel
from pymongo import AsyncMongoClient

from apps.api.core.config import get_settings
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.main import app
from evals.remediation_evals import (
    _build_offline_model,
    _mock_azure_handler,
    build_remediation_dataset,
    offline_remediation_task,
)

models.ALLOW_MODEL_REQUESTS = False


async def test_remediate_route_from_raw_hcl_and_audits_in_mongodb() -> None:
    hcl = """
    resource "azurerm_linux_virtual_machine" "gpu_dev" {
      name     = "finops-dev-vm"
      location = "eastus"
      size     = "Standard_NC24ads_A100_v4"
      tags = {
        owner       = "ml-team"
        cost_center = "cc-202"
        environment = "dev"
      }
    }
    """

    settings = get_settings()
    mongo: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(settings.mongo_uri)
    runs_collection = mongo["shiftleft_finops"]["remediation_runs"]
    before_count = await runs_collection.count_documents({})

    try:
        with TestClient(app) as client:
            http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler))
            app.state.pricing_client = AzurePricingClient(http_client=http_client)
            app.state.agent_model = _build_offline_model("finops_002_dev_gpu_block")
            response = client.post("/v1/agent/remediate", json={"hcl_text": hcl})

        after_count = await runs_collection.count_documents({})
    finally:
        await mongo.close()

    assert response.status_code == 200
    payload = response.json()
    assert payload["plan"]["risk_level"] == "CRITICAL"
    assert payload["plan"]["actions"][0]["recommended_sku"] == "Standard_B2s"
    assert payload["plan"]["actions"][0]["estimated_monthly_savings_usd"] == pytest.approx(2650.92)
    assert any("Standard_B2s=$30.37/mo" in c for c in payload["plan"]["grounded_tool_checks"])
    assert after_count == before_count + 1


def test_remediate_route_validation_and_usage_limit() -> None:
    with TestClient(app) as client:
        empty_resp = client.post("/v1/agent/remediate", json={})
        assert empty_resp.status_code == 422

        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler))
        app.state.pricing_client = AzurePricingClient(http_client=http_client)
        app.state.agent_model = TestModel(call_tools="all")
        app.state.settings.agent_request_limit = 1

        hcl = """
        resource "azurerm_linux_virtual_machine" "api" {
          name     = "finops-api"
          location = "eastus"
          size     = "Standard_B2s"
        }
        """
        limited_resp = client.post("/v1/agent/remediate", json={"hcl_text": hcl})
        assert limited_resp.status_code == 429


async def test_pydantic_evals_remediation_benchmark_passes() -> None:
    dataset = build_remediation_dataset()
    report = await dataset.evaluate(offline_remediation_task, progress=False)
    report.assert_passed()
