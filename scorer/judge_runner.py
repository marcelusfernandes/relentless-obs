"""LLM judge for closed sessions only.

Target: the `apply_review_verdict` tool observation (matched by name), graded in
context of the PR title/state and the trace. A session with no such observation is
skipped: no call, no score, and it does not count against the cap.

Call contract:
  apply_judge(...) calls `complete` only for sessions that are judge-eligible,
  have an `apply_review_verdict` observation, are under the per-cycle cap, and not waiting on backoff or already applied/gave_up.
  `upsert` runs only after `complete` returns. A failure is caught per session:
  attempts and next_retry_at are recorded, and the next session still runs.

JUDGE_ENABLED defaults to false, so a deploy does not call the model until an
operator turns it on. The model id is JUDGE_MODEL. This module is not imported
by the deterministic scorer.
"""
import base64
import datetime
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

try:
    from eligibility import judge_eligible, judge_key, prompt_sha256
except ImportError:
    from scorer.eligibility import judge_eligible, judge_key, prompt_sha256

try:
    from ingest.store import (
        connect, ensure_schema, load_judge_state, load_run_sessions, record_judge, record_judge_failure,
    )
except ImportError:
    from store import (
        connect, ensure_schema, load_judge_state, load_run_sessions, record_judge, record_judge_failure,
    )

JUDGE_NS = uuid.UUID('b8c1d2e3-4f50-4a6b-9c7d-0e1f2a3b4c5d')
SCORE_NAME = 'reviewer_review_quality'
VERDICT_TOOL = 'apply_review_verdict'
TRACE_ORDER = 'timestamp.desc'  # Langfuse public API orderBy format: <field>.<asc|desc>


_EMPTY_TEXT = ('', 'null', 'none', '{}', '[]', '""')


def _blank(value):
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _EMPTY_TEXT
    if isinstance(value, (dict, list, tuple)):
        return not value
    return False


def has_content(obs):
    """False for a span with no input and no output; such spans carry nothing to judge."""
    if isinstance(obs, str):
        return not _blank(obs)
    if not isinstance(obs, dict):
        return False
    return not (_blank(obs.get('input')) and _blank(obs.get('output')))


def select_verdict(session):
    """The latest non-empty `apply_review_verdict` observation of the session, or None.

    Empty spans (no input and no output) are dropped first, so they are never selected or scored.
    """
    found = [obs for obs in session.get('verdicts') or []
             if isinstance(obs, dict) and obs.get('name') == VERDICT_TOOL and has_content(obs)]
    if not found:
        return None
    return sorted(found, key=lambda obs: obs.get('startTime') or '')[-1]


def judge_score_id(key):
    return str(uuid.uuid5(JUDGE_NS, '|'.join(key)))


def judge_enabled():
    """Off unless JUDGE_ENABLED is an explicit truthy value. Default is false."""
    return os.environ.get('JUDGE_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes', 'on')


def _lookup(state, key):
    if isinstance(state, dict):
        info = state.get(key) or {}
        return info if isinstance(info, dict) else {'status': 'applied'}
    if key in state:
        return {'status': 'applied'}
    return {}


def _remember(state, key, info):
    if isinstance(state, dict):
        state[key] = info
    elif info.get('status') == 'applied':
        state.add(key)


def chars_for_tokens(token_budget):
    return max(0, int(token_budget)) * 4


def _clip(text, limit):
    text = text or ''
    if limit <= 0:
        return ''
    if len(text) <= limit:
        return text
    marker = '\n...[truncated]'
    if limit <= len(marker):
        return text[:limit]
    return text[:limit - len(marker)] + marker


def assemble_judge_user_message(session, token_budget=None):
    """The verdict tool call, trace input/output, key observations, and PR title/state, clipped to a token budget.

    The budget is approximate (4 characters per token). The verdict call is kept in full
    with priority; the verdict output, input, output, and observations share what is left,
    so a long body cannot push the verdict into truncation.
    This is the same kind of material the Langfuse evaluator grades.
    """
    if token_budget is None:
        token_budget = int(os.environ.get('JUDGE_TOKEN_BUDGET', '8000'))
    budget = chars_for_tokens(token_budget)
    header = 'PR title: %s\nPR state: %s\n' % (session.get('pr_title') or '', session.get('pr_state') or '')
    header = _clip(header, budget)
    lines = []
    for obs in session.get('observations') or []:
        if not has_content(obs):
            continue
        if isinstance(obs, str):
            lines.append(obs)
            continue
        lines.append('%s %s\n%s\n%s' % (
            obs.get('type') or '', obs.get('name') or '',
            obs.get('input') or '', obs.get('output') or ''))
    verdict = select_verdict(session) or {}
    rest = budget - len(header)
    parts = [header]
    # The verdict call is kept in full first; it is clipped only if it alone exceeds the budget.
    label = VERDICT_TOOL + ' call input:\n'
    section = _section(label, verdict.get('input') or '', rest)
    parts.append(section)
    rest -= len(section)
    # Everything else shares what is left; a block that needs less leaves its share to the next ones.
    blocks = (
        (VERDICT_TOOL + ' call output:\n', verdict.get('output') or ''),
        ('input:\n', session.get('input') or ''),
        ('output:\n', session.get('output') or ''),
        ('other observations:\n', '\n'.join(lines)),
    )
    for index, (label, body) in enumerate(blocks):
        share = max(0, rest) // (len(blocks) - index)
        section = _section(label, body, share)
        parts.append(section)
        rest -= len(section)
    return ''.join(parts)


def _section(label, body, room):
    if room <= 0:
        return ''
    return label[:room] + _clip(body, max(0, room - len(label)))


def _fail(state, key, info, now, max_attempts, error, on_failure):
    """Record one failed attempt: retry with backoff, then gave_up after max_attempts."""
    attempts = int(info.get('attempts') or 0) + 1
    if attempts >= max_attempts:
        status = 'gave_up'
        retry_at = None
    else:
        status = 'retry'
        delay = min(6 * 3600, 60 * (2 ** (attempts - 1)))
        retry_at = now + datetime.timedelta(seconds=delay)
    rec = {
        'status': status,
        'attempts': attempts,
        'next_retry_at': retry_at,
        'error': error[:500],
    }
    _remember(state, key, rec)
    if on_failure is not None:
        on_failure(key, rec)


def apply_judge(sessions, state, prompt, model_id, now, complete, upsert, idle_s=None,
                fetch=None, on_failure=None, max_calls=None, max_attempts=None):
    """Return (calls, tokens). One session's failure does not stop the others."""
    if idle_s is None:
        idle_s = int(os.environ.get('JUDGE_IDLE_SECONDS', '600'))
    if max_calls is None:
        max_calls = int(os.environ.get('JUDGE_MAX_CALLS', '20'))
    if max_attempts is None:
        max_attempts = int(os.environ.get('JUDGE_MAX_ATTEMPTS', '5'))
    sha = prompt_sha256(prompt)
    calls = 0
    tokens = 0
    for raw in sessions:
        if calls >= max_calls:
            break
        session = raw
        if not judge_eligible(
            session.get('pr_state'),
            bool(session.get('pr_merged')),
            session.get('last_observation_at'),
            now,
            idle_s=idle_s,
        ):
            continue
        key = judge_key(session['session_id'], sha, model_id)
        info = _lookup(state, key)
        if info.get('status') in ('applied', 'gave_up'):
            continue
        nxt = info.get('next_retry_at')
        if nxt is not None and nxt > now:
            continue
        if session.get('has_verdict') is False:
            continue
        try:
            if fetch is not None:
                extra = fetch(session) or {}
                session = dict(session)
                session.update(extra)
            if select_verdict(session) is None:
                if session.get('has_verdict') is True:
                    # The run recorded a verdict call but the traces do not show it yet (ingestion lag).
                    # No call and no score: retry later, then record it as missing and stop.
                    _fail(state, key, info, now, max_attempts, 'verdict not found in traces', on_failure)
                continue
            calls += 1
            answer = complete(session, prompt, model_id)
        except Exception as exc:
            _fail(state, key, info, now, max_attempts, str(exc), on_failure)
            continue
        upsert(key, answer)
        _remember(state, key, {'status': 'applied', 'attempts': int(info.get('attempts') or 0), 'next_retry_at': None})
        tokens += int((answer or {}).get('tokens') or 0)
    return calls, tokens


def complete_openrouter(session, prompt, model_id):
    """POST one chat completion. Raises on any failure so the caller does not upsert."""
    api_key = os.environ.get('OPENROUTER_API_KEY', '')
    if not api_key or not model_id:
        raise RuntimeError('judge is not configured')
    base = os.environ.get('JUDGE_API_BASE', 'https://openrouter.ai/api/v1').rstrip('/')
    body = {
        'model': model_id,
        'messages': [
            {'role': 'system', 'content': prompt},
            {'role': 'user', 'content': assemble_judge_user_message(session)},
        ],
    }
    req = urllib.request.Request(
        base + '/chat/completions',
        data=json.dumps(body).encode('utf-8'),
        headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    text = data['choices'][0]['message']['content']
    parsed = json.loads(text)
    return {
        'value': float(parsed['value']),
        'comment': str(parsed.get('comment') or ''),
        'tokens': int(((data.get('usage') or {}).get('total_tokens') or 0)),
    }


def _stamp(value):
    if value is None:
        return ''
    return value.isoformat() if hasattr(value, 'isoformat') else str(value)


def push_langfuse(key, answer):
    """Upsert the judgement to Langfuse. Called only after the model returned."""
    host = os.environ.get('LANGFUSE_HOST', 'https://us.cloud.langfuse.com').rstrip('/')
    token = base64.b64encode(
        (os.environ['LANGFUSE_PUBLIC_KEY'] + ':' + os.environ['LANGFUSE_SECRET_KEY']).encode()
    ).decode()
    event = {
        'id': str(uuid.uuid4()),
        'type': 'score-create',
        'timestamp': _stamp(datetime.datetime.now(datetime.timezone.utc)),
        'body': {
            'id': judge_score_id(key),
            'name': SCORE_NAME,
            'value': answer['value'],
            'dataType': 'NUMERIC',
            'comment': (answer.get('comment') or '')[:900],
            'sessionId': key[0],
            'environment': 'default',
        },
    }
    req = urllib.request.Request(
        host + '/api/public/ingestion',
        data=json.dumps({'batch': [event]}).encode('utf-8'),
        headers={'Authorization': 'Basic ' + token, 'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode('utf-8') or '{}')
    except urllib.error.HTTPError as exc:
        raise RuntimeError('langfuse ingestion HTTP %s' % exc.code) from None
    if body.get('errors'):
        raise RuntimeError('langfuse ingestion rejected the score')


def _prompt_path():
    return os.environ.get('JUDGE_PROMPT_PATH') or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'reviewer_judge_prompt.txt'
    )


def _as_text(value):
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    return json.dumps(value, default=str)


def newest_first(traces):
    """Newest trace first, whatever order the API returned; traces without a timestamp go last."""
    stamped = [t for t in traces if isinstance(t, dict) and t.get('timestamp')]
    bare = [t for t in traces if isinstance(t, dict) and not t.get('timestamp')]
    return sorted(stamped, key=lambda t: str(t['timestamp']), reverse=True) + bare


def _lf_get(path):
    host = os.environ.get('LANGFUSE_HOST', 'https://us.cloud.langfuse.com').rstrip('/')
    token = base64.b64encode(
        (os.environ['LANGFUSE_PUBLIC_KEY'] + ':' + os.environ['LANGFUSE_SECRET_KEY']).encode()
    ).decode()
    req = urllib.request.Request(host + path, headers={'Authorization': 'Basic ' + token})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode('utf-8') or '{}')


def fetch_langfuse_material(session_id):
    """Trace input/output, all verdict observations, and a short list of other observations."""
    listing = _lf_get('/api/public/traces?' + urllib.parse.urlencode(
        {'sessionId': session_id, 'limit': 20, 'orderBy': TRACE_ORDER}))
    inputs, outputs, observations, verdicts = [], [], [], []
    for trace in newest_first(listing.get('data') or [])[:5]:
        tid = trace.get('id')
        full = _lf_get('/api/public/traces/' + urllib.parse.quote(tid)) if tid else trace
        inputs.append(_as_text(full.get('input')))
        outputs.append(_as_text(full.get('output')))
        others = []
        for obs in full.get('observations') or []:
            item = {
                'name': obs.get('name') or '',
                'type': obs.get('type') or '',
                'input': _as_text(obs.get('input')),
                'output': _as_text(obs.get('output')),
                'startTime': obs.get('startTime') or '',
            }
            if not has_content(item):
                continue
            (verdicts if item['name'] == VERDICT_TOOL else others).append(item)
        observations.extend(others[:8])
    return {
        'input': '\n\n'.join(part for part in inputs if part),
        'output': '\n\n'.join(part for part in outputs if part),
        'observations': observations,
        'verdicts': verdicts,
    }


def main():
    if not judge_enabled():
        print('judge_calls=0 judge_tokens=0 reason=judge_disabled')
        return 0
    model = os.environ.get('JUDGE_MODEL', '').strip()
    with open(_prompt_path()) as fh:
        prompt = fh.read()
    if not model or not os.environ.get('OPENROUTER_API_KEY'):
        print('judge_calls=0 judge_tokens=0 reason=judge_not_configured')
        return 0
    now = datetime.datetime.now(datetime.timezone.utc)
    conn = connect('obs-judge')
    try:
        ensure_schema(conn)
        conn.commit()
        sessions = load_run_sessions(conn)
        state = load_judge_state(conn)

        def upsert(key, answer):
            push_langfuse(key, answer)
            record_judge(conn, key, answer)
            conn.commit()

        def on_failure(key, rec):
            record_judge_failure(conn, key, rec)
            conn.commit()

        def fetch(session):
            return fetch_langfuse_material(session['session_id'])

        calls, tokens = apply_judge(
            sessions, state, prompt, model, now, complete_openrouter, upsert,
            fetch=fetch, on_failure=on_failure)
    finally:
        conn.close()
    print('judge_calls=%d judge_tokens=%d' % (calls, tokens))
    return 0


if __name__ == '__main__':
    sys.exit(main())
