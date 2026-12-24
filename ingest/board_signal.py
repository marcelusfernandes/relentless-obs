"""Board data the ingest adds for the board UI: milestones, and a change signal.

The ingest upserts issues (now with milestone and updatedAt), pull requests and
milestones. After that it hashes the board-relevant rows. When the hash differs
from the one stored in `board_signal`, it stores the new one and sends
`NOTIFY obs_board`. Postgres delivers the notification only when the ingest
transaction commits, so the UI never sees a version before its data.

Nothing here calls the network except `fetch_milestones`, which reads through the
read-only token like the rest of the ingest.
"""
import hashlib
import json

CHANNEL = 'obs_board'
MILESTONE_COLUMNS = [
    'repo', 'milestone_number', 'title', 'description', 'state', 'due_on',
    'open_issues', 'closed_issues', 'url', 'updated_at',
]
PAGE_SIZE = 100
MAX_PAGES = 20


def issue_milestone(issue):
    """Milestone number of a `gh issue list --json milestone` row, or None."""
    m = issue.get('milestone') if isinstance(issue, dict) else None
    if not isinstance(m, dict):
        return None
    number = m.get('number')
    return int(number) if isinstance(number, int) and not isinstance(number, bool) else None


def issue_label_names(issue):
    """Exact label names of a `gh issue list --json labels` row, in GitHub's order.

    Stored whole in `issues.labels_json`. The old `issues.labels` column keeps the
    comma-joined form for the Metabase cards, where a label with a comma reads as two.
    """
    labels = issue.get('labels') if isinstance(issue, dict) else None
    return [str(l['name']) for l in labels or [] if isinstance(l, dict) and l.get('name')]


def cache_lacks_milestone(cache):
    """True when a cached GitHub snapshot predates the milestone field.

    Such a snapshot is refetched in full once, otherwise unchanged issues would
    keep a NULL milestone until someone touched them.
    """
    issues = (cache or {}).get('issues') or []
    return any(isinstance(i, dict) and 'milestone' not in i for i in issues)


def fetch_milestones(api, repo):
    """Every milestone (open and closed). `api(path)` returns parsed JSON.

    Raises RuntimeError when MAX_PAGES full pages came back: the caller then
    keeps the stored rows instead of deleting the ones past the cut.
    """
    out = []
    for page in range(1, MAX_PAGES + 1):
        rows = api('repos/%s/milestones?state=all&per_page=%d&page=%d' % (repo, PAGE_SIZE, page)) or []
        out.extend(r for r in rows if isinstance(r, dict))
        if len(rows) < PAGE_SIZE:
            return out
    raise RuntimeError('milestone list longer than %d pages' % MAX_PAGES)


def milestone_rows(repo, milestones):
    rows = []
    for m in milestones or []:
        number = m.get('number')
        if not isinstance(number, int):
            continue
        rows.append((
            repo, number, m.get('title'), m.get('description'), (m.get('state') or '').lower() or None,
            m.get('due_on'), m.get('open_issues'), m.get('closed_issues'), m.get('html_url'), m.get('updated_at'),
        ))
    return rows


def fingerprint(issue_rows, pr_rows, ms_rows):
    """Stable hash of the rows the board shows. Row order does not matter."""
    def canon(rows):
        return sorted(json.dumps(list(r), default=str, separators=(',', ':')) for r in rows or [])
    blob = json.dumps([canon(issue_rows), canon(pr_rows), canon(ms_rows)], separators=(',', ':'))
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


def signal_if_changed(cur, repo, fp):
    """Store `fp` and NOTIFY when it changed. Returns True when a signal was sent.

    Runs inside the ingest transaction, so a failed ingest neither stores the
    fingerprint nor notifies.
    """
    cur.execute('SELECT fingerprint FROM board_signal WHERE repo = %s', (repo,))
    row = cur.fetchone()
    if row and row[0] == fp:
        return False
    cur.execute(
        """
        INSERT INTO board_signal (repo, fingerprint, changed_at)
        VALUES (%s, %s, now())
        ON CONFLICT (repo) DO UPDATE SET fingerprint = EXCLUDED.fingerprint, changed_at = now()
        """,
        (repo, fp),
    )
    cur.execute('SELECT pg_notify(%s, %s)', (CHANNEL, fp[:16]))
    return True
