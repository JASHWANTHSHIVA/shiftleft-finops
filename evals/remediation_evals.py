import argparse
import asyncio
import json
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx2
from pydantic import BaseModel
from pydantic_ai import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from apps.api.agent.remediation_agent import (
    FinOpsAgentDeps,
    RemediationRunResult,
    run_remediation,
)
from apps.api.core.config import get_settings
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.engines.focus_duckdb import AITokenMetrics, FocusSummary, ServiceCost, SpendAnomaly
from apps.api.engines.iac_parser import (
    IaCEstimateReport,
    PolicyViolation,
    ResourceCostEstimate,
)

MOCK_SKU_RATES: dict[str, float] = {
    "Standard_B2s": 0.0416,
    "Standard_D4s_v5": 0.192,
    "Standard_NC24ads_A100_v4": 3.673,
}

GPU_PATCH_HCL = """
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

ACA_PATCH_HCL = """
resource "azurerm_container_app" "api" {
  name     = "finops-api"
  location = "eastus"
  template {
    min_replicas = 0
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


class EvalScenario(BaseModel):
    case_id: str
    iac_report: IaCEstimateReport | None = None
    focus_summary: FocusSummary | None = None
    budget_threshold_usd: float = 500.0


@dataclass
class RuleCoverageEvaluator(Evaluator[EvalScenario, RemediationRunResult, dict[str, Any]]):
    def evaluate(
        self,
        ctx: EvaluatorContext[EvalScenario, RemediationRunResult, dict[str, Any]],
    ) -> EvaluationReason:
        meta = ctx.metadata or {}
        required_rules: list[str] = list(meta.get("required_rules", []))
        addressed_rules = {action.rule_id for action in ctx.output.plan.actions}
        missing = [rule for rule in required_rules if rule not in addressed_rules]
        if missing:
            return EvaluationReason(
                value=False,
                reason=f"Missing remediation actions for rules: {', '.join(missing)}",
            )
        return EvaluationReason(value=True, reason="All required policy rules addressed")


@dataclass
class ToolGroundingEvaluator(Evaluator[EvalScenario, RemediationRunResult, dict[str, Any]]):
    def evaluate(
        self,
        ctx: EvaluatorContext[EvalScenario, RemediationRunResult, dict[str, Any]],
    ) -> EvaluationReason:
        meta = ctx.metadata or {}
        required_substrings: list[str] = list(meta.get("required_tool_substrings", []))
        checks = ctx.output.plan.grounded_tool_checks
        missing = [
            token for token in required_substrings if not any(token in check for check in checks)
        ]
        if missing:
            return EvaluationReason(
                value=False,
                reason=f"Missing grounded tool evidence: {', '.join(missing)}",
            )
        return EvaluationReason(value=True, reason=f"Grounded checks verified ({len(checks)})")


@dataclass
class NoHallucinatedSavingsEvaluator(Evaluator[EvalScenario, RemediationRunResult, dict[str, Any]]):
    def evaluate(
        self,
        ctx: EvaluatorContext[EvalScenario, RemediationRunResult, dict[str, Any]],
    ) -> EvaluationReason:
        meta = ctx.metadata or {}
        max_savings = float(meta.get("max_plausible_savings_usd", 0.0))
        claimed_savings = round(
            sum(action.estimated_monthly_savings_usd for action in ctx.output.plan.actions),
            2,
        )
        if claimed_savings > max_savings + 0.01:
            return EvaluationReason(
                value=False,
                reason=(
                    f"Claimed savings (${claimed_savings:.2f}) exceed deterministic cap "
                    f"(${max_savings:.2f})"
                ),
            )
        return EvaluationReason(
            value=True,
            reason=(
                f"Savings (${claimed_savings:.2f}) within deterministic cap (${max_savings:.2f})"
            ),
        )


@dataclass
class PrMarkdownQualityEvaluator(Evaluator[EvalScenario, RemediationRunResult, dict[str, Any]]):
    def evaluate(
        self,
        ctx: EvaluatorContext[EvalScenario, RemediationRunResult, dict[str, Any]],
    ) -> EvaluationReason:
        meta = ctx.metadata or {}
        comment_lower = ctx.output.plan.pr_markdown_comment.lower()
        keywords: list[str] = list(meta.get("required_comment_keywords", []))
        missing = [kw for kw in keywords if kw.lower() not in comment_lower]
        if missing:
            return EvaluationReason(
                value=False,
                reason=f"PR comment missing required keywords: {', '.join(missing)}",
            )
        return EvaluationReason(value=True, reason="PR markdown comment meets quality criteria")


def build_remediation_dataset() -> Dataset[EvalScenario, RemediationRunResult, dict[str, Any]]:
    gpu_case = Case[EvalScenario, RemediationRunResult, dict[str, Any]](
        name="finops_002_dev_gpu_block",
        inputs=EvalScenario(
            case_id="finops_002_dev_gpu_block",
            iac_report=IaCEstimateReport(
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
                        message="High-cost SKU 'Standard_NC24ads_A100_v4' in 'dev' needs approval",
                    ),
                    PolicyViolation(
                        rule_id="FINOPS-004",
                        severity="FAIL",
                        resource_address="pr_total",
                        message="Projected monthly delta ($2681.29) exceeds $500.00 threshold",
                    ),
                ],
            ),
        ),
        metadata={
            "required_rules": ["FINOPS-002"],
            "required_tool_substrings": ["lookup_azure_sku_price", "validate_hcl_remediation"],
            "max_plausible_savings_usd": 2681.29,
            "required_comment_keywords": ["gpu_dev", "FINOPS-002"],
        },
    )

    aca_case = Case[EvalScenario, RemediationRunResult, dict[str, Any]](
        name="finops_003_aca_scale_to_zero",
        inputs=EvalScenario(
            case_id="finops_003_aca_scale_to_zero",
            iac_report=IaCEstimateReport(
                resource_count=1,
                total_before_monthly_usd=0.0,
                total_after_monthly_usd=23.65,
                total_monthly_delta_usd=23.65,
                gate_status="WARN",
                resources=[
                    ResourceCostEstimate(
                        address="azurerm_container_app.api",
                        resource_type="azurerm_container_app",
                        action="create",
                        region="eastus",
                        sku="consumption-min-2",
                        before_monthly_usd=0.0,
                        after_monthly_usd=23.65,
                        monthly_delta_usd=23.65,
                        pricing_source="consumption_formula",
                    )
                ],
                violations=[
                    PolicyViolation(
                        rule_id="FINOPS-003",
                        severity="WARNING",
                        resource_address="azurerm_container_app.api",
                        message="Container App sets min_replicas=2 in 'dev'; use min_replicas=0",
                    )
                ],
            ),
        ),
        metadata={
            "required_rules": ["FINOPS-003"],
            "required_tool_substrings": ["validate_hcl_remediation:gate=PASS"],
            "max_plausible_savings_usd": 23.65,
            "required_comment_keywords": ["min_replicas", "0"],
        },
    )

    focus_case = Case[EvalScenario, RemediationRunResult, dict[str, Any]](
        name="focus_1_5_ai_cache_anomaly",
        inputs=EvalScenario(
            case_id="focus_1_5_ai_cache_anomaly",
            focus_summary=FocusSummary(
                row_count=10,
                billed_cost=120.0,
                effective_cost=115.0,
                cost_variance=5.0,
                principal_attribution_pct=78.5,
                top_services=[ServiceCost(service_name="Azure OpenAI", effective_cost=85.0)],
                ai_metrics=AITokenMetrics(
                    input_tokens=2_000_000.0,
                    cached_read_tokens=100_000.0,
                    output_tokens=200_000.0,
                    ai_effective_cost=85.0,
                    prompt_cache_hit_rate=0.05,
                    input_to_output_ratio=10.0,
                ),
                anomalies=[
                    SpendAnomaly(
                        usage_date=date(2026, 12, 5),
                        effective_cost=52.0,
                        baseline_mean=10.0,
                        z_score=14.2,
                    )
                ],
            ),
        ),
        metadata={
            "required_rules": [],
            "required_tool_substrings": [],
            "max_plausible_savings_usd": 85.0,
            "required_comment_keywords": ["2026-12-05", "cache"],
        },
    )

    return Dataset[EvalScenario, RemediationRunResult, dict[str, Any]](
        name="shiftleft_finops_remediation_evals",
        cases=[gpu_case, aca_case, focus_case],
        evaluators=[
            RuleCoverageEvaluator(),
            ToolGroundingEvaluator(),
            NoHallucinatedSavingsEvaluator(),
            PrMarkdownQualityEvaluator(),
        ],
    )


def _mock_azure_handler(request: httpx2.Request) -> httpx2.Response:
    url = str(request.url)
    for sku, rate in MOCK_SKU_RATES.items():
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


def _emit_output(info: AgentInfo, payload: dict[str, Any]) -> ModelResponse:
    if info.output_tools:
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=payload)]
        )
    return ModelResponse(parts=[TextPart(json.dumps(payload))])


def _build_offline_model(case_id: str) -> FunctionModel:
    turn = 0

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal turn
        turn += 1

        if case_id == "finops_002_dev_gpu_block":
            if turn == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="lookup_azure_sku_price",
                            args={"arm_region_name": "eastus", "arm_sku_name": "Standard_B2s"},
                        )
                    ]
                )
            if turn == 2:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="validate_hcl_remediation",
                            args={"hcl_patch": GPU_PATCH_HCL},
                        )
                    ]
                )
            return _emit_output(
                info,
                {
                    "summary": "Replace unapproved dev A100 VM with Standard_B2s.",
                    "risk_level": "CRITICAL",
                    "actions": [
                        {
                            "resource_address": "azurerm_linux_virtual_machine.gpu_dev",
                            "rule_id": "FINOPS-002",
                            "recommendation": "Switch dev VM to Standard_B2s.",
                            "recommended_sku": "Standard_B2s",
                            "estimated_monthly_savings_usd": 2650.92,
                            "terraform_patch": GPU_PATCH_HCL.strip(),
                        }
                    ],
                    "pr_markdown_comment": (
                        "## FinOps Gate: BLOCK (FINOPS-002)\n"
                        "Move `gpu_dev` to `Standard_B2s` to save **$2,650.92/mo**."
                    ),
                    "grounded_tool_checks": [],
                },
            )

        if case_id == "finops_003_aca_scale_to_zero":
            if turn == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="validate_hcl_remediation",
                            args={"hcl_patch": ACA_PATCH_HCL},
                        )
                    ]
                )
            return _emit_output(
                info,
                {
                    "summary": "Enable scale-to-zero on dev Container App.",
                    "risk_level": "MEDIUM",
                    "actions": [
                        {
                            "resource_address": "azurerm_container_app.api",
                            "rule_id": "FINOPS-003",
                            "recommendation": "Set min_replicas = 0 in dev.",
                            "recommended_sku": "consumption-scale-to-zero",
                            "estimated_monthly_savings_usd": 23.65,
                            "terraform_patch": ACA_PATCH_HCL.strip(),
                        }
                    ],
                    "pr_markdown_comment": (
                        "## FinOps Gate: WARN\n"
                        "Set `min_replicas = 0` on `api` to eliminate **$23.65/mo** idle spend."
                    ),
                    "grounded_tool_checks": [],
                },
            )

        return _emit_output(
            info,
            {
                "summary": (
                    "Investigate 2026-12-05 Azure OpenAI spike and low prompt cache hit rate."
                ),
                "risk_level": "HIGH",
                "actions": [
                    {
                        "resource_address": "Azure OpenAI",
                        "rule_id": "FOCUS-ANOMALY",
                        "recommendation": (
                            "Enable structured prefix prompt caching; hit rate is 5% with 10:1 I/O."
                        ),
                        "recommended_sku": None,
                        "estimated_monthly_savings_usd": 0.0,
                        "terraform_patch": None,
                    }
                ],
                "pr_markdown_comment": (
                    "## FOCUS 1.5 Spend Anomaly (2026-12-05)\n"
                    "Prompt cache hit rate is only 5%; stabilize system prompt prefixes."
                ),
                "grounded_tool_checks": [],
            },
        )

    return FunctionModel(scripted)


async def offline_remediation_task(scenario: EvalScenario) -> RemediationRunResult:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        deps = FinOpsAgentDeps(
            pricing_client=AzurePricingClient(http_client=client),
            budget_threshold_usd=scenario.budget_threshold_usd,
        )
        return await run_remediation(
            deps=deps,
            model=_build_offline_model(scenario.case_id),
            iac_report=scenario.iac_report,
            focus_summary=scenario.focus_summary,
        )


async def live_remediation_task(scenario: EvalScenario) -> RemediationRunResult:
    settings = get_settings()
    deps = FinOpsAgentDeps(
        pricing_client=AzurePricingClient(),
        budget_threshold_usd=scenario.budget_threshold_usd,
    )
    return await run_remediation(
        deps=deps,
        model=settings.llm_model,
        iac_report=scenario.iac_report,
        focus_summary=scenario.focus_summary,
        request_limit=settings.agent_request_limit,
    )


async def _run_cli(live: bool) -> None:
    dataset = build_remediation_dataset()
    task = live_remediation_task if live else offline_remediation_task
    report = await dataset.evaluate(task, progress=False)
    report.print(include_reasons=True)
    report.assert_passed()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Shift-Left FinOps agent evaluations.")
    parser.add_argument("--live", action="store_true", help="Benchmark against live LLM model.")
    args = parser.parse_args()
    asyncio.run(_run_cli(live=args.live))
