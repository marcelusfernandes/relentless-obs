type Amount = number | null;
export type ReportPR = {
  number: number; title: string | null; issue: Amount; state: string | null; ci: string | null;
  rounds: Amount; files: Amount; additions: Amount; deletions: Amount; created: string | null; merged: string | null;
};
export type Run = {
  number: number; title: string | null; resolved: boolean | null; cost: Amount; turns: Amount;
  capped: boolean | null; roles: string[] | null; errors: Amount; rounds: Amount; pr: Amount;
  prState: string | null; related: number[]; models: string | null; scope: boolean | null; hygiene: boolean | null;
};
export type Reports = {
  pullRequests: ReportPR[];
  byIssue: Run[];
  tools: { name: string; calls: Amount; errors: Amount }[];
  agents: { role: string; agents: Amount; llm: Amount; calls: Amount; errors: Amount; cost: Amount; input: Amount; output: Amount }[];
  lastIngest: { at: string; runs: number; prs: number; issues: number; scores: number; observations: number } | null;
};

export function quality(rows: Pick<Run, "scope" | "hygiene" | "capped" | "roles">[]) {
  const caps = new Map<string, number>();
  for (const row of rows) {
    if (row.capped) for (const role of row.roles?.length ? row.roles : ["unknown"]) {
      caps.set(role, (caps.get(role) ?? 0) + 1);
    }
  }
  return {
    scope: [rows.filter(r => r.scope).length, rows.filter(r => r.scope != null).length],
    hygiene: [rows.filter(r => r.hygiene).length, rows.filter(r => r.hygiene != null).length],
    uncapped: [rows.filter(r => r.capped === false).length, rows.length],
    noPR: rows.filter(r => r.scope == null).length,
    caps: [...caps].sort((a,b) => b[1] - a[1]),
  };
}
