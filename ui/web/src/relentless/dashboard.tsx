import { useEffect, useState, type ReactNode } from "react";
import { Refresh01Icon } from "@hugeicons/core-free-icons";
import { Button } from "@/components/ui/button-clean";
import { EmptyState, Icon, Loading, Skeleton } from "@/components/ui/app-shell";
import { getDashboard, isUnauthorized, type Dashboard } from "./api.ts";
import { PageBar } from "./pages.tsx";
import { t } from "./strings.ts";

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const count = new Intl.NumberFormat("en-US");
const pct = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 1 });

function Metric({ label, value, unit }: { label: string; value: number | null; unit?: "usd" }) {
  const shown = value == null || !Number.isFinite(value) ? "—" :
    unit === "usd" ? usd.format(value) : count.format(value);
  return <div><dt>{label}</dt><dd>{shown}</dd></div>;
}

function Overview({ data }: { data: Dashboard }) {
  const rate = data.resolutionRate;
  return (
    <div className="rl-overview">
      <div className="rl-overview__result">
        <div>
          <h2>{t.resolutionRate}</h2>
          <strong>{rate == null ? "—" : pct.format(rate / 100)}</strong>
          {rate != null && <div className="rl-ms__bar" aria-hidden="true"><i style={{ width: Math.min(100, Math.max(0, rate)) + "%" }} /></div>}
        </div>
        <dl>
          <Metric label={t.runs} value={data.runs} />
          <Metric label={t.totalCost} value={data.totalCost} unit="usd" />
          <Metric label={t.costPerResolution} value={data.costPerResolution} unit="usd" />
        </dl>
      </div>
      <div className="rl-overview__details">
        <section>
          <h2>{t.activityMetrics}</h2>
          <dl>
            <Metric label={t.issueCount} value={data.issues} />
            <Metric label={t.prs} value={data.prs} />
            <Metric label={t.scores} value={data.scores} />
          </dl>
        </section>
        <section>
          <h2>{t.runMetrics}</h2>
          <dl>
            <Metric label={t.turns} value={data.turns} />
            <Metric label={t.ciRework} value={data.ciRework} />
            <Metric label={t.toolErrors} value={data.toolErrors} />
            <Metric label={t.turnCap} value={data.turnCap} />
          </dl>
        </section>
      </div>
    </div>
  );
}

type Props = { repo: string; account: ReactNode; onUnauthorized: () => void; lastIngest?: string | null };

export function DashboardPage({ repo, account, onUnauthorized, lastIngest }: Props) {
  const [data, setData] = useState<Dashboard | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(true);
  const [revision, setRevision] = useState(0);
  const reload = () => setRevision(n => n + 1);
  useEffect(() => {
    const request = new AbortController();
    setBusy(true);
    setFailed(false);
    getDashboard(request.signal).then(value => {
      if (!request.signal.aborted) setData(value);
    }).catch((err: unknown) => {
      if (request.signal.aborted) return;
      if (isUnauthorized(err)) onUnauthorized();
      else setFailed(true);
    }).finally(() => {
      if (!request.signal.aborted) setBusy(false);
    });
    return () => request.abort();
  }, [revision, lastIngest, onUnauthorized, repo]);
  return (
    <div className="rl-page">
      <PageBar repo={repo} title={t.dashboard}>{account}</PageBar>
      <main className="rl-dash" aria-busy={busy}>
        <header>
          <div><h1>{t.dashboardTitle}</h1><span>{t.allRuns}</span></div>
          <Button variant="secondary" size="sm" onClick={reload} loading={busy} icon={<Icon icon={Refresh01Icon} size={14} />}>{t.refresh}</Button>
        </header>
        {failed ? <EmptyState title={t.dashboardError} text={repo} action={<Button onClick={reload} size="sm">{t.retry}</Button>} /> :
          data ? <Overview data={data} /> :
          <Loading label={t.dashboard}><Skeleton width="100%" height={150} /></Loading>}
      </main>
    </div>
  );
}
