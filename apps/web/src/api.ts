export const API_BASE =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";

export interface HealthResponse {
  status: string;
  mongo: string;
  duckdb: string;
}

export interface DashboardKpis {
  total_estimates: number;
  blocked_estimates: number;
  warn_estimates: number;
  total_remediation_runs: number;
  total_input_tokens: number;
  total_output_tokens: number;
  completed_ingest_jobs: number;
  failed_ingest_jobs: number;
}

export interface EstimateAuditItem {
  created_at: string;
  gate_status: string;
  total_monthly_delta_usd: number;
  resource_count: number;
  violation_count: number;
}

export interface RemediationAuditItem {
  created_at: string;
  model_used: string;
  requests: number;
  input_tokens: number;
  output_tokens: number;
  risk_level: string;
  action_count: number;
  grounded_tool_checks: string[];
}

export interface IngestJobAuditItem {
  job_id: string;
  status: string;
  s3_key: string;
  attempts: number;
  last_error: string | null;
  updated_at: string | null;
}

export interface DashboardOverviewResponse {
  kpis: DashboardKpis;
  recent_estimates: EstimateAuditItem[];
  recent_remediation_runs: RemediationAuditItem[];
  recent_ingest_jobs: IngestJobAuditItem[];
}

export interface ResourceCostEstimate {
  address: string;
  resource_type: string;
  action: string;
  region: string | null;
  sku: string | null;
  before_monthly_usd: number;
  after_monthly_usd: number;
  monthly_delta_usd: number;
  pricing_source: string;
}

export interface PolicyViolation {
  rule_id: string;
  severity: string;
  resource_address: string;
  message: string;
}

export interface IaCEstimateReport {
  resource_count: number;
  total_before_monthly_usd: number;
  total_after_monthly_usd: number;
  total_monthly_delta_usd: number;
  gate_status: "PASS" | "WARN" | "BLOCK";
  resources: ResourceCostEstimate[];
  violations: PolicyViolation[];
}

export interface RemediationAction {
  resource_address: string;
  rule_id: string;
  recommendation: string;
  recommended_sku: string | null;
  estimated_monthly_savings_usd: number;
  terraform_patch: string | null;
}

export interface RemediationPlan {
  summary: string;
  risk_level: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
  actions: RemediationAction[];
  pr_markdown_comment: string;
  grounded_tool_checks: string[];
}

export interface RemediationRunResult {
  plan: RemediationPlan;
  model_used: string;
  requests: number;
  input_tokens: number;
  output_tokens: number;
}

export interface ServiceCost {
  service_name: string;
  effective_cost: number;
}

export interface AITokenMetrics {
  input_tokens: number;
  cached_read_tokens: number;
  output_tokens: number;
  ai_effective_cost: number;
  prompt_cache_hit_rate: number;
  input_to_output_ratio: number;
}

export interface SpendAnomaly {
  usage_date: string;
  effective_cost: number;
  baseline_mean: number;
  z_score: number;
}

export interface FocusSummary {
  row_count: number;
  billed_cost: number;
  effective_cost: number;
  cost_variance: number;
  principal_attribution_pct: number;
  top_services: ServiceCost[];
  ai_metrics: AITokenMetrics;
  anomalies: SpendAnomaly[];
}

export interface HclPreset {
  id: string;
  label: string;
  badge: string;
  hcl: string;
}

export const HCL_PRESETS: HclPreset[] = [
  {
    id: "blocked-gpu",
    label: "Dev A100 GPU (FINOPS-002 Block)",
    badge: "BLOCK",
    hcl: `resource "azurerm_linux_virtual_machine" "gpu_dev" {
  name     = "finops-dev-gpu"
  location = "eastus"
  size     = "Standard_NC24ads_A100_v4"

  tags = {
    owner       = "ml-team"
    cost_center = "cc-202"
    environment = "dev"
  }
}`,
  },
  {
    id: "warn-aca",
    label: "Container App min_replicas=2 (FINOPS-003)",
    badge: "WARN",
    hcl: `resource "azurerm_container_app" "api" {
  name     = "finops-dev-api"
  location = "eastus"

  template {
    min_replicas = 2
    container {
      cpu    = 0.5
      memory = "1Gi"
    }
  }

  tags = {
    owner       = "platform-team"
    cost_center = "cc-101"
    environment = "dev"
  }
}`,
  },
  {
    id: "pass-b2s",
    label: "Compliant Dev VM (PASS)",
    badge: "PASS",
    hcl: `resource "azurerm_linux_virtual_machine" "api" {
  name     = "finops-dev-api"
  location = "eastus"
  size     = "Standard_B2s"

  tags = {
    owner       = "platform-team"
    cost_center = "cc-101"
    environment = "dev"
  }
}`,
  },
];

async function parseJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errBody = (await res.json()) as { detail?: string };
      if (errBody.detail) {
        detail = typeof errBody.detail === "string" ? errBody.detail : JSON.stringify(errBody.detail);
      }
    } catch {
      // Fallback to status text when error body is not JSON
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetch(`${API_BASE}/health`);
  return parseJson<HealthResponse>(res);
}

export async function fetchDashboardOverview(limit = 10): Promise<DashboardOverviewResponse> {
  const res = await fetch(`${API_BASE}/v1/dashboard/overview?limit=${limit}`);
  return parseJson<DashboardOverviewResponse>(res);
}

export async function estimateIaC(
  hclText: string,
  monthlyBudgetThresholdUsd: number,
): Promise<IaCEstimateReport> {
  const res = await fetch(`${API_BASE}/v1/iac/estimate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      hcl_text: hclText,
      monthly_budget_threshold_usd: monthlyBudgetThresholdUsd,
    }),
  });
  return parseJson<IaCEstimateReport>(res);
}

export async function remediateIaC(
  hclText: string,
  monthlyBudgetThresholdUsd: number,
): Promise<RemediationRunResult> {
  const res = await fetch(`${API_BASE}/v1/agent/remediate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      hcl_text: hclText,
      monthly_budget_threshold_usd: monthlyBudgetThresholdUsd,
    }),
  });
  return parseJson<RemediationRunResult>(res);
}

export async function runFocusDemo(): Promise<FocusSummary> {
  const res = await fetch(`${API_BASE}/v1/dashboard/focus-demo`, {
    method: "POST",
  });
  return parseJson<FocusSummary>(res);
}

export async function analyzeFocusParquet(file: File): Promise<FocusSummary> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${API_BASE}/v1/focus/analyze`, {
    method: "POST",
    body: form,
  });
  return parseJson<FocusSummary>(res);
}

export async function remediateFocus(focusSummary: FocusSummary): Promise<RemediationRunResult> {
  const res = await fetch(`${API_BASE}/v1/agent/remediate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ focus_summary: focusSummary }),
  });
  return parseJson<RemediationRunResult>(res);
}