from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import UsageLimitExceeded, models
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from apps.api.agent.remediation_agent import FinOpsAgentDeps, run_remediation
from apps.api.core.telemetry import configure_telemetry
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.main import app
from apps.cli.pr_gate import PR_COMMENT_MARKER, evaluate_iac_file, exit_code_for_gate
from evals.remediation_evals import _build_offline_model, _mock_azure_handler
from tests.test_remediation_agent import _sample_blocked_report

models.ALLOW_MODEL_REQUESTS = False


def test_otel_captures_fastapi_and_pydantic_ai_spans() -> None:
    exporter = InMemorySpanExporter()
    configure_telemetry(app=app, extra_exporter=exporter)
    exporter.clear()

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

    with TestClient(app) as client:
        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler))
        app.state.pricing_client = AzurePricingClient(http_client=http_client)
        app.state.agent_model = _build_offline_model("finops_002_dev_gpu_block")
        response = client.post("/v1/agent/remediate", json={"hcl_text": hcl})

    assert response.status_code == 200
    span_names = [span.name for span in exporter.get_finished_spans()]
    assert any("/v1/agent/remediate" in name for name in span_names)
    assert any("agent" in name.lower() or "chat" in name.lower() for name in span_names)


async def test_tool_calls_and_token_limits_guardrails() -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        deps = FinOpsAgentDeps(pricing_client=AzurePricingClient(http_client=client))

        with pytest.raises(UsageLimitExceeded):
            await run_remediation(
                deps=deps,
                model=TestModel(call_tools="all"),
                iac_report=_sample_blocked_report(),
                tool_calls_limit=1,
            )

        with pytest.raises(UsageLimitExceeded):
            await run_remediation(
                deps=deps,
                model=TestModel(call_tools=[]),
                iac_report=_sample_blocked_report(),
                total_tokens_limit=1,
            )


async def test_pr_gate_cli_block_and_pass_flows(tmp_path: Path) -> None:
    blocked_tf = tmp_path / "blocked.tf"
    blocked_tf.write_text(
        """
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
        """,
        encoding="utf-8",
    )

    pass_tf = tmp_path / "pass.tf"
    pass_tf.write_text(
        """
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
        """,
        encoding="utf-8",
    )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        pricing = AzurePricingClient(http_client=client)

        blocked_report, remediation, blocked_md = await evaluate_iac_file(
            input_path=blocked_tf,
            budget_threshold_usd=500.0,
            pricing_client=pricing,
            with_agent=True,
            agent_model=_build_offline_model("finops_002_dev_gpu_block"),
        )
        pass_report, pass_remediation, pass_md = await evaluate_iac_file(
            input_path=pass_tf,
            budget_threshold_usd=500.0,
            pricing_client=pricing,
            with_agent=True,
            agent_model=_build_offline_model("finops_002_dev_gpu_block"),
        )

    assert blocked_report.gate_status == "BLOCK"
    assert exit_code_for_gate(blocked_report.gate_status) == 2
    assert remediation is not None
    assert PR_COMMENT_MARKER in blocked_md
    assert "FINOPS-002" in blocked_md
    assert "Agentic Remediation Plan" in blocked_md

    assert pass_report.gate_status == "PASS"
    assert exit_code_for_gate(pass_report.gate_status) == 0
    assert exit_code_for_gate("WARN", fail_on_warn=True) == 1
    assert pass_remediation is None
    assert "All FinOps policy rules" in pass_md


async def test_pr_gate_degrades_gracefully_when_llm_fails(tmp_path: Path) -> None:
    blocked_tf = tmp_path / "blocked.tf"
    blocked_tf.write_text(
        """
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
        """,
        encoding="utf-8",
    )

    def _failing_model(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise RuntimeError("503 upstream overloaded")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_mock_azure_handler)) as client:
        report, remediation, md = await evaluate_iac_file(
            input_path=blocked_tf,
            budget_threshold_usd=500.0,
            pricing_client=AzurePricingClient(http_client=client),
            with_agent=True,
            agent_model=FunctionModel(_failing_model),
        )

    assert report.gate_status == "BLOCK"
    assert exit_code_for_gate(report.gate_status) == 2
    assert remediation is None
    assert PR_COMMENT_MARKER in md
    assert "FINOPS-002" in md
    assert "Deterministic policy gate remains enforced." in md
