import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Code2,
  LayoutDashboard,
  ShieldCheck,
} from "lucide-react";
import {
  fetchDashboardOverview,
  fetchHealth,
  type DashboardOverviewResponse,
  type HealthResponse,
} from "./api";
import { FocusExplorerTab } from "./components/FocusExplorerTab";
import { IacStudioTab } from "./components/IacStudioTab";
import { OverviewTab } from "./components/OverviewTab";

type ActiveTab = "overview" | "iac" | "focus";

export default function App() {
  const [activeTab, setActiveTab] = useState<ActiveTab>("overview");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [overview, setOverview] = useState<DashboardOverviewResponse | null>(null);
  const [loadingOverview, setLoadingOverview] = useState(true);
  const [apiOffline, setApiOffline] = useState(false);

  const loadOverview = useCallback(async () => {
    setLoadingOverview(true);
    try {
      const [h, ov] = await Promise.all([fetchHealth(), fetchDashboardOverview(10)]);
      setHealth(h);
      setOverview(ov);
      setApiOffline(false);
    } catch {
      setApiOffline(true);
    } finally {
      setLoadingOverview(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function fetchInitial() {
      try {
        const [h, ov] = await Promise.all([fetchHealth(), fetchDashboardOverview(10)]);
        if (!cancelled) {
          setHealth(h);
          setOverview(ov);
          setApiOffline(false);
        }
      } catch {
        if (!cancelled) {
          setApiOffline(true);
        }
      } finally {
        if (!cancelled) {
          setLoadingOverview(false);
        }
      }
    }

    void fetchInitial();
    return () => {
      cancelled = true;
    };
  }, []);

  const tabs: Array<{ id: ActiveTab; label: string; icon: typeof LayoutDashboard }> = [
    { id: "overview", label: "Overview & Ledger", icon: LayoutDashboard },
    { id: "iac", label: "Shift-Left IaC Studio", icon: Code2 },
    { id: "focus", label: "FOCUS 1.5 Explorer", icon: BarChart3 },
  ];

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-10 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-3.5 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-cyan-500 to-violet-600 text-white shadow-lg shadow-cyan-500/20">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-sm font-bold tracking-tight text-white sm:text-base">
                Shift-Left Cloud &amp; AI FinOps
              </h1>
              <p className="text-[11px] text-slate-400">
                FOCUS 1.5 DuckDB · Azure Pricing Gate · Pydantic AI V2
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            {apiOffline ? (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-500/30 bg-rose-500/10 px-3 py-1 font-medium text-rose-300">
                <Activity className="h-3.5 w-3.5" />
                API Waking (~50s free-tier cold start)
              </span>
            ) : health ? (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 font-mono text-[11px] text-emerald-300">
                <span className="h-2 w-2 rounded-full bg-emerald-400" />
                MongoDB {health.mongo} · DuckDB {health.duckdb}
              </span>
            ) : (
              <span className="text-slate-400">Connecting to API...</span>
            )}
          </div>
        </div>

        <nav className="mx-auto flex max-w-7xl gap-1 px-4 sm:px-6">
          {tabs.map((tab) => {
            const Icon = tab.icon;
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-xs font-semibold transition sm:text-sm ${
                  isActive
                    ? "border-cyan-400 text-cyan-300"
                    : "border-transparent text-slate-400 hover:border-slate-700 hover:text-slate-200"
                }`}
              >
                <Icon className="h-4 w-4" />
                {tab.label}
              </button>
            );
          })}
        </nav>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {activeTab === "overview" && (
          <OverviewTab
            overview={overview}
            loading={loadingOverview}
            onRefresh={() => void loadOverview()}
          />
        )}
        {activeTab === "iac" && (
          <IacStudioTab onAuditUpdated={() => void loadOverview()} />
        )}
        {activeTab === "focus" && (
          <FocusExplorerTab onAuditUpdated={() => void loadOverview()} />
        )}
      </main>
    </div>
  );
}
