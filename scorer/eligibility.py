"""Eligibility and idempotency keys for the two scoring paths.

Deterministic scores (no model tokens) are recomputed when a session grows.
`growth_key` includes the last observation timestamp and the observation count
so a live session cannot keep a partial score.

The LLM judge spends tokens only for closed sessions: the PR is merged or
closed, or nothing new has been observed for IDLE_SECONDS (default 10 minutes).
Its idempotency key is (session_id, sha256 of the judge prompt, judge model id).
The model id always comes from the caller (JUDGE_MODEL). There is no default.

This module is the call contract shared with the incremental scorer. It does
not import the deterministic scorer and it does not call a model.
"""
import datetime
import hashlib

IDLE_SECONDS = 600


def growth_key(session_id, last_observation_at, observation_count):
    """Key that changes when the session gains or moves an observation."""
    if not session_id:
        raise ValueError('session_id is required')
    stamp = '' if last_observation_at is None else str(last_observation_at)
    return '%s|%s|%s' % (session_id, stamp, int(observation_count))


def select_deterministic(sessions, previous):
    """Return session ids whose growth key is new or changed.

    sessions: iterable of dicts with session_id, last_observation_at, observation_count.
    previous: dict session_id -> growth key from the last deterministic pass.
    """
    chosen = []
    for session in sessions:
        key = growth_key(session['session_id'], session.get('last_observation_at'), session.get('observation_count') or 0)
        if previous.get(session['session_id']) != key:
            chosen.append(session['session_id'])
    return chosen


def _aware(value):
    if value is None or value == '':
        return None
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)
    text = str(value).replace('Z', '+00:00')
    dt = datetime.datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def judge_eligible(pr_state, pr_merged, last_observation_at, now, idle_s=IDLE_SECONDS):
    """True when the judge may run without freezing a partial score.

    Eligible immediately when the PR is merged or closed. Otherwise eligible
    only after `idle_s` with no newer observation (the session has gone quiet).
    """
    state = (pr_state or '').lower()
    if pr_merged or state in ('merged', 'closed'):
        return True
    last = _aware(last_observation_at)
    if last is None:
        return False
    return (_aware(now) - last).total_seconds() >= idle_s


def prompt_sha256(prompt_text):
    if not isinstance(prompt_text, str) or prompt_text == '':
        raise ValueError('judge prompt is empty')
    return hashlib.sha256(prompt_text.encode('utf-8')).hexdigest()


def judge_key(session_id, prompt_sha, model_id):
    """Idempotency key (session_id, sha256 of prompt, model id)."""
    if not session_id or not prompt_sha or not model_id:
        raise ValueError('judge key requires session_id, prompt sha256, and model id')
    return (str(session_id), str(prompt_sha), str(model_id))
