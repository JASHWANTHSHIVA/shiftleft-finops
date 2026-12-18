import {
  Activity,
  Bot,
  Database,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import type { DashboardOverviewResponse } from "../api";

interface OverviewTabProps {
  overview: DashboardOverviewResponse | null;
  loading: boolean;
  onRefresh: () => void;
}

function gateBadgeClass(status: string): string {
  if (status === "BLOCK") {
    return "bg-rose-500/15 text-rose-300 border border-rose-500/30";
  }
  if (status === "WARN") {
    return "bg-amber-500/15 text-amber-300 border border-amber-500/30";
  }
  return "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30";
}

function riskBadgeClass(risk: string): string {
  if (risk === "CRITICAL" || risk === "HIGH") {
    return "bg-rose-500/15 text-rose-300 border border-rose-500/30";
  }
  if (risk === "MEDIUM") {
    return "bg-amber-500/15 text-amber-300 border border-amber-500/30";
  }
  return "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30";
}

function formatTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function OverviewTab({ overview, loading, onRefresh }: OverviewTabProps) {
  const kpis = overview?.kpis;
  const totalTokens = (kpis?.total_input_tokens ?? 0) + (kpis?.total_output_tokens ?? 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">FinOps Audit &amp; Token Ledger</h2>
          <p className="text-sm text-slate-400">
            Live telemetry aggregated from MongoDB (IaC policy runs, Pydantic AI token usage, and SQS ingest jobs).
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          disabled={loading}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-sm font-medium text-slate-200 hover:border-cyan-500/50 hover:text-white disabled:opacity-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {/* KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>IaC Gate Runs</span>
            <Activity className="h-4 w-4 text-cyan-400" />
          </div>
          <p className="mt-2 text-2xl font-bold text-white">{kpis?.total_estimates ?? 0}</p>
          <p className="mt-1 text-xs text-slate-400">
            <span className="text-rose-400">{kpis?.blocked_estimates ?? 0} blocked</span>
            {" · "}
            <span className="text-amber-400">{kpis?.warn_estimates ?? 0} warn</span>
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>AI Remediation Runs</span>
            <Bot className="h-4 w-4 text-violet-400" />
          </div>
          <p className="mt-2 text-2xl font-bold text-white">{kpis?.total_remediation_runs ?? 0}</p>
          <p className="mt-1 text-xs text-slate-400">Grounded via Azure API &amp; HCL2 tools</p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>Agent Token Ledger</span>
            <Sparkles className="h-4 w-4 text-emerald-400" />
          </div>
          <p className="mt-2 text-2xl font-bold text-white">{totalTokens.toLocaleString()}</p>
          <p className="mt-1 text-xs text-slate-400">
            {(kpis?.total_input_tokens ?? 0).toLocaleString()} in ·{" "}
            {(kpis?.total_output_tokens ?? 0).toLocaleString()} out
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-slate-400">
            <span>FOCUS Ingest Jobs</span>
            <Database className="h-4 w-4 text-sky-400" />
          </div>
          <p className="mt-2 text-2xl font-bold text-white">
            {(kpis?.completed_ingest_jobs ?? 0) + (kpis?.failed_ingest_jobs ?? 0)}
          </p>
          <p className="mt-1 text-xs text-slate-400">
            <span className="text-emerald-400">{kpis?.completed_ingest_jobs ?? 0} ok</span>
            {" · "}
            <span className="text-rose-400">{kpis?.failed_ingest_jobs ?? 0} DLQ</span>
          </p>
        </div>
      </div>

      {/* Recent Estimates & AI Runs */}
      <div className="grid gap-6 lg:grid-cols-2">
        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-cyan-400" />
            <h3 className="text-sm font-semibold text-white">Recent IaC Gate Evaluations</h3>
          </div>
          {overview && overview.recent_estimates.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 text-slate-400">
                  <tr>
                    <th className="pb-2 font-medium">Gate</th>
                    <th className="pb-2 font-medium">Monthly Delta</th>
                    <th className="pb-2 font-medium">Resources</th>
                    <th className="pb-2 font-medium">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {overview.recent_estimates.map((est, idx) => (
                    <tr key={`${est.created_at}-${idx}`} className="text-slate-300">
                      <td className="py-2.5 pr-3">
                        <span
                          className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${gateBadgeClass(est.gate_status)}`}
                        >
                          {est.gate_status}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-white">
                        {est.total_monthly_delta_usd >= 0 ? "+" : ""}$
                        {est.total_monthly_delta_usd.toFixed(2)}/mo
                      </td>
                      <td className="py-2.5 pr-3">
                        {est.resource_count} ({est.violation_count} issues)
                      </td>
                      <td className="py-2.5 text-slate-400">{formatTime(est.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="py-8 text-center text-xs text-slate-500">
              No IaC estimates recorded yet. Run a policy check in the IaC Studio tab.
            </p>
          )}
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center gap-2">
            <Bot className="h-4 w-4 text-violet-400" />
            <h3 className="text-sm font-semibold text-white">Recent AI Remediation Audits</h3>
          </div>
          {overview && overview.recent_remediation_runs.length > 0 ? (
            <div className="space-y-3">
              {overview.recent_remediation_runs.map((run, idx) => (
                <div
                  key={`${run.created_at}-${idx}`}
                  className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span
                        className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${riskBadgeClass(run.risk_level)}`}
                      >
                        {run.risk_level}
                      </span>
                      <span className="font-mono text-slate-200">{run.model_used}</span>
                    </div>
                    <span className="text-slate-400">{formatTime(run.created_at)}</span>
                  </div>
                  <p className="mt-1.5 text-slate-400">
                    {run.requests} turns · {run.input_tokens.toLocaleString()} in /{" "}
                    {run.output_tokens.toLocaleString()} out · {run.action_count} actions
                  </p>
                  {run.grounded_tool_checks.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {run.grounded_tool_checks.slice(0, 4).map((check, cIdx) => (
                        <span
                          key={`${check}-${cIdx}`}
                          className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300"
                        >
                          {check}
                        </span>
                      ))}
                      {run.grounded_tool_checks.length > 4 && (
                        <span className="text-[10px] text-slate-500">
                          +{run.grounded_tool_checks.length - 4} more
                        </span>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <p className="py-8 text-center text-xs text-slate-500">
              No agent runs recorded yet. Trigger AI remediation from IaC Studio or FOCUS Explorer.
            </p>
          )}
        </section>
      </div>
    </div>
  );
}