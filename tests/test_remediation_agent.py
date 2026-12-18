import json

import httpx2
import pytest
from pydantic_ai import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UsageLimitExceeded,
    models,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from apps.api.agent.remediation_agent import (
    FinOpsAgentDeps,
    run_remediation,
)
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.engines.iac_parser import (
    IaCEstimateReport,
    PolicyViolation,
    ResourceCostEstimate,
)

models.ALLOW_MODEL_REQUESTS = False

SKU_RATES: dict[str, float] = {
    "Standard_B2s": 0.0416,
    "Standard_NC24ads_A100_v4": 3.673,
}

PATCHED_HCL = """
resource "azurerm_linux_virtual_machine" "gpu_dev" {
  name     = "finops-dev-vm"
  location = "eastus"
  size     = "Standard_B2s"
  tags = {
    owner       = "ml-team"
    cost_center = "cc-202"
    environment = "dev"
  }
}
"""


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


def _sample_blocked_report() -> IaCEstimateReport:
    return IaCEstimateReport(
        resource_count=1,
        total_before_monthly_usd=0.0,
        total_after_monthly_usd=2681.29,
        total_monthly_delta_usd=2681.29,
        gate_status="BLOCK",
        resources=[
            ResourceCostEstimate(
                address="azurerm_linux_virtual_machine.gpu_dev",
                resource_type="azurerm_linux_virtual_machine",
                action="create",
                region="eastus",
                sku="Standard_NC24ads_A100_v4",
                before_monthly_usd=0.0,
                after_monthly_usd=2681.29,
                monthly_delta_usd=2681.29,
                pricing_source="azure_api",
            )
        ],
        violations=[
            PolicyViolation(
                rule_id="FINOPS-002",
                severity="FAIL",
                resource_address="azurerm_linux_virtual_machine.gpu_dev",
                message="High-cost SKU 'Standard_NC24ads_A100_v4' in 'dev' requires approval",
            )
        ],
    )


async def test_remediation_agent_multiturn_grounded_savings() -> None:
    turn = 0

    def scripted_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal turn
        turn += 1
        if turn == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="lookup_azure_sku_price",
                        args={
                            "arm_region_name": "eastus",
                            "arm_sku_name": "Standard_B2s",
                        },
                    )
                ]
            )
        if turn == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="validate_hcl_remediation",
                        args={"hcl_patch": PATCHED_HCL},
                    )
                ]
            )

        plan_payload = {
            "summary": "Downsize dev GPU VM to Standard_B2s to unblock FINOPS-002.",
            "risk_level": "HIGH",
            "actions": [
                {
                    "resource_address": "azurerm_linux_virtual_machine.gpu_dev",
                    "rule_id": "FINOPS-002",
                    "recommendation": "Replace Standard_NC24ads_A100_v4 with Standard_B2s in dev.",
                    "recommended_sku": "Standard_B2s",
                    "estimated_monthly_savings_usd": 2650.92,
                    "terraform_patch": PATCHED_HCL.strip(),
                }
            ],
            "pr_markdown_comment": (
                "## FinOps Gate: BLOCK\n"
                "Downsizing `gpu_dev` to `Standard_B2s` saves **$2,650.92/mo**."
            ),
            "grounded_tool_checks": [],
        }
        if info.output_tools:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name=info.output_tools[0].name,
                        args=plan_payload,
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(json.dumps(plan_payload))])

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        deps = FinOpsAgentDeps(pricing_client=AzurePricingClient(http_client=client))
        run = await run_remediation(
            deps=deps,
            model=FunctionModel(scripted_model),
            iac_report=_sample_blocked_report(),
        )

    assert run.requests == 3
    assert run.plan.risk_level == "HIGH"
    assert run.plan.actions[0].recommended_sku == "Standard_B2s"
    assert run.plan.actions[0].estimated_monthly_savings_usd == pytest.approx(2650.92)
    assert any("Standard_B2s=$30.37/mo" in check for check in run.plan.grounded_tool_checks)
    assert any("gate=PASS:monthly=$30.37" in check for check in run.plan.grounded_tool_checks)


async def test_remediation_agent_test_model_exercises_all_tools() -> None:
    test_model = TestModel(
        call_tools="all",
        custom_output_args={
            "summary": "Verified remediation smoke plan.",
            "risk_level": "MEDIUM",
            "actions": [],
            "pr_markdown_comment": "## FinOps Check\nAll tools executed cleanly.",
            "grounded_tool_checks": [],
        },
    )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        deps = FinOpsAgentDeps(pricing_client=AzurePricingClient(http_client=client))
        run = await run_remediation(
            deps=deps,
            model=test_model,
            iac_report=_sample_blocked_report(),
        )

    assert run.plan.risk_level == "MEDIUM"
    assert len(run.plan.grounded_tool_checks) == 2


async def test_remediation_enforces_usage_limits_and_input_validation() -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        deps = FinOpsAgentDeps(pricing_client=AzurePricingClient(http_client=client))

        with pytest.raises(ValueError, match="iac_report"):
            await run_remediation(deps=deps, model=TestModel())

        with pytest.raises(UsageLimitExceeded):
            await run_remediation(
                deps=deps,
                model=TestModel(call_tools="all"),
                iac_report=_sample_blocked_report(),
                request_limit=1,
            )
