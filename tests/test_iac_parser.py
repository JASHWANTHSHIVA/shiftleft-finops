import httpx2
import pytest

from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.engines.iac_parser import (
    IaCCostEstimator,
    parse_hcl2,
    parse_terraform_plan_json,
)

SKU_RATES: dict[str, float] = {
    "Standard_B2s": 0.0416,
    "Standard_D4s_v5": 0.192,
    "Standard_NC24ads_A100_v4": 3.673,
}


def _mock_azure_handler(request: httpx2.Request) -> httpx2.Response:
    url = str(request.url)
    for sku, rate in SKU_RATES.items():
        if sku in url:
            return httpx2.Response(
                200,
                request=request,
                json={
                    "Items": [
                        {
                            "retailPrice": rate,
                            "unitOfMeasure": "1 Hour",
                            "meterName": sku,
                            "skuName": sku,
                            "productName": "Virtual Machines Series",
                        }
                    ]
                },
            )
    return httpx2.Response(200, request=request, json={"Items": []})


async def test_terraform_plan_json_delta_and_budget_block() -> None:
    plan_payload = {
        "resource_changes": [
            {
                "address": "azurerm_linux_virtual_machine.api",
                "type": "azurerm_linux_virtual_machine",
                "change": {
                    "actions": ["update"],
                    "before": {"location": "eastus", "size": "Standard_B2s"},
                    "after": {
                        "location": "eastus",
                        "size": "Standard_D4s_v5",
                        "tags": {
                            "owner": "platform-team",
                            "cost_center": "cc-101",
                            "environment": "prod",
                        },
                    },
                },
            },
            {
                "address": "azurerm_linux_virtual_machine.gpu_dev",
                "type": "azurerm_linux_virtual_machine",
                "change": {
                    "actions": ["create"],
                    "before": None,
                    "after": {
                        "location": "eastus",
                        "size": "Standard_NC24ads_A100_v4",
                        "tags": {
                            "owner": "ml-team",
                            "cost_center": "cc-202",
                            "environment": "dev",
                        },
                    },
                },
            },
            {
                "address": "azurerm_linux_virtual_machine.retired",
                "type": "azurerm_linux_virtual_machine",
                "change": {
                    "actions": ["delete"],
                    "before": {"location": "eastus", "size": "Standard_B2s"},
                    "after": None,
                },
            },
        ]
    }

    resources = parse_terraform_plan_json(plan_payload)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        estimator = IaCCostEstimator(AzurePricingClient(http_client=client))
        report = await estimator.estimate_resources(resources, monthly_budget_threshold_usd=500.0)

    assert report.resource_count == 3
    assert report.resources[0].monthly_delta_usd == pytest.approx(109.79)
    assert report.resources[1].monthly_delta_usd == pytest.approx(2681.29)
    assert report.resources[2].monthly_delta_usd == pytest.approx(-30.37)
    assert report.total_monthly_delta_usd == pytest.approx(2760.71)
    assert report.gate_status == "BLOCK"

    rule_ids = {v.rule_id for v in report.violations}
    assert "FINOPS-002" in rule_ids
    assert "FINOPS-004" in rule_ids


async def test_hcl2_fallback_and_scale_to_zero_policy() -> None:
    hcl_config = """
    resource "azurerm_linux_virtual_machine" "worker" {
      name     = "finops-worker"
      location = "eastus"
      size     = "Standard_B2s"
      tags = {
        environment = "dev"
      }
    }

    resource "azurerm_container_app" "api" {
      name     = "finops-api"
      location = "eastus"
      template {
        min_replicas = 2
        container {
          cpu    = 0.5
          memory = "1Gi"
        }
      }
      tags = {
        owner       = "platform"
        cost_center = "cc-101"
        environment = "dev"
      }
    }
    """

    resources = parse_hcl2(hcl_config)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        estimator = IaCCostEstimator(AzurePricingClient(http_client=client))
        report = await estimator.estimate_resources(resources, monthly_budget_threshold_usd=500.0)

    assert report.resource_count == 2
    assert report.resources[0].sku == "Standard_B2s"
    assert report.resources[0].after_monthly_usd == pytest.approx(30.37)
    assert report.resources[1].after_monthly_usd == pytest.approx(23.65)
    assert report.gate_status == "WARN"

    rule_ids = {v.rule_id for v in report.violations}
    assert rule_ids == {"FINOPS-001", "FINOPS-003"}


def test_invalid_terraform_plan_raises() -> None:
    with pytest.raises(ValueError, match="resource_changes"):
        parse_terraform_plan_json({"format_version": "1.2"})
