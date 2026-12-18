import json
from typing import Any, Literal

import hcl2
from pydantic import BaseModel, Field

from apps.api.engines.azure_pricing import AzurePricingClient, PriceLookupError

REQUIRED_FINOPS_TAGS: tuple[str, ...] = ("owner", "cost_center", "environment")
NON_PROD_ENVS: frozenset[str] = frozenset({"dev", "development", "stage", "staging", "test", "qa"})
HIGH_COST_SKU_PREFIXES: tuple[str, ...] = (
    "Standard_NC",
    "Standard_ND",
    "Standard_NV",
    "Standard_D16",
    "Standard_D32",
    "Standard_D64",
    "Standard_E16",
    "Standard_E32",
)
ACA_IDLE_VCPU_PER_SEC_USD = 0.000003
ACA_IDLE_GIB_PER_SEC_USD = 0.000003
SECONDS_PER_MONTH = 2_628_000.0


class IaCResource(BaseModel):
    address: str
    resource_type: str
    action: Literal["create", "update", "delete", "replace", "no-op"]
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None


class PolicyViolation(BaseModel):
    rule_id: str
    severity: Literal["WARNING", "FAIL"]
    resource_address: str
    message: str


class ResourceCostEstimate(BaseModel):
    address: str
    resource_type: str
    action: str
    region: str = ""
    sku: str = ""
    before_monthly_usd: float = 0.0
    after_monthly_usd: float = 0.0
    monthly_delta_usd: float = 0.0
    pricing_source: str = "unpriced"


class IaCEstimateReport(BaseModel):
    resource_count: int
    total_before_monthly_usd: float
    total_after_monthly_usd: float
    total_monthly_delta_usd: float
    gate_status: Literal["PASS", "WARN", "BLOCK"]
    resources: list[ResourceCostEstimate] = Field(default_factory=list)
    violations: list[PolicyViolation] = Field(default_factory=list)


def _clean_hcl_value(value: Any) -> Any:
    if isinstance(value, str):
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            return value[1:-1]
        return value
    if isinstance(value, list):
        return [_clean_hcl_value(item) for item in value]
    if isinstance(value, dict):
        return {
            _clean_hcl_value(str(key)): _clean_hcl_value(val)
            for key, val in value.items()
            if not str(key).startswith("__")
        }
    return value


def _first_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0]
    return {}


def _map_plan_actions(
    actions: list[str],
) -> Literal["create", "update", "delete", "replace", "no-op"]:
    action_set = set(actions)
    if action_set == {"delete", "create"}:
        return "replace"
    if "create" in action_set:
        return "create"
    if "update" in action_set:
        return "update"
    if "delete" in action_set:
        return "delete"
    return "no-op"


def parse_terraform_plan_json(raw_plan: str | dict[str, Any]) -> list[IaCResource]:
    plan: dict[str, Any] = json.loads(raw_plan) if isinstance(raw_plan, str) else raw_plan
    if "resource_changes" not in plan or not isinstance(plan["resource_changes"], list):
        raise ValueError("Invalid Terraform/OpenTofu plan JSON: missing 'resource_changes' list")

    resources: list[IaCResource] = []
    for entry in plan["resource_changes"]:
        change = entry.get("change", {})
        action = _map_plan_actions(list(change.get("actions", ["no-op"])))
        resources.append(
            IaCResource(
                address=str(entry.get("address", "")),
                resource_type=str(entry.get("type", "")),
                action=action,
                before=change.get("before"),
                after=change.get("after"),
            )
        )
    return resources


def parse_hcl2(hcl_text: str) -> list[IaCResource]:
    parsed_raw: dict[str, Any] = hcl2.loads(hcl_text)
    parsed: dict[str, Any] = _clean_hcl_value(parsed_raw)
    resources: list[IaCResource] = []

    for block in parsed.get("resource", []):
        if not isinstance(block, dict):
            continue
        for resource_type, instances in block.items():
            if not isinstance(instances, dict):
                continue
            for name, attrs in instances.items():
                if not isinstance(attrs, dict):
                    continue
                resources.append(
                    IaCResource(
                        address=f"{resource_type}.{name}",
                        resource_type=resource_type,
                        action="create",
                        before=None,
                        after=attrs,
                    )
                )
    return resources


class IaCCostEstimator:
    def __init__(self, pricing_client: AzurePricingClient) -> None:
        self._pricing_client = pricing_client

    async def estimate_resources(
        self,
        resources: list[IaCResource],
        monthly_budget_threshold_usd: float = 500.0,
    ) -> IaCEstimateReport:
        estimates: list[ResourceCostEstimate] = []
        violations: list[PolicyViolation] = []

        for resource in resources:
            before_cost, _, _, _ = await self._estimate_state(
                resource.resource_type,
                resource.before,
            )
            after_cost, region, sku, source = await self._estimate_state(
                resource.resource_type,
                resource.after,
            )
            if resource.action == "delete":
                after_cost = 0.0
                _, region, sku, source = await self._estimate_state(
                    resource.resource_type,
                    resource.before,
                )

            delta = round(after_cost - before_cost, 2)
            estimates.append(
                ResourceCostEstimate(
                    address=resource.address,
                    resource_type=resource.resource_type,
                    action=resource.action,
                    region=region,
                    sku=sku,
                    before_monthly_usd=before_cost,
                    after_monthly_usd=after_cost,
                    monthly_delta_usd=delta,
                    pricing_source=source,
                )
            )
            if resource.action != "delete" and resource.after is not None:
                violations.extend(self._evaluate_policies(resource, sku))

        total_before = round(sum(item.before_monthly_usd for item in estimates), 2)
        total_after = round(sum(item.after_monthly_usd for item in estimates), 2)
        total_delta = round(total_after - total_before, 2)

        if total_delta > monthly_budget_threshold_usd:
            violations.append(
                PolicyViolation(
                    rule_id="FINOPS-004",
                    severity="FAIL",
                    resource_address="pr_total",
                    message=(
                        f"Projected monthly cost delta (${total_delta:.2f}) exceeds "
                        f"budget gate threshold (${monthly_budget_threshold_usd:.2f})"
                    ),
                )
            )

        gate_status = self._compute_gate_status(violations)
        return IaCEstimateReport(
            resource_count=len(estimates),
            total_before_monthly_usd=total_before,
            total_after_monthly_usd=total_after,
            total_monthly_delta_usd=total_delta,
            gate_status=gate_status,
            resources=estimates,
            violations=violations,
        )

    async def _estimate_state(
        self,
        resource_type: str,
        attrs: dict[str, Any] | None,
    ) -> tuple[float, str, str, str]:
        if not attrs:
            return 0.0, "", "", "none"

        region = str(attrs.get("location", "eastus"))

        if resource_type in {"azurerm_linux_virtual_machine", "azurerm_windows_virtual_machine"}:
            sku = str(attrs.get("size", ""))
            return await self._price_sku("Virtual Machines", region, sku, multiplier=1)

        if resource_type == "azurerm_kubernetes_cluster":
            pool = _first_dict(attrs.get("default_node_pool"))
            sku = str(pool.get("vm_size", ""))
            node_count = int(pool.get("node_count", 1))
            return await self._price_sku("Virtual Machines", region, sku, multiplier=node_count)

        if resource_type == "azurerm_container_app":
            return self._estimate_container_app(attrs, region)

        return 0.0, region, str(attrs.get("sku_name", "")), "unpriced"

    async def _price_sku(
        self,
        service_name: str,
        region: str,
        sku: str,
        multiplier: int,
    ) -> tuple[float, str, str, str]:
        if not sku:
            return 0.0, region, "", "unpriced"
        try:
            quote = await self._pricing_client.get_price(
                service_name=service_name,
                arm_region_name=region,
                arm_sku_name=sku,
            )
            monthly = round(quote.monthly_estimate() * multiplier, 2)
            return monthly, region, sku, quote.source
        except PriceLookupError:
            return 0.0, region, sku, "unpriced"

    def _estimate_container_app(
        self,
        attrs: dict[str, Any],
        region: str,
    ) -> tuple[float, str, str, str]:
        template = _first_dict(attrs.get("template"))
        min_replicas = int(template.get("min_replicas", 0))
        if min_replicas <= 0:
            return 0.0, region, "consumption-scale-to-zero", "consumption_formula"

        container = _first_dict(template.get("container"))
        cpu = float(container.get("cpu", 0.5))
        memory_raw = str(container.get("memory", "1Gi")).lower().replace("gi", "").strip()
        memory_gib = float(memory_raw) if memory_raw else 1.0

        idle_cost = (
            min_replicas
            * (cpu * ACA_IDLE_VCPU_PER_SEC_USD + memory_gib * ACA_IDLE_GIB_PER_SEC_USD)
            * SECONDS_PER_MONTH
        )
        return round(idle_cost, 2), region, f"consumption-min-{min_replicas}", "consumption_formula"

    def _evaluate_policies(
        self,
        resource: IaCResource,
        sku: str,
    ) -> list[PolicyViolation]:
        attrs = resource.after or {}
        raw_tags = _first_dict(attrs.get("tags"))
        tags = {str(k).lower(): str(v).lower() for k, v in raw_tags.items()}
        env = tags.get("environment", "")
        violations: list[PolicyViolation] = []

        missing_tags = [tag for tag in REQUIRED_FINOPS_TAGS if not tags.get(tag)]
        if missing_tags:
            violations.append(
                PolicyViolation(
                    rule_id="FINOPS-001",
                    severity="WARNING",
                    resource_address=resource.address,
                    message=f"Missing required FinOps attribution tags: {', '.join(missing_tags)}",
                )
            )

        is_high_cost = any(sku.startswith(prefix) for prefix in HIGH_COST_SKU_PREFIXES)
        if env in NON_PROD_ENVS and is_high_cost and tags.get("finops_approved") != "true":
            violations.append(
                PolicyViolation(
                    rule_id="FINOPS-002",
                    severity="FAIL",
                    resource_address=resource.address,
                    message=(f"High-cost SKU '{sku}' in '{env}' requires tag finops_approved=true"),
                )
            )

        if resource.resource_type == "azurerm_container_app" and env in NON_PROD_ENVS:
            template = _first_dict(attrs.get("template"))
            min_replicas = int(template.get("min_replicas", 0))
            if min_replicas > 0:
                violations.append(
                    PolicyViolation(
                        rule_id="FINOPS-003",
                        severity="WARNING",
                        resource_address=resource.address,
                        message=(
                            f"Container App sets min_replicas={min_replicas} in '{env}'; "
                            "set min_replicas=0 for scale-to-zero savings"
                        ),
                    )
                )

        return violations

    def _compute_gate_status(
        self,
        violations: list[PolicyViolation],
    ) -> Literal["PASS", "WARN", "BLOCK"]:
        if any(v.severity == "FAIL" for v in violations):
            return "BLOCK"
        if any(v.severity == "WARNING" for v in violations):
            return "WARN"
        return "PASS"
