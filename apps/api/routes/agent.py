from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field, model_validator
from pydantic_ai import UsageLimitExceeded
from pydantic_ai.models import Model

from apps.api.agent.remediation_agent import (
    FinOpsAgentDeps,
    RemediationRunResult,
    run_remediation,
)
from apps.api.core.config import Settings
from apps.api.engines.focus_duckdb import FocusSummary
from apps.api.engines.iac_parser import (
    IaCCostEstimator,
    IaCEstimateReport,
    parse_hcl2,
    parse_terraform_plan_json,
)

router = APIRouter(prefix="/v1/agent", tags=["agent"])


class RemediateRequest(BaseModel):
    iac_report: IaCEstimateReport | None = None
    plan_json: dict[str, Any] | None = None
    hcl_text: str | None = None
    focus_summary: FocusSummary | None = None
    monthly_budget_threshold_usd: float = Field(default=500.0, gt=0)

    @model_validator(mode="after")
    def validate_inputs(self) -> "RemediateRequest":
        iac_sources = sum(
            source is not None for source in (self.iac_report, self.plan_json, self.hcl_text)
        )
        if iac_sources > 1:
            raise ValueError("Provide at most one of 'iac_report', 'plan_json', or 'hcl_text'")
        if iac_sources == 0 and self.focus_summary is None:
            raise ValueError(
                "Provide at least one of 'iac_report', 'plan_json', 'hcl_text', or 'focus_summary'"
            )
        return self


@router.post("/remediate", response_model=RemediationRunResult)
async def remediate(
    request: Request,
    body: RemediateRequest,
) -> RemediationRunResult:
    settings: Settings = request.app.state.settings
    iac_report = body.iac_report

    if body.plan_json is not None or body.hcl_text is not None:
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
        iac_report = await estimator.estimate_resources(
            resources,
            monthly_budget_threshold_usd=body.monthly_budget_threshold_usd,
        )

    deps = FinOpsAgentDeps(
        pricing_client=request.app.state.pricing_client,
        budget_threshold_usd=body.monthly_budget_threshold_usd,
    )
    model: str | Model = request.app.state.agent_model

    try:
        run_result = await run_remediation(
            deps=deps,
            model=model,
            iac_report=iac_report,
            focus_summary=body.focus_summary,
            request_limit=settings.agent_request_limit,
            tool_calls_limit=settings.agent_tool_calls_limit,
            total_tokens_limit=settings.agent_total_tokens_limit,
        )
    except UsageLimitExceeded as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Agent usage limit exceeded: {exc}",
        ) from exc

    await request.app.state.db["remediation_runs"].insert_one(
        {
            "created_at": datetime.now(UTC),
            "model_used": run_result.model_used,
            "requests": run_result.requests,
            "input_tokens": run_result.input_tokens,
            "output_tokens": run_result.output_tokens,
            "risk_level": run_result.plan.risk_level,
            "action_count": len(run_result.plan.actions),
            "grounded_tool_checks": run_result.plan.grounded_tool_checks,
        }
    )
    return run_result
