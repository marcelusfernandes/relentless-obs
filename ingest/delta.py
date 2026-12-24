"""Incremental fetch windows and cache merge for ingest.py.

A delta is merged into the previous full snapshot. Orphan cleanup in ingest.py
then still sees every issue, PR, observation and score this host has ever
fetched, plus the new window. Pass --full (or delete the cache) to replace
the snapshot instead of merging.

The snapshot belongs to one repository: its file name and its `repo` field
both name it, and every cached or fetched issue/PR must carry a GitHub URL of
that repository. A row without that proof is dropped and the read counts as
incomplete, so ingest.py does not delete anything on it.
"""
import datetime
import json
import os
import re

CACHE_VERSION = 2
FIRST_LIMIT = 1000
MAX_ITEMS = 20000


def parse_time(value):
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)
    text = str(value).replace('Z', '+00:00')
    dt = datetime.datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def github_search_day(cursor, overlap_days=1):
    """Calendar day for `gh ... --search updated:>=DAY`. Search is date-grained, so overlap a day."""
    return (parse_time(cursor) - datetime.timedelta(days=overlap_days)).date().isoformat()


def observation_from(cursor, overlap_hours, full_since):
    """Return (fromStartTime, mode). No cursor -> the historical full window."""
    if not cursor:
        start = full_since if 'T' in str(full_since) else str(full_since) + 'T00:00:00Z'
        return start, 'full'
    start = parse_time(cursor) - datetime.timedelta(hours=overlap_hours)
    return start.strftime('%Y-%m-%dT%H:%M:%SZ'), 'incremental'


def merge_by(old, new, key):
    """Last write wins. Rows only present in `old` are kept (a delta is not a full snapshot)."""
    merged = {}
    for row in old or []:
        merged[key(row)] = row
    for row in new or []:
        merged[key(row)] = row
    return list(merged.values())


def cache_path(state_dir, repo):
    """One snapshot file per repository (the old shared ingest_cache.json is never read)."""
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', str(repo or '').lower())
    return os.path.join(state_dir, 'ingest_cache-%s.json' % safe)


def load_cache(path, repo=None):
    """The snapshot, or None. With `repo`, a snapshot of any other repository (or none named) is None."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if repo is not None and (data.get('version') != CACHE_VERSION
                             or str(data.get('repo') or '').lower() != str(repo).lower()):
        return None
    return data


def from_repo(row, repo, kind):
    """True when the row proves it is issue/PR `number` of `repo` (kind 'issues' or 'pull')."""
    if not isinstance(row, dict) or not repo:
        return False
    number, url = row.get('number'), row.get('url')
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(url, str):
        return False
    expected = 'https://github.com/%s/%s/%d' % (str(repo).lower(), kind, number)
    return url.lower() == expected


def own_rows(rows, repo, kind):
    """(rows of `repo`, number dropped)."""
    rows = list(rows or [])
    kept = [row for row in rows if from_repo(row, repo, kind)]
    return kept, len(rows) - len(kept)


def fetch_all(fetch, first=FIRST_LIMIT, cap=MAX_ITEMS):
    """Call `fetch(limit)` with a growing limit until it returns fewer rows than asked.

    `gh ... list --limit N` pages internally and stops at N, so a full answer is
    one shorter than the limit. Returns (rows, complete); complete is False when
    `cap` rows came back and more may exist.
    """
    limit = max(1, min(first, cap))
    while True:
        rows = list(fetch(limit) or [])
        if len(rows) < limit:
            return rows, True
        if limit >= cap:
            return rows, False
        limit = min(limit * 4, cap)


def save_cache(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


def gather_sources(cache, full_since, until, now, overlap_hours, github_overlap_days,
                   fetch_issues, fetch_prs, fetch_obs, fetch_scores, repo=None):
    """Fetch GitHub + Langfuse, merging into `cache` when cursors exist.

    fetch_issues(day|None), fetch_prs(day|None), fetch_obs(start, until),
    fetch_scores(since|None). None means a full list.

    With `repo`, a cache of another repository is ignored (full fetch), and
    cached or fetched issues/PRs without a URL of `repo` are dropped; the
    count is in payload['github_dropped'].
    """
    cache = cache or {}
    if repo is not None and str(cache.get('repo') or '').lower() != str(repo).lower():
        cache = {}
    gh_cursor = cache.get('github_cursor')
    lf_cursor = cache.get('langfuse_cursor')
    dropped = 0

    def own(rows, kind):
        nonlocal dropped
        if repo is None:
            return list(rows or [])
        kept, lost = own_rows(rows, repo, kind)
        dropped += lost
        return kept

    if gh_cursor and (cache.get('issues') is not None or cache.get('prs') is not None):
        day = github_search_day(gh_cursor, github_overlap_days)
        issues = merge_by(own(cache.get('issues'), 'issues'), own(fetch_issues(day), 'issues'), lambda row: row['number'])
        prs = merge_by(own(cache.get('prs'), 'pull'), own(fetch_prs(day), 'pull'), lambda row: row['number'])
        gh_mode = 'delta'
    else:
        issues = own(fetch_issues(None), 'issues')
        prs = own(fetch_prs(None), 'pull')
        gh_mode = 'full'
    if lf_cursor and cache.get('obs'):
        start, lf_mode = observation_from(lf_cursor, overlap_hours, full_since)
        obs = merge_by(cache.get('obs') or [], fetch_obs(start, until), lambda row: row['id'])
        # Same overlap window as observations. merge_by keeps one row per score id.
        scores = merge_by(cache.get('scores') or [], fetch_scores(start) or [], lambda row: row['id'])
    else:
        start, lf_mode = observation_from(None, overlap_hours, full_since)
        obs = list(fetch_obs(start, until) or [])
        scores = list(fetch_scores(None) or [])
        lf_mode = 'full'
    payload = {
        'version': CACHE_VERSION,
        'repo': repo,
        'github_dropped': dropped,
        'github_cursor': now,
        'langfuse_cursor': now,
        'issues': issues,
        'prs': prs,
        'obs': obs,
        'scores': scores,
        'github_mode': gh_mode,
        'langfuse_mode': lf_mode,
    }
    return issues, prs, obs, scores, payload
