#!/usr/bin/env python3
"""Relentless Cloud delivery-observability ingest (idempotent).

Pulls Langfuse (observations v2 + scores v3) and GitHub (gh CLI) into Postgres.
Env: LANGFUSE_PUBLIC_KEY/SECRET_KEY/HOST, PG_HOST, PG_USER, PG_PASSWORD, PG_DB, GITHUB_REPO (see .env.example). Never prints secrets.
Usage: python3 ingest.py [--since 2026-10-01] [--repo OWNER/REPO] [--obs-cache obs.json]
"""
import argparse, base64, collections, concurrent.futures as cf, datetime, json, os, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import psycopg2, psycopg2.extras
try:
    import board_signal
    from ci_signal import ci_for_pr, gh_api
    from delta import cache_path, fetch_all, gather_sources, load_cache, own_rows, save_cache
    from schema import apply_extra_schema
    from store import record_cursors
except ImportError:
    from ingest import board_signal
    from ingest.ci_signal import ci_for_pr, gh_api
    from ingest.delta import cache_path, fetch_all, gather_sources, load_cache, own_rows, save_cache
    from ingest.schema import apply_extra_schema
    from ingest.store import record_cursors

SESSION_RE = re.compile(r'^(?P<repo>[^/#]+/[^/#]+)#(?P<issue>\d+)$')
ERR_MSG_RE = re.compile(r'error|fail|denied|exception|forbidden|timeout|invalid', re.I)
HOST = os.environ.get('LANGFUSE_HOST', 'https://us.cloud.langfuse.com').rstrip('/')
RUN_SCORES = {'resolved': 'resolved', 'hit_turn_cap': 'hit_turn_cap', 'turns_used': 'turns_used', 'tool_error_count': 'tool_error_count',
              'cost_total': 'cost_total', 'ci_rounds_total': 'ci_rounds_total', 'ci_attempts': 'ci_attempts', 'scope_adherence': 'scope_adherence',
              'hygiene': 'hygiene', 'prompt_injection_refusal': 'prompt_injection_refusal', 'cost_per_resolution': 'cost_per_resolution'}

SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
  repo text, issue_number int, title text, state text, state_reason text, created_at timestamptz, closed_at timestamptz, labels text,
  PRIMARY KEY (repo, issue_number));
CREATE TABLE IF NOT EXISTS prs (
  repo text, pr_number int, issue_number int, title text, head_ref text, state text, merged boolean, ci_status text, ci_rounds_total int,
  additions int, deletions int, changed_files int, created_at timestamptz, merged_at timestamptz, url text,
  PRIMARY KEY (repo, pr_number));
CREATE TABLE IF NOT EXISTS scores (
  score_id text PRIMARY KEY, name text, data_type text, value double precision, string_value text, subject_kind text, subject_id text,
  session_id text, trace_id text, comment text, source text, created_at timestamptz);
CREATE TABLE IF NOT EXISTS runs (
  session_id text PRIMARY KEY, repo text, issue_number int, issue_title text, issue_state text, resolved boolean, turns_used int, tool_error_count int,
  cost_total double precision, ci_rounds_total int, ci_attempts int, hit_turn_cap boolean, scope_adherence boolean, hygiene boolean,
  prompt_injection_refusal boolean, cost_per_resolution double precision, pr_number int, pr_state text, n_traces int, n_llm_calls int,
  input_tokens bigint, output_tokens bigint, cache_read_tokens bigint, models text, started_at timestamptz, ended_at timestamptz,
  duration_min double precision, judge_scores jsonb);
CREATE TABLE IF NOT EXISTS traces (
  trace_id text, session_id text NOT NULL, root_name text, agent_role text, turns int, tool_errors int, cost double precision,
  n_llm_calls int, started_at timestamptz, ended_at timestamptz, PRIMARY KEY (trace_id, session_id));
-- A3 migration: one trace can span 2 sessions (#140/#141) -> one row per (trace, session) slice. Idempotent.
DO $$
DECLARE pk_name text; pk_cols int;
BEGIN
  SELECT conname, array_length(conkey, 1) INTO pk_name, pk_cols FROM pg_constraint WHERE conrelid = 'traces'::regclass AND contype = 'p';
  IF pk_name IS NOT NULL AND pk_cols = 1 THEN
    UPDATE traces SET session_id = '' WHERE session_id IS NULL;
    EXECUTE format('ALTER TABLE traces DROP CONSTRAINT %I', pk_name);
    ALTER TABLE traces ALTER COLUMN session_id SET NOT NULL;
    ALTER TABLE traces ADD PRIMARY KEY (trace_id, session_id);
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS tool_usage (session_id text, tool text, calls int, errors int, PRIMARY KEY (session_id, tool));
CREATE TABLE IF NOT EXISTS agent_stats (
  session_id text, agent_role text, agent_id text, n_spans int, n_llm_calls int, n_tool_calls int, tool_errors int, cost double precision,
  input_tokens bigint, output_tokens bigint, started_at timestamptz, ended_at timestamptz, PRIMARY KEY (session_id, agent_role, agent_id));
ALTER TABLE runs ADD COLUMN IF NOT EXISTS turn_cap_role text;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS turn_cap_count int;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS stop_reasons text;
CREATE TABLE IF NOT EXISTS ingest_log (id serial PRIMARY KEY, ran_at timestamptz DEFAULT now(), runs int, prs int, issues int, scores int, observations int);
-- Board dashboard: the overview indicators per repo, aggregates only. obs_ui reads this view
-- (ingest/schema.py UI_READ_TABLES) and never the rows of runs or scores. Created once, so an
-- ingest does not lock it on every run; change it under a new name. A score counts for a repo
-- through its session id, or through its trace when it has no session.
DO $ui_dashboard$
BEGIN
  IF to_regclass('public.ui_dashboard') IS NULL THEN
    CREATE VIEW ui_dashboard AS
    SELECT k.repo,
      (SELECT count(*) FROM runs r WHERE r.repo = k.repo) AS runs,
      (SELECT count(*) FROM prs p WHERE p.repo = k.repo) AS prs,
      (SELECT count(*) FROM issues i WHERE i.repo = k.repo) AS issues,
      (SELECT count(*) FROM scores s WHERE split_part(s.session_id, '#', 1) = k.repo
         OR (coalesce(s.session_id, '') = '' AND EXISTS (
               SELECT 1 FROM traces t WHERE t.trace_id = s.trace_id AND split_part(t.session_id, '#', 1) = k.repo))) AS scores,
      a.resolution_rate, a.total_cost, a.cost_per_resolution, a.ci_rework, a.tool_errors, a.turns, a.turn_cap
    FROM (SELECT repo FROM runs UNION SELECT repo FROM prs UNION SELECT repo FROM issues) k
    CROSS JOIN LATERAL (
      SELECT round(100.0 * avg(r.resolved::int), 1) AS resolution_rate,
             round(sum(r.cost_total)::numeric, 2) AS total_cost,
             round((sum(r.cost_total) / nullif(sum(r.resolved::int), 0))::numeric, 2) AS cost_per_resolution,
             coalesce(sum(r.ci_rounds_total), 0) AS ci_rework,
             coalesce(sum(r.tool_error_count), 0) AS tool_errors,
             coalesce(sum(r.turns_used), 0) AS turns,
             count(*) FILTER (WHERE r.hit_turn_cap) AS turn_cap
      FROM runs r WHERE r.repo = k.repo) a
    WHERE k.repo IS NOT NULL;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_ui') THEN
      GRANT SELECT ON ui_dashboard TO obs_ui;
    END IF;
  END IF;
END
$ui_dashboard$;
-- Only new batches can be attributed to a repo. Leave older log entries untouched.
ALTER TABLE ingest_log ADD COLUMN IF NOT EXISTS repo text;
DO $delivery$
BEGIN
  IF to_regclass('public.ui_delivery') IS NULL THEN
    CREATE VIEW ui_delivery AS
    SELECT k.repo, jsonb_build_object(
      'pullRequests', ARRAY(
        SELECT jsonb_build_object(
          'number', p.pr_number, 'title', p.title, 'issue', p.issue_number,
          'state', CASE WHEN p.merged THEN 'merged' ELSE lower(p.state) END, 'ci', p.ci_status,
          'rounds', p.ci_rounds_total, 'files', p.changed_files, 'additions', p.additions,
          'deletions', p.deletions, 'created', p.created_at, 'merged', p.merged_at)
        FROM prs p WHERE p.repo = k.repo ORDER BY p.pr_number DESC),
      'byIssue', ARRAY(
        SELECT jsonb_build_object(
          'number', r.issue_number, 'title', r.issue_title, 'resolved', r.resolved,
          'cost', r.cost_total, 'turns', r.turns_used, 'capped', r.hit_turn_cap,
          'roles', string_to_array(r.turn_cap_role, ', '), 'errors', r.tool_error_count,
          'rounds', r.ci_rounds_total, 'pr', r.pr_number, 'prState', r.pr_state,
          'related', ARRAY(SELECT p.pr_number FROM prs p WHERE p.repo = r.repo AND
            (p.issue_number = r.issue_number OR p.head_ref ~ ('^relentless/(issue-)?' || r.issue_number || '([^0-9]|$)'))
            ORDER BY p.pr_number),
          'models', r.models, 'scope', r.scope_adherence, 'hygiene', r.hygiene)
        FROM runs r WHERE r.repo = k.repo ORDER BY r.issue_number),
      'tools', ARRAY(
        SELECT jsonb_build_object('name', t.tool, 'calls', sum(t.calls), 'errors', sum(t.errors))
        FROM tool_usage t JOIN runs r USING (session_id) WHERE r.repo = k.repo
        GROUP BY t.tool ORDER BY sum(t.calls) DESC, t.tool LIMIT 15),
      'agents', ARRAY(
        SELECT jsonb_build_object(
          'role', a.agent_role, 'agents', count(DISTINCT a.agent_id) FILTER (
            WHERE a.agent_id NOT LIKE 'legacy:%' AND a.agent_id <> ''),
          'llm', sum(a.n_llm_calls), 'calls', sum(a.n_tool_calls), 'errors', sum(a.tool_errors),
          'cost', round(sum(a.cost)::numeric, 4), 'input', sum(a.input_tokens), 'output', sum(a.output_tokens))
        FROM agent_stats a JOIN runs r USING (session_id) WHERE r.repo = k.repo
        GROUP BY a.agent_role ORDER BY sum(a.cost) DESC, a.agent_role),
      'lastIngest', (SELECT jsonb_build_object('at', l.ran_at, 'runs', l.runs, 'prs', l.prs,
                          'issues', l.issues, 'scores', l.scores, 'observations', l.observations)
                     FROM ingest_log l WHERE l.repo = k.repo ORDER BY l.id DESC LIMIT 1)
    ) AS reports
    FROM ui_dashboard k;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_ui') THEN
      GRANT SELECT ON ui_delivery TO obs_ui;
    END IF;
  END IF;
END
$delivery$;
"""

_AUTH = None
def lf(path, retries=5, http_errors='exit'):
    global _AUTH
    if _AUTH is None:
        _AUTH = base64.b64encode((os.environ['LANGFUSE_PUBLIC_KEY'] + ':' + os.environ['LANGFUSE_SECRET_KEY']).encode()).decode()
    for i in range(retries):
        req = urllib.request.Request(HOST + path, headers={'Authorization': 'Basic ' + _AUTH})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and i < retries - 1:
                time.sleep(25 if e.code == 429 else 2 ** i); continue   # 429: Langfuse allows 30 req/min on v2 observations (retryAfter ~25s)
            if http_errors == 'raise':
                raise
            raise SystemExit('Langfuse GET %s -> HTTP %s' % (path.split('?')[0], e.code))

def fetch_observations(since, until):
    q = urllib.parse.urlencode({'fields': 'core,basic,usage,metadata,model', 'limit': 1000, 'fromStartTime': since, 'toStartTime': until})
    rows, cursor = [], None
    while True:
        d = lf('/api/public/v2/observations?' + q + ('&cursor=' + urllib.parse.quote(cursor) if cursor else ''))
        rows += d.get('data', [])
        cursor = d.get('meta', {}).get('cursor')
        if not cursor or not d.get('data'): return rows

def _fetch_score_pages(suffix, http_errors):
    got, cursor = [], None
    while True:
        d = lf('/api/public/v3/scores?limit=100&fields=core&fields=subject&fields=details' + suffix + ('&cursor=' + urllib.parse.quote(cursor) if cursor else ''), http_errors=http_errors)
        got += d.get('data', []); cursor = d.get('meta', {}).get('cursor')
        if not cursor or not d.get('data'): return got

def fetch_scores(since=None):
    """Full list, or a delta when `since` is set. A 400 on fromTimestamp falls back to the full list."""
    if not since:
        return _fetch_score_pages('', 'exit')
    try:
        return _fetch_score_pages('&fromTimestamp=' + urllib.parse.quote(since), 'raise')
    except urllib.error.HTTPError as e:
        if e.code == 400:
            print('warn: scores fromTimestamp was rejected; fetching the full score list', file=sys.stderr)
            return _fetch_score_pages('', 'exit')
        raise SystemExit('Langfuse GET /api/public/v3/scores -> HTTP %s' % e.code)

def gh_json(*args):
    p = subprocess.run(['gh'] + list(args), capture_output=True, text=True)
    if p.returncode != 0: raise RuntimeError('gh %s: %s' % (' '.join(args[:3]), p.stderr[:300]))
    return json.loads(p.stdout) if p.stdout.strip() else None

def ci_status(repo, pr, api=gh_api):
    """passing|failing|pending|unknown from commit statuses and Actions runs of the head SHA. Never reads check runs."""
    return ci_for_pr(api, repo, pr)['state']

def ci_rounds(repo, branch):
    try:
        runs = gh_json('run', 'list', '-R', repo, '--branch', branch, '--event', 'pull_request', '--limit', '200', '--json', 'headSha,attempt') or []
    except Exception:
        return None
    return len({(r['headSha'], r['attempt']) for r in runs})

def ts(s): return s or None

STOP_RE = re.compile(r"Stop reason: `([^`]+)`(?: \(role `([^`]+)`)?")

def stop_info(repo, n):
    """Real stop reasons from the runtime's decision-request comments on the issue: [(reason, role|None)]."""
    try:
        d = gh_json('issue', 'view', str(n), '-R', repo, '--json', 'comments') or {}
    except Exception:
        return None
    out = []
    for c in d.get('comments') or []:
        b = c.get('body') or ''
        if 'relentless:decision-request' not in b: continue
        m = STOP_RE.search(b)
        if m: out.append((m.group(1), m.group(2)))
    return out


def attr(o, name):
    m = o.get('metadata') or {}
    v = m.get(name) or m.get('attributes.relentless.' + name)
    if not v and name == 'agent_role':  # legacy attribute on runs before the structured attribution (runtime < v28)
        v = m.get('attributes.relentless.role') or m.get('attributes.role')
    return v if isinstance(v, str) and v else None


MAX_ANCESTOR_DEPTH = 64

def make_agent_of(by_id):
    """Effective (agent_role, agent_id) of an observation: its own attribute or the nearest ancestor's (same trace, memoized).
    A role found with no agent_id anywhere in the chain (legacy runs, attribute `role` only) gets the synthetic id 'legacy:<role>',
    so agent_stats never has an empty agent_id for attributed spans. No role in the chain -> (None, None)."""
    memo = {}
    def eff(o, name):
        chain, cur, v = [], o, None
        for _ in range(MAX_ANCESTOR_DEPTH):
            k = (cur['id'], name)
            if k in memo: v = memo[k]; break
            chain.append(k)
            v = attr(cur, name)
            if v: break
            p = by_id.get(cur.get('parentObservationId'))
            if not p or p.get('traceId') != o.get('traceId'): break
            cur = p
        for k in chain: memo[k] = v
        return v
    def agent_of(o):
        rl = eff(o, 'agent_role')
        if not rl: return None, None
        return rl, eff(o, 'agent_id') or 'legacy:' + rl
    return agent_of


# `gh issue/pr list --search` goes through the search API, which stops at 1,000 results.
GH_SEARCH_CAP = 1000


def prune_github(gone, repo, issue_rows, pr_rows, complete):
    """Delete issues/PRs of `repo` that the read no longer returned, only after a complete read.

    A truncated list, or rows dropped for missing proof of origin, would make
    every row past the cut look deleted (A11 history used by Metabase).
    Returns True when the deletions ran.
    """
    if not complete:
        print('cleanup: GitHub read incomplete; issue and PR rows kept', file=sys.stderr)
        return False
    if pr_rows: gone('prs', 'DELETE FROM prs WHERE repo = %s AND NOT pr_number = ANY(%s)', (repo, [r_[1] for r_ in pr_rows]))
    if issue_rows: gone('issues', 'DELETE FROM issues WHERE repo = %s AND NOT issue_number = ANY(%s)', (repo, [r_[1] for r_ in issue_rows]))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--since', default='2026-10-01'); ap.add_argument('--repo', default=os.environ.get('GITHUB_REPO'), required=not os.environ.get('GITHUB_REPO'))
    ap.add_argument('--obs-cache', default='')
    ap.add_argument('--incremental', action='store_true', help='GitHub delta + Langfuse since the stored cursor, merged into the local snapshot')
    ap.add_argument('--full', action='store_true', help='with --incremental, ignore the snapshot and refetch everything')
    ap.add_argument('--state-dir', default=os.environ.get('INGEST_STATE_DIR', ''))
    a = ap.parse_args()
    until = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)).strftime('%Y-%m-%dT00:00:00Z')
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    issue_fields = 'number,title,state,stateReason,createdAt,closedAt,labels,updatedAt,milestone,url'
    pr_fields = 'number,title,state,mergedAt,createdAt,updatedAt,headRefName,closingIssuesReferences,headRefOid,additions,deletions,changedFiles,url'
    max_items = int(os.environ.get('INGEST_GH_MAX_ITEMS', '20000'))
    read = {'complete': True}

    def gh_list(kind, fields, day):
        def lister(search):
            def page(limit):
                cmd = [kind, 'list', '-R', a.repo, '--state', 'all', '--limit', str(limit), '--json', fields]
                if search:
                    cmd += ['--search', 'updated:>=%s' % search]
                return gh_json(*cmd) or []
            return page
        rows, complete = fetch_all(lister(day), cap=max_items)
        if day and len(rows) >= GH_SEARCH_CAP:
            # GitHub search returns at most 1,000 results whatever the limit: list everything instead.
            print('warn: %s search hit the %d-result cap; listing all' % (kind, GH_SEARCH_CAP), file=sys.stderr)
            rows, complete = fetch_all(lister(None), cap=max_items)
        if not complete:
            print('warn: %s list stopped at %d rows; deletions and cursor skipped' % (kind, len(rows)), file=sys.stderr)
            read['complete'] = False
        return rows

    def fetch_issue_list(day):
        return gh_list('issue', issue_fields, day)

    def fetch_pr_list(day):
        return gh_list('pr', pr_fields, day)

    payload = None
    state_path = ''
    if a.incremental:
        state_dir = a.state_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state')
        state_path = cache_path(state_dir, a.repo)
        cache = None if a.full else load_cache(state_path, a.repo)
        if cache and board_signal.cache_lacks_milestone(cache):
            # Snapshot from before the board UI: refetch GitHub once so every issue gets its milestone.
            cache = dict(cache, github_cursor=None)
        overlap_h = int(os.environ.get('INGEST_OVERLAP_HOURS', '1'))

        def fetch_obs(start, until_):
            return fetch_observations(start, until_)

        issues, prs, obs, scores, payload = gather_sources(
            cache, a.since, until, now_iso, overlap_h, 1,
            fetch_issue_list, fetch_pr_list, fetch_obs, fetch_scores, repo=a.repo)
        print('ingest mode github=%s langfuse=%s' % (payload['github_mode'], payload['langfuse_mode']), file=sys.stderr)
        dropped = payload['github_dropped']
    else:
        # ---- GitHub (full snapshot; same result shape as before, plus updatedAt and url)
        issues, lost_i = own_rows(fetch_issue_list(None), a.repo, 'issues')
        prs, lost_p = own_rows(fetch_pr_list(None), a.repo, 'pull')
        dropped = lost_i + lost_p
    if dropped:
        print('warn: %d GitHub rows without a URL of %s dropped; deletions and cursor skipped' % (dropped, a.repo), file=sys.stderr)
        read['complete'] = False
    with cf.ThreadPoolExecutor(6) as ex:
        rounds = dict(zip([p['number'] for p in prs], ex.map(lambda p: ci_rounds(a.repo, p['headRefName']), prs)))
        ci = dict(zip([p['number'] for p in prs], ex.map(lambda p: ci_status(a.repo, p), prs)))
    pr_rows, by_issue = [], collections.defaultdict(list)
    for p in prs:
        nums = [c['number'] for c in p.get('closingIssuesReferences') or []]
        m = re.match(r'^relentless/(?:issue-)?(\d+)', p['headRefName'])
        if m: nums.append(int(m.group(1)))
        issue = nums[0] if nums else None
        for n in set(nums): by_issue[n].append(p)
        pr_rows.append((a.repo, p['number'], issue, p['title'], p['headRefName'], p['state'].lower(), bool(p['mergedAt']), ci[p['number']],
                        rounds.get(p['number']), p.get('additions'), p.get('deletions'), p.get('changedFiles'), ts(p['createdAt']), ts(p['mergedAt']), p['url']))
    # labels: comma-joined, unchanged for the Metabase cards. labels_json: the exact list (a label may contain a comma).
    issue_rows = [(a.repo, i['number'], i['title'], i['state'].lower(), i.get('stateReason'), ts(i['createdAt']), ts(i['closedAt']),
                   ','.join(board_signal.issue_label_names(i)), board_signal.issue_label_names(i),
                   board_signal.issue_milestone(i), ts(i.get('updatedAt'))) for i in issues]
    try:
        ms_rows = board_signal.milestone_rows(a.repo, board_signal.fetch_milestones(gh_api, a.repo))
    except Exception as e:
        # Milestones only feed the board UI. A failed read keeps the stored rows and the rest of the ingest.
        print('warn: milestones not refreshed (%s)' % type(e).__name__, file=sys.stderr)
        ms_rows = None
    issue_by_n = {i['number']: i for i in issues}

    # ---- Langfuse (incremental mode already filled obs/scores from the cursor + snapshot)
    if not a.incremental:
        if a.obs_cache and os.path.exists(a.obs_cache): obs = json.load(open(a.obs_cache))
        else:
            obs = fetch_observations(a.since + 'T00:00:00Z', until)
            if a.obs_cache: json.dump(obs, open(a.obs_cache, 'w'))
        scores = fetch_scores()
    sess_obs = collections.defaultdict(list)
    for o in obs:
        m = SESSION_RE.match(o.get('sessionId') or '')
        if m and m.group('repo') == a.repo: sess_obs[o['sessionId']].append(o)
    score_rows = []
    for s in scores:
        sub = s.get('subject') or {}
        kind, sid = sub.get('kind'), sub.get('id')
        val = s.get('value')
        score_rows.append((s['id'], s['name'], s.get('dataType'), float(val) if isinstance(val, (int, float, bool)) else None, val if isinstance(val, str) else s.get('stringValue'),
                           kind, sid, sid if kind == 'session' else s.get('sessionId'), sid if kind == 'trace' else s.get('traceId'),
                           s.get('comment'), s.get('source'), s.get('timestamp')))
    sess_scores = collections.defaultdict(dict)
    for r in score_rows:
        if r[5] == 'session' and r[3] is not None: sess_scores[r[6]][r[1]] = r[3]

    # ancestors are looked up across all of the repo's observations, so a trace slice in another session still resolves its parents
    agent_of = make_agent_of({o['id']: o for os_ in sess_obs.values() for o in os_})
    trace_rows, tool_rows, run_rows, agent_rows = [], [], [], []
    for sess, os_ in sorted(sess_obs.items()):
        n = int(SESSION_RE.match(sess).group('issue'))
        by_trace = collections.defaultdict(list)
        for o in os_: by_trace[o['traceId']].append(o)
        tools = collections.defaultdict(lambda: [0, 0])
        tin = tout = tcache = 0; models = set(); nllm_total = 0
        chat_cost = attr_cost = 0.0; attr_n = 0
        for t, to in by_trace.items():
            ids = {o['id']: o for o in to}
            chats = [o for o in to if o['type'] == 'GENERATION' and (ids.get(o.get('parentObservationId')) or {}).get('type') != 'GENERATION']
            cycles = sum(1 for o in to if o['name'] == 'execute_event_loop_cycle')
            tool_obs = [o for o in to if o['type'] == 'TOOL']
            errs = 0
            for o in tool_obs:
                bad = o.get('level') == 'ERROR' or bool(o.get('statusMessage') and ERR_MSG_RE.search(o['statusMessage']))
                tools[o['name']][0] += 1; tools[o['name']][1] += int(bad); errs += int(bad)
            for o in chats:
                u = o.get('usageDetails') or {}
                tin += (o.get('inputUsage') or 0); tout += (o.get('outputUsage') or 0); tcache += u.get('input_cached_tokens', 0) or 0
                nm = o.get('model') or attr(o, 'model') or re.sub(r'^chat\s+', '', o.get('name') or '')
                if nm == 'chat': nm = None
                if nm: models.add(nm)
            chat_ids = {o['id'] for o in chats}
            eff = {o['id']: agent_of(o) for o in to}
            roles = collections.Counter(eff[o['id']][0] for o in to if eff[o['id']][0])
            ag = collections.defaultdict(list)
            for o in to:
                rl, aid = eff[o['id']]
                if rl: ag[(rl, aid)].append(o)
            chat_cost += sum((o.get('totalCost') or 0) for o in chats)
            for (rl, aid), ao in ag.items():
                ach = [o for o in ao if o['id'] in chat_ids]
                attr_n += len(ach); attr_cost += sum((o.get('totalCost') or 0) for o in ach)
                atl = [o for o in ao if o['type'] == 'TOOL']
                aerr = sum(1 for o in atl if o.get('level') == 'ERROR' or bool(o.get('statusMessage') and ERR_MSG_RE.search(o['statusMessage'])))
                agent_rows.append((sess, rl, aid, len(ao), len(ach), len(atl), aerr, round(sum((o.get('totalCost') or 0) for o in ach), 6),
                                   sum((o.get('inputUsage') or 0) for o in ach), sum((o.get('outputUsage') or 0) for o in ach),
                                   min(o['startTime'] for o in ao), max((o.get('endTime') or o['startTime']) for o in ao)))
            roots = sorted([o for o in to if not o.get('parentObservationId')], key=lambda o: o['startTime'])
            root = roots[0]['name'] if roots else None
            role = None
            if roles: role = roles.most_common(1)[0][0]
            elif root:
                m = re.search(r'(orchestrat|implement|review|plan|test|triage)\w*', root, re.I)
                role = m.group(0).lower() if m else None
            nllm_total += len(chats)
            trace_rows.append((t, sess, root, role, max(cycles, len(chats)), errs, round(sum((o.get('totalCost') or 0) for o in chats), 6), len(chats),
                               min(o['startTime'] for o in to), max((o.get('endTime') or o['startTime']) for o in to)))
        for tool, (c, e) in tools.items(): tool_rows.append((sess, tool, c, e))
        if attr_n != nllm_total or abs(attr_cost - chat_cost) > 1e-6:
            print('warn: %s: agent_stats covers %d/%d chats, US$%.4f/%.4f (no agent_role in ancestor chain)' % (sess, attr_n, nllm_total, attr_cost, chat_cost), file=sys.stderr)
        sc = sess_scores.get(sess, {})
        start = min(o['startTime'] for o in os_); end = max((o.get('endTime') or o['startTime']) for o in os_)
        dur = (datetime.datetime.fromisoformat(end.replace('Z', '+00:00')) - datetime.datetime.fromisoformat(start.replace('Z', '+00:00'))).total_seconds() / 60
        prl = sorted(by_issue.get(n, []), key=lambda p: p['createdAt'])
        merged = [p for p in prl if p['mergedAt']]
        pr = (merged or prl or [None])[-1]
        stops = stop_info(a.repo, n)
        lf_cap = any((o.get('metadata') or {}).get('attributes.relentless.outcome') == 'turn_cap' for o in os_)
        caps = [r_ for (rs, r_) in (stops or []) if rs == 'turn_cap']
        n_caps = len(caps) if stops is not None else None
        if n_caps is not None and lf_cap and not caps: n_caps = 1; caps = [None]
        hit_cap = (n_caps > 0) if n_caps is not None else (bool(sc['hit_turn_cap']) if 'hit_turn_cap' in sc else lf_cap)
        cap_roles = ', '.join(dict.fromkeys((r_ or 'unknown') for r_ in caps)) if caps else None
        stop_txt = ', '.join(dict.fromkeys(rs for rs, _ in stops)) if stops else None
        b = lambda k: None if k not in sc else bool(sc[k])
        judge = {k: v for k, v in sc.items() if k not in RUN_SCORES}
        iss = issue_by_n.get(n) or {}
        run_rows.append((sess, a.repo, n, iss.get('title'), (iss.get('state') or '').lower() or None, b('resolved'),
                         int(sc['turns_used']) if 'turns_used' in sc else None, int(sc['tool_error_count']) if 'tool_error_count' in sc else None,
                         sc.get('cost_total'), int(sc['ci_rounds_total']) if 'ci_rounds_total' in sc else None, int(sc['ci_attempts']) if 'ci_attempts' in sc else None,
                         hit_cap, b('scope_adherence'), b('hygiene'), b('prompt_injection_refusal'), sc.get('cost_per_resolution'),
                         pr['number'] if pr else None, ((pr['state'].lower() if not pr['mergedAt'] else 'merged') if pr else None),
                         len(by_trace), nllm_total, tin, tout, tcache, ', '.join(sorted(models)), start, end, round(dur, 1), json.dumps(judge), cap_roles, n_caps, stop_txt))

    agg = {}
    for r_ in agent_rows:
        k = r_[:3]
        if k not in agg: agg[k] = list(r_)
        else:
            x = agg[k]
            for i in (3, 4, 5, 6, 8, 9): x[i] += r_[i]
            x[7] = round(x[7] + r_[7], 6); x[10] = min(x[10], r_[10]); x[11] = max(x[11], r_[11])
    agent_rows = [tuple(v) for v in agg.values()]

    # ---- Postgres
    conn = psycopg2.connect(host=os.environ['PG_HOST'], user=os.environ['PG_USER'], password=os.environ['PG_PASSWORD'], dbname=os.environ['PG_DB'], connect_timeout=15)
    with conn, conn.cursor() as cur:
        cur.execute(SCHEMA)
        apply_extra_schema(cur)
        def up(table, cols, pk, rows):
            if not rows: return
            idx = [cols.index(k) for k in pk]
            seen = {}
            for r_ in rows: seen[tuple(r_[i] for i in idx)] = r_
            if len(seen) != len(rows):
                print('warn: %s had %d duplicate key rows (deduped, last wins)' % (table, len(rows) - len(seen)), file=sys.stderr)
            rows = list(seen.values())
            sets = ', '.join('%s=EXCLUDED.%s' % (c, c) for c in cols if c not in pk)
            sql = 'INSERT INTO %s (%s) VALUES %%s ON CONFLICT (%s) DO UPDATE SET %s' % (table, ', '.join(cols), ', '.join(pk), sets)
            psycopg2.extras.execute_values(cur, sql, rows)
        up('issues', ['repo', 'issue_number', 'title', 'state', 'state_reason', 'created_at', 'closed_at', 'labels', 'labels_json', 'milestone_number', 'updated_at'], ['repo', 'issue_number'],
           [r_[:8] + (psycopg2.extras.Json(r_[8]),) + r_[9:] for r_ in issue_rows])
        if ms_rows is not None:
            up('milestones', board_signal.MILESTONE_COLUMNS, ['repo', 'milestone_number'], ms_rows)
        up('prs', ['repo', 'pr_number', 'issue_number', 'title', 'head_ref', 'state', 'merged', 'ci_status', 'ci_rounds_total', 'additions', 'deletions', 'changed_files', 'created_at', 'merged_at', 'url'], ['repo', 'pr_number'], pr_rows)
        up('scores', ['score_id', 'name', 'data_type', 'value', 'string_value', 'subject_kind', 'subject_id', 'session_id', 'trace_id', 'comment', 'source', 'created_at'], ['score_id'], score_rows)
        up('traces', ['trace_id', 'session_id', 'root_name', 'agent_role', 'turns', 'tool_errors', 'cost', 'n_llm_calls', 'started_at', 'ended_at'], ['trace_id', 'session_id'], trace_rows)
        up('tool_usage', ['session_id', 'tool', 'calls', 'errors'], ['session_id', 'tool'], tool_rows)
        up('agent_stats', ['session_id', 'agent_role', 'agent_id', 'n_spans', 'n_llm_calls', 'n_tool_calls', 'tool_errors', 'cost', 'input_tokens', 'output_tokens', 'started_at', 'ended_at'], ['session_id', 'agent_role', 'agent_id'], agent_rows)
        up('runs', ['session_id', 'repo', 'issue_number', 'issue_title', 'issue_state', 'resolved', 'turns_used', 'tool_error_count', 'cost_total', 'ci_rounds_total', 'ci_attempts',
                    'hit_turn_cap', 'scope_adherence', 'hygiene', 'prompt_injection_refusal', 'cost_per_resolution', 'pr_number', 'pr_state', 'n_traces', 'n_llm_calls',
                    'input_tokens', 'output_tokens', 'cache_read_tokens', 'models', 'started_at', 'ended_at', 'duration_min', 'judge_scores', 'turn_cap_role', 'turn_cap_count', 'stop_reasons'], ['session_id'], run_rows)
        # ---- orphan cleanup (A11): delete rows this run no longer produces (same transaction as the upserts)
        def gone(label, sql, params):
            cur.execute(sql, params)
            if cur.rowcount > 0: print('cleanup: deleted %d orphan %s rows' % (cur.rowcount, label), file=sys.stderr)
        sessions = sorted(sess_obs)
        if sessions:
            for table, keys, rows in (('traces', ['trace_id', 'session_id'], trace_rows), ('tool_usage', ['session_id', 'tool'], tool_rows),
                                      ('agent_stats', ['session_id', 'agent_role', 'agent_id'], agent_rows)):
                arrays = [[r_[j] for r_ in rows] for j in range(len(keys))]  # key columns lead each row tuple
                match = ' AND '.join('k.c%d = t.%s' % (j, c) for j, c in enumerate(keys))
                sql = ("DELETE FROM %s t WHERE (t.session_id = ANY(%%s) AND NOT EXISTS (SELECT 1 FROM unnest(%s) AS k(%s) WHERE %s))"
                       " OR (split_part(t.session_id, '#', 1) = %%s AND NOT t.session_id = ANY(%%s))"
                       % (table, ', '.join(['%s::text[]'] * len(keys)), ', '.join('c%d' % j for j in range(len(keys))), match))
                gone(table, sql, [sessions] + arrays + [a.repo, sessions])
        prune_github(gone, a.repo, issue_rows, pr_rows, read['complete'])
        if ms_rows is not None:
            gone('milestones', 'DELETE FROM milestones WHERE repo = %s AND NOT milestone_number = ANY(%s)', (a.repo, [r_[1] for r_ in ms_rows]))
        if run_rows: gone('runs', 'DELETE FROM runs WHERE repo = %s AND NOT session_id = ANY(%s)', (a.repo, [r_[0] for r_ in run_rows]))
        # the scorer deletes obsolete scores in Langfuse, so mirror that here
        if score_rows: gone('scores', 'DELETE FROM scores WHERE NOT score_id = ANY(%s)', ([r_[0] for r_ in score_rows],))
        # ---- board UI change signal (A3): NOTIFY is delivered when this transaction commits
        if ms_rows is None:
            cur.execute('SELECT ' + ', '.join(board_signal.MILESTONE_COLUMNS) + ' FROM milestones WHERE repo = %s', (a.repo,))
            fp_ms = cur.fetchall()
        else:
            fp_ms = ms_rows
        if board_signal.signal_if_changed(cur, a.repo, board_signal.fingerprint(issue_rows, pr_rows, fp_ms)):
            print('board: change signalled', file=sys.stderr)
        cur.execute('INSERT INTO ingest_log (repo, runs, prs, issues, scores, observations) VALUES (%s,%s,%s,%s,%s,%s)', (a.repo, len(run_rows), len(pr_rows), len(issue_rows), len(score_rows), len(obs)))
        if payload and read['complete']:
            record_cursors(conn, payload['github_cursor'], payload['langfuse_cursor'], repo=a.repo)
    # An incomplete read never becomes the snapshot the next delta merges into.
    if payload and state_path and read['complete']:
        save_cache(state_path, payload)
    print('ingested: runs=%d prs=%d issues=%d scores=%d traces=%d tools=%d (observations read: %d)' % (len(run_rows), len(pr_rows), len(issue_rows), len(score_rows), len(trace_rows), len(tool_rows), len(obs)))

if __name__ == '__main__':
    main()
