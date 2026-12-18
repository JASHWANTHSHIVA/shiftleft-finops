import { useState, type ChangeEvent } from "react";
import {
  AlertOctagon,
  BarChart3,
  Cpu,
  Sparkles,
  Upload,
  Zap,
} from "lucide-react";
import {
  analyzeFocusParquet,
  remediateFocus,
  runFocusDemo,
  type FocusSummary,
  type RemediationRunResult,
} from "../api";

interface FocusExplorerTabProps {
  onAuditUpdated: () => void;
}

export function FocusExplorerTab({ onAuditUpdated }: FocusExplorerTabProps) {
  const [summary, setSummary] = useState<FocusSummary | null>(null);
  const [remediation, setRemediation] = useState<RemediationRunResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [remediating, setRemediating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleRunDemo() {
    setError(null);
    setLoading(true);
    try {
      const data = await runFocusDemo();
      setSummary(data);
      setRemediation(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to run FOCUS 1.5 demo");
    } finally {
      setLoading(false);
    }
  }

  async function handleFileUpload(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setError(null);
    setLoading(true);
    try {
      const data = await analyzeFocusParquet(file);
      setSummary(data);
      setRemediation(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to analyze Parquet file");
    } finally {
      setLoading(false);
      e.target.value = "";
    }
  }

  async function handleAiAnalyze() {
    if (!summary) return;
    setError(null);
    setRemediating(true);
    try {
      const result = await remediateFocus(summary);
      setRemediation(result);
      onAuditUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to analyze FOCUS summary with agent");
    } finally {
      setRemediating(false);
    }
  }

  const maxServiceCost = Math.max(
    1,
    ...(summary?.top_services.map((s) => s.effective_cost) ?? [1]),
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">FOCUS 1.5 / 1.4 DuckDB Spend Explorer</h2>
          <p className="text-sm text-slate-400">
            Analyze Billed vs. Effective Cost, PrincipalId attribution, AI token efficiency, and rolling Z-score spend anomalies.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleRunDemo}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 text-sm font-medium text-white hover:bg-cyan-500 disabled:opacity-50"
          >
            <Zap className="h-4 w-4" />
            {loading ? "Analyzing in DuckDB..." : "Run Synthetic FOCUS 1.5 Demo"}
          </button>

          <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-sm font-medium text-slate-200 hover:border-cyan-500/50 hover:text-white">
            <Upload className="h-4 w-4" />
            <span>Upload .parquet</span>
            <input
              type="file"
              accept=".parquet"
              onChange={handleFileUpload}
              className="hidden"
            />
          </label>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      {summary ? (
        <div className="space-y-6">
          {/* Spend KPI Strip */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs uppercase tracking-wider text-slate-400">Effective Cost</p>
              <p className="mt-2 font-mono text-2xl font-bold text-white">
                ${summary.effective_cost.toFixed(2)}
              </p>
              <p className="mt-1 text-xs text-slate-400">
                Billed: ${summary.billed_cost.toFixed(2)} (Δ ${summary.cost_variance.toFixed(2)})
              </p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs uppercase tracking-wider text-slate-400">
                PrincipalId Attribution
              </p>
              <p className="mt-2 font-mono text-2xl font-bold text-cyan-300">
                {summary.principal_attribution_pct.toFixed(1)}%
              </p>
              <p className="mt-1 text-xs text-slate-400">{summary.row_count} FOCUS rows scanned</p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between text-xs uppercase tracking-wider text-slate-400">
                <span>AI Cache Hit Rate</span>
                <Cpu className="h-4 w-4 text-violet-400" />
              </div>
              <p className="mt-2 font-mono text-2xl font-bold text-white">
                {(summary.ai_metrics.prompt_cache_hit_rate * 100).toFixed(1)}%
              </p>
              <p className="mt-1 text-xs text-slate-400">
                I/O Ratio: {summary.ai_metrics.input_to_output_ratio.toFixed(1)}x · AI Cost $
                {summary.ai_metrics.ai_effective_cost.toFixed(2)}
              </p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between text-xs uppercase tracking-wider text-slate-400">
                <span>Detected Anomalies</span>
                <AlertOctagon className="h-4 w-4 text-rose-400" />
              </div>
              <p className="mt-2 font-mono text-2xl font-bold text-rose-300">
                {summary.anomalies.length}
              </p>
              <p className="mt-1 text-xs text-slate-400">Rolling Z-score outlier days</p>
            </div>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            {/* Top Services Bar Breakdown */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="mb-4 flex items-center gap-2">
                <BarChart3 className="h-4 w-4 text-cyan-400" />
                <h3 className="text-sm font-semibold text-white">Top Services by Effective Cost</h3>
              </div>
              <div className="space-y-3">
                {summary.top_services.map((svc) => {
                  const pct = Math.max(4, Math.round((svc.effective_cost / maxServiceCost) * 100));
                  return (
                    <div key={svc.service_name} className="space-y-1">
                      <div className="flex justify-between text-xs">
                        <span className="font-medium text-slate-200">{svc.service_name}</span>
                        <span className="font-mono text-white">
                          ${svc.effective_cost.toFixed(2)}
                        </span>
                      </div>
                      <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
                        <div
                          className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-violet-500"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>

            {/* Spend Anomalies */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="mb-4 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <AlertOctagon className="h-4 w-4 text-rose-400" />
                  <h3 className="text-sm font-semibold text-white">Z-Score Spend Anomalies</h3>
                </div>
                <button
                  type="button"
                  onClick={handleAiAnalyze}
                  disabled={remediating}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-500 disabled:opacity-50"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  {remediating ? "Diagnosing..." : "Diagnose with AI Agent"}
                </button>
              </div>

              {summary.anomalies.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-800 text-slate-400">
                      <tr>
                        <th className="pb-2 font-medium">Date</th>
                        <th className="pb-2 text-right font-medium">Actual</th>
                        <th className="pb-2 text-right font-medium">Baseline</th>
                        <th className="pb-2 text-right font-medium">Z-Score</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {summary.anomalies.map((a) => (
                        <tr key={a.usage_date} className="text-slate-200">
                          <td className="py-2.5 font-mono">{a.usage_date}</td>
                          <td className="py-2.5 text-right font-mono text-rose-300">
                            ${a.effective_cost.toFixed(2)}
                          </td>
                          <td className="py-2.5 text-right font-mono text-slate-400">
                            ${a.baseline_mean.toFixed(2)}
                          </td>
                          <td className="py-2.5 text-right font-mono font-bold text-amber-300">
                            {a.z_score.toFixed(2)}σ
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="py-8 text-center text-xs text-slate-500">
                  No anomalous spend days exceeded the rolling Z-score threshold.
                </p>
              )}
            </section>
          </div>

          {remediation && (
            <section className="space-y-3 rounded-xl border border-violet-500/30 bg-slate-900/80 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-white">AI Spend Anomaly Diagnosis</h3>
                <span className="font-mono text-xs text-violet-300">
                  {remediation.model_used} · {remediation.input_tokens.toLocaleString()} in /{" "}
                  {remediation.output_tokens.toLocaleString()} out
                </span>
              </div>
              <p className="text-sm text-slate-200">{remediation.plan.summary}</p>
              <pre className="whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-200">
                {remediation.plan.pr_markdown_comment}
              </pre>
            </section>
          )}
        </div>
      ) : (
        <div className="flex h-64 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-900/40 text-center">
          <BarChart3 className="h-8 w-8 text-slate-600" />
          <p className="mt-3 text-sm font-medium text-slate-300">
            No FOCUS dataset loaded yet
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Click &ldquo;Run Synthetic FOCUS 1.5 Demo&rdquo; to generate 15 days of billing telemetry with a Day-15 Azure OpenAI spike.
          </p>
        </div>
      )}
    </div>
  );
}