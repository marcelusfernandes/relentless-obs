"""Board rules shared by `GET api/board`, `GET api/issues/{n}` and the SSE version.

Pure functions. No database and no network here, so the rules are unit-tested
without Postgres or GitHub (docs/board-ui/api-contract.md, section 4).
"""
import datetime
import hashlib
import json

COLUMNS = ('todo', 'in-progress', 'review', 'blocked', 'done')
STATE_PREFIX = 'state:'
EPIC_LABEL = 'epic'
CI_MAP = {'passing': 'success', 'failing': 'failure', 'pending': 'pending'}


def iso(value):
    """ISO 8601 UTC with a Z, or None. Accepts datetimes and GitHub strings."""
    if value is None or value == '':
        return None
    if isinstance(value, str):
        text = value.replace('Z', '+00:00')
        try:
            value = datetime.datetime.fromisoformat(text)
        except ValueError:
            return None
    if not isinstance(value, datetime.datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def split_labels(text):
    """The old `issues.labels` column: one comma-joined string. A label that itself
    contains a comma cannot be told apart there, so it is only the fallback."""
    if not text:
        return []
    return [part for part in str(text).split(',') if part]


def row_labels(row):
    """Exact label names of an issue row.

    `issues.labels_json` (a JSON list, written by the ingest since this column was
    added) keeps a label such as `area,state:review` whole. Rows written before
    that have NULL there and fall back to the comma-joined `issues.labels`, which
    stays as it was for the Metabase cards.
    """
    exact = row.get('labels_json')
    if isinstance(exact, str):
        try:
            exact = json.loads(exact)
        except ValueError:
            exact = None
    if isinstance(exact, list):
        return [str(name) for name in exact if isinstance(name, str) and name]
    return split_labels(row.get('labels'))


def derive_column(labels, state='open'):
    """(column, anomaly). A closed issue is always ('done', None), whatever its
    labels say (contract section 4), so an issue closed by hand does not sit in
    a working column. For an open issue, exactly one known `state:*` label gives
    its column.

    Zero gives ('none', 'missing-state'); two or more distinct gives
    ('none', 'multiple-states'). A `state:*` value that is not a column is not
    counted, so it reads as missing.
    """
    if state == 'closed':
        return 'done', None
    states = []
    for label in labels or []:
        if label.startswith(STATE_PREFIX):
            value = label[len(STATE_PREFIX):]
            if value in COLUMNS and value not in states:
                states.append(value)
    if len(states) == 1:
        return states[0], None
    if not states:
        return 'none', 'missing-state'
    return 'none', 'multiple-states'


def pr_view(row):
    """Contract `pr` object from a prs row dict, or None."""
    if not row:
        return None
    if row.get('merged'):
        state = 'merged'
    else:
        state = 'open' if (row.get('state') or '').lower() == 'open' else 'closed'
    return {
        'number': row['pr_number'],
        'state': state,
        'ci': CI_MAP.get((row.get('ci_status') or '').lower(), 'unknown'),
        'url': row.get('url'),
    }


def issue_card(repo, row, pr_row):
    labels = row_labels(row)
    state = 'closed' if (row.get('state') or '').lower() == 'closed' else 'open'
    column, anomaly = derive_column(labels, state)
    number = row['issue_number']
    return {
        'number': number,
        'title': row.get('title') or '',
        'url': 'https://github.com/%s/issues/%d' % (repo, number),
        'state': state,
        'column': column,
        'anomaly': anomaly,
        'labels': labels,
        'isEpic': EPIC_LABEL in labels,
        'milestone': row.get('milestone_number'),
        'pr': pr_view(pr_row),
        'createdAt': iso(row.get('created_at')),
        'updatedAt': iso(row.get('updated_at')),
    }


def milestone_view(row):
    return {
        'number': row['milestone_number'],
        'title': row.get('title') or '',
        'description': row.get('description') or '',
        'state': 'closed' if (row.get('state') or '').lower() == 'closed' else 'open',
        'dueOn': iso(row.get('due_on')),
        'openIssues': row.get('open_issues') or 0,
        'closedIssues': row.get('closed_issues') or 0,
        'url': row.get('url'),
    }


def version_of(payload):
    """Opaque version over every field except `generatedAt`."""
    body = {k: v for k, v in payload.items() if k not in ('generatedAt', 'version')}
    blob = json.dumps(body, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:32]


def build_board(repo, data, done_window_days, now=None):
    """`data` is the dict a store returns: issues, prs (latest per issue), milestones, last_ingest_at."""
    prs = {row['issue_number']: row for row in data.get('prs') or []}
    issues = sorted(data.get('issues') or [], key=lambda r: r['issue_number'])
    payload = {
        'repo': repo,
        'lastIngestAt': iso(data.get('last_ingest_at')),
        'doneWindowDays': done_window_days,
        'milestones': [milestone_view(m) for m in sorted(data.get('milestones') or [], key=lambda r: r['milestone_number'])],
        'issues': [issue_card(repo, row, prs.get(row['issue_number'])) for row in issues],
    }
    payload['version'] = version_of(payload)
    payload['generatedAt'] = iso(now or datetime.datetime.now(datetime.timezone.utc))
    ordered = {key: payload[key] for key in (
        'repo', 'version', 'generatedAt', 'lastIngestAt', 'doneWindowDays', 'milestones', 'issues')}
    return ordered


def etag(version):
    return '"%s"' % version


def etag_matches(header, version):
    """True when an If-None-Match header names `version` (weak or strong, or a list)."""
    if not header or not version:
        return False
    for part in header.split(','):
        tag = part.strip()
        if tag.startswith('W/'):
            tag = tag[2:]
        if tag.strip('"') == version:
            return True
    return False
