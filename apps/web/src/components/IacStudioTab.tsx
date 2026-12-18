import { useState } from "react";
import {
  Check,
  Copy,
  Play,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Wrench,
} from "lucide-react";
import {
  HCL_PRESETS,
  estimateIaC,
  remediateIaC,
  type IaCEstimateReport,
  type RemediationRunResult,
} from "../api";

interface IacStudioTabProps {
  onAuditUpdated: () => void;
}

export function IacStudioTab({ onAuditUpdated }: IacStudioTabProps) {
  const [hclText, setHclText] = useState(HCL_PRESETS[0].hcl);
  const [budgetThreshold, setBudgetThreshold] = useState("500");
  const [report, setReport] = useState<IaCEstimateReport | null>(null);
  const [remediation, setRemediation] = useState<RemediationRunResult | null>(null);
  const [estimating, setEstimating] = useState(false);
  const [remediating, setRemediating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copiedPatchIdx, setCopiedPatchIdx] = useState<number | null>(null);

  const parsedBudget = Math.max(1, Number(budgetThreshold) || 500);

  async function handleEstimate() {
    setError(null);
    setEstimating(true);
    try {
      const result = await estimateIaC(hclText, parsedBudget);
      setReport(result);
      setRemediation(null);
      onAuditUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to estimate IaC cost");
    } finally {
      setEstimating(false);
    }
  }

  async function handleRemediate() {
    setError(null);
    setRemediating(true);
    try {
      const result = await remediateIaC(hclText, parsedBudget);
      setRemediation(result);
      onAuditUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to run AI remediation agent");
    } finally {
      setRemediating(false);
    }
  }

  async function handleCopyPatch(patch: string, idx: number) {
    await navigator.clipboard.writeText(patch);
    setCopiedPatchIdx(idx);
    window.setTimeout(() => setCopiedPatchIdx(null), 1800);
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">Shift-Left IaC Cost &amp; Remediation Studio</h2>
          <p className="text-sm text-slate-400">
            Price Terraform HCL against the live Azure Retail Prices API, enforce FINOPS-001 to FINOPS-004, and generate tool-verified patches.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {HCL_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              onClick={() => {
                setHclText(preset.hcl);
                setReport(null);
                setRemediation(null);
                setError(null);
              }}
              className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:text-white"
            >
              {preset.label}
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Left: HCL Input */}
        <div className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center justify-between gap-3">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Terraform HCL Input
            </span>
            <label className="flex items-center gap-2 text-xs text-slate-400">
              <span>Monthly Cap ($):</span>
              <input
                type="number"
                min={1}
                value={budgetThreshold}
                onChange={(e) => setBudgetThreshold(e.target.value)}
                className="w-24 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white focus:border-cyan-500 focus:outline-none"
              />
            </label>
          </div>

          <textarea
            value={hclText}
            onChange={(e) => setHclText(e.target.value)}
            rows={15}
            spellCheck={false}
            className="w-full flex-1 rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-xs leading-relaxed text-cyan-100 focus:border-cyan-500 focus:outline-none"
          />

          <div className="mt-4 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={handleEstimate}
              disabled={estimating || remediating || !hclText.trim()}
              className="inline-flex items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 text-sm font-medium text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              <Play className="h-4 w-4" />
              {estimating ? "Pricing via Azure API..." : "Run Policy Gate"}
            </button>

            <button
              type="button"
              onClick={handleRemediate}
              disabled={remediating || estimating || !hclText.trim()}
              className="inline-flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 text-sm font-medium text-white hover:bg-violet-500 disabled:opacity-50"
            >
              <Sparkles className="h-4 w-4" />
              {remediating ? "Agent Verifying Patch..." : "Generate AI Remediation"}
            </button>
          </div>

          {error && (
            <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}
        </div>

        {/* Right: Deterministic Policy Report */}
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Deterministic Policy Gate Result
            </span>
            {report && (
              <span
                className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                  report.gate_status === "BLOCK"
                    ? "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                    : report.gate_status === "WARN"
                      ? "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                      : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                }`}
              >
                {report.gate_status === "PASS" ? (
                  <ShieldCheck className="h-3.5 w-3.5" />
                ) : (
                  <ShieldAlert className="h-3.5 w-3.5" />
                )}
                {report.gate_status}
              </span>
            )}
          </div>

          {report ? (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-3">
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <p className="text-[11px] text-slate-400">Resources</p>
                  <p className="mt-1 font-mono text-lg font-bold text-white">
                    {report.resource_count}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <p className="text-[11px] text-slate-400">Monthly Delta</p>
                  <p className="mt-1 font-mono text-lg font-bold text-cyan-300">
                    {report.total_monthly_delta_usd >= 0 ? "+" : ""}$
                    {report.total_monthly_delta_usd.toFixed(2)}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <p className="text-[11px] text-slate-400">Projected Total</p>
                  <p className="mt-1 font-mono text-lg font-bold text-white">
                    ${report.total_after_monthly_usd.toFixed(2)}
                  </p>
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-800 text-slate-400">
                    <tr>
                      <th className="pb-2 font-medium">Resource</th>
                      <th className="pb-2 font-medium">SKU</th>
                      <th className="pb-2 font-medium">Source</th>
                      <th className="pb-2 text-right font-medium">After ($/mo)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {report.resources.map((res) => (
                      <tr key={res.address} className="text-slate-300">
                        <td className="py-2 pr-2 font-mono text-[11px] text-white">{res.address}</td>
                        <td className="py-2 pr-2 font-mono text-[11px]">{res.sku ?? "—"}</td>
                        <td className="py-2 pr-2 text-slate-400">{res.pricing_source}</td>
                        <td className="py-2 text-right font-mono text-white">
                          ${res.after_monthly_usd.toFixed(2)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {report.violations.length > 0 ? (
                <div className="space-y-2">
                  <p className="text-xs font-semibold text-rose-300">Policy Violations</p>
                  {report.violations.map((v, idx) => (
                    <div
                      key={`${v.rule_id}-${idx}`}
                      className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-2.5 text-xs text-rose-100"
                    >
                      <span className="font-mono font-semibold">{v.rule_id}</span> ({v.severity}) on{" "}
                      <span className="font-mono">{v.resource_address}</span>: {v.message}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-200">
                  All FinOps policy rules (FINOPS-001 through FINOPS-004) passed.
                </div>
              )}
            </div>
          ) : (
            <div className="flex h-64 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
              Click &ldquo;Run Policy Gate&rdquo; to price resources and evaluate FinOps rules.
            </div>
          )}
        </div>
      </div>

      {/* AI Remediation Plan Output */}
      {remediation && (
        <section className="space-y-4 rounded-xl border border-violet-500/30 bg-slate-900/80 p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Wrench className="h-4 w-4 text-violet-400" />
              <h3 className="text-sm font-semibold text-white">Grounded AI Remediation Plan</h3>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
              <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-violet-300">
                {remediation.model_used}
              </span>
              <span>
                {remediation.requests} turns · {remediation.input_tokens.toLocaleString()} in /{" "}
                {remediation.output_tokens.toLocaleString()} out
              </span>
            </div>
          </div>

          <p className="text-sm text-slate-200">{remediation.plan.summary}</p>

          {remediation.plan.actions.length > 0 && (
            <div className="space-y-3">
              {remediation.plan.actions.map((action, idx) => (
                <div
                  key={`${action.resource_address}-${idx}`}
                  className="rounded-lg border border-slate-800 bg-slate-950/70 p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-xs">
                      <span className="rounded bg-violet-500/20 px-2 py-0.5 font-mono font-semibold text-violet-300">
                        {action.rule_id}
                      </span>{" "}
                      <span className="font-mono text-white">{action.resource_address}</span>
                      {action.recommended_sku && (
                        <span className="ml-2 text-cyan-300">
                          → {action.recommended_sku}
                        </span>
                      )}
                    </div>
                    <span className="font-mono text-sm font-bold text-emerald-400">
                      Save ${action.estimated_monthly_savings_usd.toFixed(2)}/mo
                    </span>
                  </div>

                  <p className="mt-2 text-xs leading-relaxed text-slate-300">
                    {action.recommendation}
                  </p>

                  {action.terraform_patch && (
                    <div className="mt-3">
                      <div className="mb-1 flex items-center justify-between">
                        <span className="text-[11px] font-medium text-slate-400">
                          Verified Terraform HCL Patch
                        </span>
                        <button
                          type="button"
                          onClick={() => handleCopyPatch(action.terraform_patch ?? "", idx)}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-cyan-500/50 hover:text-white"
                        >
                          {copiedPatchIdx === idx ? (
                            <>
                              <Check className="h-3 w-3 text-emerald-400" /> Copied
                            </>
                          ) : (
                            <>
                              <Copy className="h-3 w-3" /> Copy HCL
                            </>
                          )}
                        </button>
                      </div>
                      <pre className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-emerald-200">
                        {action.terraform_patch}
                      </pre>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {remediation.plan.grounded_tool_checks.length > 0 && (
            <div>
              <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                Grounded Tool Provenance ({remediation.plan.grounded_tool_checks.length} checks)
              </p>
              <div className="flex flex-wrap gap-1.5">
                {remediation.plan.grounded_tool_checks.map((check, idx) => (
                  <span
                    key={`${check}-${idx}`}
                    className="rounded border border-cyan-500/20 bg-cyan-500/10 px-2 py-0.5 font-mono text-[11px] text-cyan-200"
                  >
                    {check}
                  </span>
                ))}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}