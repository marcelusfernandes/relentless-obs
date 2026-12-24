import { useEffect, useState, type ReactNode } from "react";
import { Refresh01Icon } from "@hugeicons/core-free-icons";
import { Button } from "@/components/ui/button-clean";
import { EmptyState, Icon, Loading, Skeleton } from "@/components/ui/app-shell";
import { getDashboard, isUnauthorized, type Dashboard } from "./api.ts";
import { PageBar } from "./pages.tsx";
import { t } from "./strings.ts";

import { quality, type Reports, type ReportPR, type Run } from "./reports.ts";

const s = t.reports;
const fmt = new Intl.NumberFormat("en-US");
const date = new Intl.DateTimeFormat("en-GB", { day:"2-digit", month:"short", year:"numeric", timeZone:"America/Sao_Paulo" });
const time = new Intl.DateTimeFormat("en-GB", { hour:"2-digit", minute:"2-digit", timeZone:"America/Sao_Paulo" });
const stamp = (iso: string) => date.format(new Date(iso)) + " · " + time.format(new Date(iso)) + " BRT";
type Value = number | null;
const num = (n: Value) => n == null ? "—" : fmt.format(n);
const price = (n: Value, digits = 2) => n == null ? "—" : "$" + n.toFixed(digits);
const width = (n: Value, max: number) => (n && max ? n / max * 100 : 0) + "%";
const peak = (ns: Value[]) => ns.reduce<number>((a,b) => Math.max(a, b ?? 0), 0);

function Status({ state }: {state: string | null}) {
  return <span className="dr-state" data-kind={state}>{state ?? "—"}</span>;
}

function PR({ repo, n, children }: {repo: string; n: number; children?: ReactNode}) {
  return <a href={"https://github.com/" + repo + "/pull/" + n} target="_blank" rel="noopener noreferrer">#{n}{children}</a>;
}

function Grid({ title, headers, rows, empty = s.none }: {title: string; headers: string[]; rows: ReactNode[][]; empty?: string}) {
  return rows.length ? <div className="dr-scroll" role="region" aria-label={title} tabIndex={0}>
    <table aria-label={title}><thead><tr>{headers.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
      <tbody>{rows.map((cells,i) => <tr key={i}>{cells.map((v,j) => <td key={j}>{v}</td>)}</tr>)}</tbody>
    </table>
  </div> : <p>{empty}</p>;
}

function PullRequests({ repo, prs }: {repo: string; prs: ReportPR[]}) {
  const [state,set] = useState("all");
  const groups = (["all","open","merged","closed"] as const).map(k => ({
    k, total: k === "all" ? prs.length : prs.filter(p => p.state === k).length,
  }));
  const shown = state === "all" ? prs : prs.filter(p => p.state === state);
  return <section className="dr-box">
    <header><h2>{t.prs}</h2><div className="dr-filters">{groups.map(({k,total}) =>
      <button type="button" key={k} aria-pressed={state === k} onClick={() => set(k)}>{s[k]} <b>{total}</b></button>)}</div></header>
    <div className="dr-strip" aria-hidden="true">{groups.slice(1).map(({k,total}) =>
      <i key={k} data-kind={k} style={{width:width(total,prs.length)}} />)}</div>
    <Grid title={t.prs} headers={[t.pullRequest,t.state,t.issue,s.ci,t.ciRework,s.files,s.changes,s.created,s.merged]}
      empty={s.empty} rows={shown.map(p => [
        <PR repo={repo} n={p.number}><span className="dr-title" title={p.title ?? ""}>{p.title}</span></PR>,
        <Status state={p.state}/>, p.issue ? <a href={"#/issues/"+p.issue}>#{p.issue}</a> : "—", <Status state={p.ci}/>,
        num(p.rounds), num(p.files), <><span className="dr-plus">+{num(p.additions)}</span> <span className="dr-minus">−{num(p.deletions)}</span></>,
        p.created ? date.format(new Date(p.created)) : "—", p.merged ? date.format(new Date(p.merged)) : "—",
      ])} />
  </section>;
}

function Bar({ value, max, label }: {value: Value; max: number; label?: string}) {
  return <span className="dr-reading"><span className="dr-rail"><i style={{width:width(value,max)}} /></span>{label ?? num(value)}</span>;
}

function RunQuality({ rows }: {rows: Run[]}) {
  const q = quality(rows);
  const max = peak(q.caps.map(([,n]) => n));
  function ratio(name:string,[n,d]:number[]) {
    return <div key={name}>{name}<Bar value={n} max={d} label={n+" / "+d}/></div>;
  }
  return <div className="dr-pair">
    <section className="dr-box dr-list"><header><h2>{s.runQuality}</h2><span>{s.notRated} · {q.noPR}</span></header>
      {ratio(s.scope,q.scope)}{ratio(s.hygiene,q.hygiene)}{ratio(s.uncapped,q.uncapped)}
    </section>
    <section className="dr-box dr-list"><header><h2>{s.caps}</h2></header>
      {q.caps.length ? q.caps.map(([role,n]) => <div key={role}>{role}<Bar value={n} max={max}/></div>) : <p>{s.none}</p>}
    </section>
  </div>;
}

function IssuePlot({ rows, field }: {rows: Run[]; field: "cost" | "turns"}) {
  const money = field === "cost";
  const max = peak(rows.map(r => r[field]));
  const label = (v: Value) => money ? price(v,3) : num(v);
  return <section className="dr-box">
    <header><h2>{money ? s.costIssue : s.turnsIssue}</h2></header>
    {rows.length ? <div className="dr-plot" data-field={field}>{rows.map((r,i) => {
      const text = "#" + r.number + " · " + label(r[field]);
      return <a key={i} href={"#/issues/"+r.number} title={text} aria-label={text}>
        <i style={{height:width(r[field],max)}}/><small>#{r.number}</small><strong>{label(r[field])}</strong></a>;
    })}</div> : <p>{s.none}</p>}
  </section>;
}

function IssueResults({ repo, reports }: {repo:string; reports:Reports}) {
  const states = new Map(reports.pullRequests.map(p => [p.number,p.state]));
  return <section className="dr-box">
    <header><h2>{s.byIssue}</h2><span>{reports.byIssue.length} {t.runs.toLowerCase()}</span></header>
    <Grid title={s.byIssue} headers={[t.issue,s.resolved,s.cost,s.turns,s.cap,s.errors,t.ciRework,"PR",t.state,s.related,s.model]}
      rows={reports.byIssue.map(r => [
        <a href={"#/issues/"+r.number}>#{r.number}<span className="dr-title" title={r.title ?? ""}>{r.title}</span></a>,
        r.resolved == null ? "—" : r.resolved ? s.yes : s.no, price(r.cost), num(r.turns),
        r.capped == null ? "—" : r.capped ? r.roles?.join(", ") || s.yes : s.no, num(r.errors), num(r.rounds),
        r.pr ? <PR repo={repo} n={r.pr}/> : "—", <Status state={r.prState}/>,
        r.related.length ? r.related.map(n => <PR key={n} repo={repo} n={n}> ({states.get(n)}) </PR>) : "—", r.models || "—",
      ])}/>
  </section>;
}

function Usage({ tools, agents }: Reports) {
  const calls = peak(tools.map(x=>x.calls)), errors = peak(tools.map(x=>x.errors)), cost = peak(agents.map(x=>x.cost));
  return <>
    <div className="dr-pair dr-usage">
      <section className="dr-box"><header><h2>{s.tools}</h2></header>
        <Grid title={s.tools} headers={[s.tool,s.calls,s.errors]} rows={tools.map(x => [
          x.name, <Bar value={x.calls} max={calls}/>, <Bar value={x.errors} max={errors}/>,
        ])}/>
      </section>
      <section className="dr-box dr-list"><header><h2>{s.agentCost}</h2></header>
        {agents.length ? agents.map(a => <div key={a.role}>{a.role}<Bar value={a.cost} max={cost} label={price(a.cost,4)}/></div>) : <p>{s.none}</p>}
      </section>
    </div>
    <section className="dr-box"><header><h2>{s.agent}</h2></header>
      <Grid title={s.agent} headers={[s.role,s.agents,s.llm,s.toolCalls,t.toolErrors,s.cost,s.in,s.out]}
        rows={agents.map(a => [a.role,num(a.agents),num(a.llm),num(a.calls),num(a.errors),price(a.cost,4),num(a.input),num(a.output)])}/>
    </section>
  </>;
}

function Overview({ data:d, repo }: { data: Dashboard; repo: string }) {
  const r = d.reports, last = r?.lastIngest;
  const metrics = [[t.runs,num(d.runs)],[t.resolutionRate,d.resolutionRate == null ? "—" : num(d.resolutionRate)+"%"],
    [t.totalCost,price(d.totalCost)],[t.costPerResolution,price(d.costPerResolution)],
    [t.ciRework,num(d.ciRework)],[t.toolErrors,num(d.toolErrors)],[t.turnCap,num(d.turnCap)],[t.turns,num(d.turns)]];
  return <div className="rl-overview">
    <dl className="dr-metrics">{metrics.map(([name,v]) => <div key={name}><dt>{name}</dt><dd>{v}</dd></div>)}</dl>
    <div className="dr-counts">{t.issueCount} <b>{num(d.issues)}</b> · {t.prs} <b>{num(d.prs)}</b> · {t.scores} <b>{num(d.scores)}</b></div>
    {r ? <>
      <PullRequests repo={repo} prs={r.pullRequests}/>
      <RunQuality rows={r.byIssue}/>
      <div className="dr-pair"><IssuePlot rows={r.byIssue} field="cost"/><IssuePlot rows={r.byIssue} field="turns"/></div>
      <IssueResults reports={r} repo={repo}/>
      <Usage {...r}/>
      {last && <footer><b>{s.latest} · {stamp(last.at)}</b>
        <div>{num(last.runs)} runs · {num(last.prs)} PRs · {num(last.issues)} issues · {num(last.scores)} scores · {num(last.observations)} {s.obs}</div>
      </footer>}
    </> : <p>{s.pending}</p>}
  </div>;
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
          <div><h1>{t.dashboardTitle}</h1><span>{data?.reports?.lastIngest ? t.reports.last + " · " + stamp(data.reports.lastIngest.at) : t.allRuns}</span></div>
          <Button variant="secondary" size="sm" onClick={reload} loading={busy} icon={<Icon icon={Refresh01Icon} size={14} />}>{t.refresh}</Button>
        </header>
        {failed ? <EmptyState title={t.dashboardError} text={repo} action={<Button onClick={reload} size="sm">{t.retry}</Button>} /> :
          data ? <Overview data={data} repo={repo} /> :
          <Loading label={t.dashboard}><Skeleton width="100%" height={150} /></Loading>}
      </main>
    </div>
  );
}
