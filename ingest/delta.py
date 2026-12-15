"""Incremental fetch windows and cache merge for ingest.py.

A delta is merged into the previous full snapshot. Orphan cleanup in ingest.py
then still sees every issue, PR, observation and score this host has ever
fetched, plus the new window. Pass --full (or delete the cache) to replace
the snapshot instead of merging.
"""
import datetime
import json
import os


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


def load_cache(path):
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_cache(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


def gather_sources(cache, full_since, until, now, overlap_hours, github_overlap_days,
                   fetch_issues, fetch_prs, fetch_obs, fetch_scores):
    """Fetch GitHub + Langfuse, merging into `cache` when cursors exist.

    fetch_issues(day|None), fetch_prs(day|None), fetch_obs(start, until),
    fetch_scores(since|None). None means a full list.
    """
    cache = cache or {}
    gh_cursor = cache.get('github_cursor')
    lf_cursor = cache.get('langfuse_cursor')
    if gh_cursor and (cache.get('issues') is not None or cache.get('prs') is not None):
        day = github_search_day(gh_cursor, github_overlap_days)
        issues = merge_by(cache.get('issues') or [], fetch_issues(day), lambda row: row['number'])
        prs = merge_by(cache.get('prs') or [], fetch_prs(day), lambda row: row['number'])
        gh_mode = 'delta'
    else:
        issues = list(fetch_issues(None) or [])
        prs = list(fetch_prs(None) or [])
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
        'version': 1,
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
