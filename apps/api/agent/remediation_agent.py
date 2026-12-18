import json
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext, UsageLimits
from pydantic_ai.models import Model

from apps.api.engines.azure_pricing import AzurePricingClient, PriceLookupError
from apps.api.engines.focus_duckdb import FocusSummary
from apps.api.engines.iac_parser import (
    IaCCostEstimator,
    IaCEstimateReport,
    parse_hcl2,
)

AGENT_INSTRUCTIONS = """
You are a Principal Cloud & AI FinOps Remediation Engineer.
Analyze the deterministic IaC policy report and/or FOCUS 1.5 cost telemetry provided.

Strict rules:
1. NEVER invent or estimate Azure SKU prices from memory. Always call
   `lookup_azure_sku_price` to verify the monthly USD rate of any alternative SKU.
2. When proposing a Terraform HCL fix, call `validate_hcl_remediation` to confirm
   your patch parses cleanly and passes FinOps policies (`PASS` or `WARN`).
3. Every `estimated_monthly_savings_usd` must be grounded in the difference between
   the reported cost and the tool-verified replacement cost (use 0.0 if no cost reduction).
4. Produce a concise, actionable `pr_markdown_comment` suitable for posting directly
   on a GitHub Pull Request.
5. When FINOPS-002 blocks a non-prod GPU SKU (NC/ND/NV), do not repeatedly
   validate other blocked GPU SKUs—price 1-2 compliant CPU alternatives
   (e.g., Standard_D4s_v5 or Standard_B2s) and validate the single best patch.
""".strip()


@dataclass
class FinOpsAgentDeps:
    pricing_client: AzurePricingClient
    budget_threshold_usd: float = 500.0
    tool_audit_log: list[str] = field(default_factory=list)


class SkuPriceLookupResult(BaseModel):
    found: bool
    service_name: str
    arm_region_name: str
    arm_sku_name: str
    monthly_usd: float | None = None
    pricing_source: str = "unpriced"
    error: str | None = None


class HclValidationResult(BaseModel):
    valid: bool
    gate_status: str = "ERROR"
    total_after_monthly_usd: float = 0.0
    violation_rules: list[str] = Field(default_factory=list)
    error: str | None = None


class RemediationAction(BaseModel):
    resource_address: str
    rule_id: str
    recommendation: str
    recommended_sku: str | None = None
    estimated_monthly_savings_usd: float = Field(default=0.0, ge=0.0)
    terraform_patch: str | None = None


class RemediationPlan(BaseModel):
    summary: str
    risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    actions: list[RemediationAction] = Field(default_factory=list)
    pr_markdown_comment: str
    grounded_tool_checks: list[str] = Field(default_factory=list)


class RemediationRunResult(BaseModel):
    plan: RemediationPlan
    model_used: str
    requests: int
    input_tokens: int
    output_tokens: int


remediation_agent: Agent[FinOpsAgentDeps, RemediationPlan] = Agent(
    None,
    deps_type=FinOpsAgentDeps,
    output_type=RemediationPlan,
    retries=2,
    instructions=AGENT_INSTRUCTIONS,
)


@remediation_agent.tool
async def lookup_azure_sku_price(
    ctx: RunContext[FinOpsAgentDeps],
    arm_region_name: str,
    arm_sku_name: str,
    service_name: str = "Virtual Machines",
) -> SkuPriceLookupResult:
    """Look up the live or TTL-cached monthly USD price for an Azure SKU."""
    try:
        quote = await ctx.deps.pricing_client.get_price(
            service_name=service_name,
            arm_region_name=arm_region_name,
            arm_sku_name=arm_sku_name,
        )
    except PriceLookupError as exc:
        ctx.deps.tool_audit_log.append(
            f"lookup_azure_sku_price:{arm_region_name}:{arm_sku_name}:not_found"
        )
        return SkuPriceLookupResult(
            found=False,
            service_name=service_name,
            arm_region_name=arm_region_name,
            arm_sku_name=arm_sku_name,
            error=str(exc),
        )

    monthly_usd = quote.monthly_estimate()
    ctx.deps.tool_audit_log.append(
        f"lookup_azure_sku_price:{quote.arm_region_name}:{quote.arm_sku_name}=${monthly_usd:.2f}/mo"
    )
    return SkuPriceLookupResult(
        found=True,
        service_name=quote.service_name,
        arm_region_name=quote.arm_region_name,
        arm_sku_name=quote.arm_sku_name,
        monthly_usd=monthly_usd,
        pricing_source=quote.source,
    )


@remediation_agent.tool
async def validate_hcl_remediation(
    ctx: RunContext[FinOpsAgentDeps],
    hcl_patch: str,
) -> HclValidationResult:
    """Parse and price a proposed Terraform HCL2 patch against FinOps policy gates."""
    try:
        resources = parse_hcl2(hcl_patch)
        estimator = IaCCostEstimator(ctx.deps.pricing_client)
        report = await estimator.estimate_resources(
            resources,
            monthly_budget_threshold_usd=ctx.deps.budget_threshold_usd,
        )
    except Exception as exc:
        ctx.deps.tool_audit_log.append("validate_hcl_remediation:parse_error")
        return HclValidationResult(valid=False, error=str(exc))

    rules = [v.rule_id for v in report.violations]
    ctx.deps.tool_audit_log.append(
        f"validate_hcl_remediation:gate={report.gate_status}:"
        f"monthly=${report.total_after_monthly_usd:.2f}"
    )
    return HclValidationResult(
        valid=True,
        gate_status=report.gate_status,
        total_after_monthly_usd=report.total_after_monthly_usd,
        violation_rules=rules,
    )


@remediation_agent.output_validator
def enforce_remediation_guardrails(
    ctx: RunContext[FinOpsAgentDeps],
    output: RemediationPlan,
) -> RemediationPlan:
    if not output.pr_markdown_comment.strip():
        raise ModelRetry("pr_markdown_comment must be a non-empty Markdown PR summary.")
    return output.model_copy(
        update={"grounded_tool_checks": list(ctx.deps.tool_audit_log)},
    )


def _build_remediation_prompt(
    iac_report: IaCEstimateReport | None,
    focus_summary: FocusSummary | None,
) -> str:
    sections: list[str] = []
    if iac_report is not None:
        sections.append(
            "### Deterministic IaC Cost & Policy Report\n"
            f"```json\n{json.dumps(iac_report.model_dump(mode='json'), indent=2)}\n```"
        )
    if focus_summary is not None:
        sections.append(
            "### Deterministic FOCUS 1.5 Spend & Anomaly Summary\n"
            f"```json\n{json.dumps(focus_summary.model_dump(mode='json'), indent=2)}\n```"
        )
    sections.append(
        "Generate a grounded RemediationPlan. Verify any replacement SKU rate and "
        "Terraform HCL patch with your tools before finalizing."
    )
    return "\n\n".join(sections)


async def run_remediation(
    deps: FinOpsAgentDeps,
    model: str | Model,
    iac_report: IaCEstimateReport | None = None,
    focus_summary: FocusSummary | None = None,
    request_limit: int = 8,
    tool_calls_limit: int | None = None,
    total_tokens_limit: int | None = None,
) -> RemediationRunResult:
    if iac_report is None and focus_summary is None:
        raise ValueError("Provide at least one of 'iac_report' or 'focus_summary'")

    prompt = _build_remediation_prompt(iac_report=iac_report, focus_summary=focus_summary)
    result = await remediation_agent.run(
        prompt,
        deps=deps,
        model=model,
        usage_limits=UsageLimits(
            request_limit=request_limit,
            tool_calls_limit=tool_calls_limit,
            total_tokens_limit=total_tokens_limit,
        ),
    )
    usage = result.usage
    model_label = model if isinstance(model, str) else model.model_name
    return RemediationRunResult(
        plan=result.output,
        model_used=model_label,
        requests=usage.requests,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
    )
