import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Literal

from pydantic_ai.models import Model

from apps.api.agent.remediation_agent import (
    FinOpsAgentDeps,
    RemediationRunResult,
    run_remediation,
)
from apps.api.core.config import Settings, get_settings
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.engines.iac_parser import (
    IaCCostEstimator,
    IaCEstimateReport,
    parse_hcl2,
    parse_terraform_plan_json,
)

PR_COMMENT_MARKER = "<!-- shiftleft-finops-gate -->"


def _summarize_agent_error(exc: Exception) -> str:
    status_code = getattr(exc, "status_code", None)
    if status_code == 429:
        return f"{type(exc).__name__} (HTTP 429: upstream model quota exhausted)"
    if status_code == 503:
        return f"{type(exc).__name__} (HTTP 503: upstream model temporarily unavailable)"
    if status_code is not None:
        return f"{type(exc).__name__} (HTTP {status_code})"
    first_line = str(exc).splitlines()[0][:120] if str(exc) else "unexpected error"
    return f"{type(exc).__name__}: {first_line}"


def render_pr_markdown(
    report: IaCEstimateReport,
    remediation: RemediationRunResult | None = None,
    agent_error: str | None = None,
) -> str:
    lines: list[str] = [
        PR_COMMENT_MARKER,
        f"## Shift-Left FinOps Gate: `{report.gate_status}`",
        "",
        (
            f"**Resources:** {report.resource_count} | "
            f"**Monthly Delta:** `${report.total_monthly_delta_usd:+.2f}/mo` | "
            f"**Projected Total:** `${report.total_after_monthly_usd:.2f}/mo`"
        ),
        "",
        "| Resource | Action | SKU | Before ($/mo) | After ($/mo) | Delta ($/mo) |",
        "| :--- | :--- | :--- | ---: | ---: | ---: |",
    ]
    for item in report.resources:
        sku = item.sku or "-"
        lines.append(
            f"| `{item.address}` | `{item.action}` | `{sku}` | "
            f"${item.before_monthly_usd:.2f} | ${item.after_monthly_usd:.2f} | "
            f"${item.monthly_delta_usd:+.2f} |"
        )

    if report.violations:
        lines.extend(["", "### Policy Violations", ""])
        for violation in report.violations:
            lines.append(
                f"- **{violation.rule_id}** (`{violation.severity}`) "
                f"on `{violation.resource_address}`: {violation.message}"
            )
    else:
        lines.extend(["", "All FinOps policy rules (`FINOPS-001` to `FINOPS-004`) passed."])

    if remediation is not None:
        lines.extend(
            [
                "",
                "---",
                "",
                "### Agentic Remediation Plan",
                "",
                remediation.plan.pr_markdown_comment,
                "",
                (
                    f"_Model: `{remediation.model_used}` | "
                    f"Risk: `{remediation.plan.risk_level}` | "
                    f"Tokens: {remediation.input_tokens} in / {remediation.output_tokens} out_"
                ),
            ]
        )
        if remediation.plan.grounded_tool_checks:
            checks = ", ".join(f"`{c}`" for c in remediation.plan.grounded_tool_checks)
            lines.append(f"_Grounded tool checks: {checks}_")
    elif agent_error is not None:
        lines.extend(
            [
                "",
                "---",
                "",
                "### Agentic Remediation Plan",
                "",
                (
                    f"_AI remediation unavailable (`{agent_error}`). "
                    "Deterministic policy gate remains enforced._"
                ),
            ]
        )

    return "\n".join(lines)


async def evaluate_iac_file(
    input_path: Path,
    budget_threshold_usd: float = 500.0,
    pricing_client: AzurePricingClient | None = None,
    with_agent: bool = False,
    agent_model: str | Model | None = None,
    settings: Settings | None = None,
) -> tuple[IaCEstimateReport, RemediationRunResult | None, str]:
    raw_text = await asyncio.to_thread(input_path.read_text, encoding="utf-8")
    if input_path.suffix.lower() == ".json":
        resources = parse_terraform_plan_json(raw_text)
    else:
        resources = parse_hcl2(raw_text)

    client = pricing_client or AzurePricingClient()
    estimator = IaCCostEstimator(client)
    report = await estimator.estimate_resources(
        resources,
        monthly_budget_threshold_usd=budget_threshold_usd,
    )

    remediation: RemediationRunResult | None = None
    agent_error: str | None = None
    if with_agent and report.violations:
        cfg = settings or get_settings()
        selected_model: str | Model = agent_model or cfg.llm_model
        can_call = not isinstance(selected_model, str) or bool(os.environ.get("GOOGLE_API_KEY"))
        if can_call:
            deps = FinOpsAgentDeps(
                pricing_client=client,
                budget_threshold_usd=budget_threshold_usd,
            )
            try:
                remediation = await run_remediation(
                    deps=deps,
                    model=selected_model,
                    iac_report=report,
                    request_limit=cfg.agent_request_limit,
                    tool_calls_limit=cfg.agent_tool_calls_limit,
                    total_tokens_limit=cfg.agent_total_tokens_limit,
                )
            except Exception as exc:
                agent_error = _summarize_agent_error(exc)

    markdown = render_pr_markdown(report, remediation, agent_error=agent_error)
    return report, remediation, markdown


def exit_code_for_gate(
    gate_status: Literal["PASS", "WARN", "BLOCK"],
    fail_on_warn: bool = False,
) -> int:
    if gate_status == "BLOCK":
        return 2
    if gate_status == "WARN" and fail_on_warn:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shift-Left FinOps IaC PR Gate CLI.")
    parser.add_argument("--input", required=True, type=Path, help="Path to .tf or plan JSON")
    parser.add_argument("--budget", type=float, default=500.0, help="Monthly cap in USD")
    parser.add_argument("--with-agent", action="store_true", help="Run AI remediation")
    parser.add_argument("--fail-on-warn", action="store_true", help="Fail on WARN status")
    parser.add_argument("--output-markdown", type=Path, default=None, help="Markdown output")
    parser.add_argument("--output-json", type=Path, default=None, help="JSON report output")
    args = parser.parse_args(argv)

    report, remediation, markdown = asyncio.run(
        evaluate_iac_file(
            input_path=args.input,
            budget_threshold_usd=args.budget,
            with_agent=args.with_agent,
        )
    )

    if args.output_markdown is not None:
        args.output_markdown.write_text(markdown, encoding="utf-8")
    if args.output_json is not None:
        payload = {
            "report": report.model_dump(mode="json"),
            "remediation": remediation.model_dump(mode="json") if remediation else None,
        }
        args.output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(markdown)
    return exit_code_for_gate(report.gate_status, fail_on_warn=args.fail_on_warn)


if __name__ == "__main__":
    sys.exit(main())
