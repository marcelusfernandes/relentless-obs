"""CI signal from commit statuses plus GitHub Actions workflow runs. Never requests check runs.

The read-only token cannot hold the "Checks" permission (fine-grained tokens have none), so
`statusCheckRollup` (its CheckRun nodes) and `/commits/<sha>/check-runs` answer 403. This module derives
the CI state of a head SHA from two sources the token can read instead:

  * GET /repos/<repo>/commits/<sha>/status        (Commit statuses: read)
  * GET /repos/<repo>/actions/runs?head_sha=<sha>  (Actions: read)

State values: passing, failing, pending, unknown. A SHA with no statuses and no workflow runs is
`unknown`, never `passing`: no signal is not a green signal.
"""
import json
import subprocess
import sys
from urllib.parse import quote

FAILING_RUN = {'failure', 'cancelled', 'timed_out', 'startup_failure', 'action_required', 'stale'}
PASSING_RUN = {'success', 'neutral', 'skipped'}
FAILING_STATUS = {'failure', 'error'}


def gh_api(path):
    """GET a REST path through the gh CLI (GH_TOKEN from the environment). Raises RuntimeError on any failure."""
    p = subprocess.run(['gh', 'api', path], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError('gh api %s: %s' % (path.split('?')[0], p.stderr.strip()[:300]))
    return json.loads(p.stdout) if p.stdout.strip() else None


def latest_runs(runs):
    """One run per (workflow, event): the newest run number and attempt. Older attempts are superseded."""
    best = {}
    for r in runs or []:
        key = (r.get('workflow_id') or r.get('name'), r.get('event'))
        rank = (r.get('run_number') or 0, r.get('run_attempt') or 0)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, r)
    return [v[1] for v in best.values()]


def classify(statuses, runs):
    """Pure mapping: statuses [{state}] and workflow runs [{status, conclusion}] -> passing|failing|pending|unknown."""
    states = [(s.get('state') or '').lower() for s in statuses or []]
    items = []
    for r in runs or []:
        if (r.get('status') or '').lower() != 'completed':
            items.append('pending')
        else:
            concl = (r.get('conclusion') or '').lower()
            items.append('failing' if concl in FAILING_RUN else 'passing' if concl in PASSING_RUN else 'pending')
    for s in states:
        items.append('failing' if s in FAILING_STATUS else 'passing' if s == 'success' else 'pending')
    if not items:
        return 'unknown'
    if 'failing' in items:
        return 'failing'
    if 'pending' in items:
        return 'pending'
    return 'passing'


def ci_for_sha(api, repo, sha):
    """{'state', 'statuses', 'runs'} for a head SHA. Lets API errors propagate to the caller."""
    st = api('repos/%s/commits/%s/status?per_page=100' % (repo, sha)) or {}
    # the combined state of a SHA with no statuses is "pending"; only the list says whether there is any signal
    statuses = st.get('statuses') or []
    wr = api('repos/%s/actions/runs?head_sha=%s&per_page=100' % (repo, sha)) or {}
    runs = latest_runs(wr.get('workflow_runs'))
    return {'state': classify(statuses, runs), 'statuses': len(statuses), 'runs': len(runs)}


def ci_for_pr(api, repo, pr):
    """CI signal for a PR dict (headRefOid, number). Any failure degrades to unknown with a warning, never a failed run."""
    try:
        sha = pr.get('headRefOid')
        if not sha:  # PR rows cached before headRefOid was requested
            sha = ((api('repos/%s/pulls/%s' % (repo, pr['number'])) or {}).get('head') or {}).get('sha')
        if not sha or not all(c in '0123456789abcdef' for c in sha.lower()):
            return {'state': 'unknown', 'statuses': 0, 'runs': 0}
        return ci_for_sha(api, repo, quote(sha, safe=''))
    except Exception as exc:
        print('warn: CI signal for PR #%s unavailable (%s); stored as unknown' % (pr.get('number'), str(exc)[:200]), file=sys.stderr)
        return {'state': 'unknown', 'statuses': 0, 'runs': 0}
