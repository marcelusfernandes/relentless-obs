"""LLM judge for closed sessions only.

Call contract:
  apply_judge(...) calls `complete` only for sessions that are judge-eligible
  and whose (session_id, prompt sha256, model id) key is not already stored.
  `upsert` runs only after `complete` returns. If `complete` raises, nothing
  is written.

The model id is JUDGE_MODEL. When it or OPENROUTER_API_KEY is unset this
process prints judge_calls=0 judge_tokens=0 and does not make an HTTP call.
score_dogfood.py does not import this module.
"""
import base64
import datetime
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

try:
    from eligibility import judge_eligible, judge_key, prompt_sha256
except ImportError:
    from scorer.eligibility import judge_eligible, judge_key, prompt_sha256

try:
    from ingest.store import connect, ensure_schema, load_judge_keys, load_run_sessions, record_judge
except ImportError:
    from store import connect, ensure_schema, load_judge_keys, load_run_sessions, record_judge

JUDGE_NS = uuid.UUID('b8c1d2e3-4f50-4a6b-9c7d-0e1f2a3b4c5d')
SCORE_NAME = 'reviewer_review_quality'


def judge_score_id(key):
    return str(uuid.uuid5(JUDGE_NS, '|'.join(key)))


def apply_judge(sessions, done, prompt, model_id, now, complete, upsert, idle_s=None):
    """Return (calls, tokens). `done` is a set of judge keys, mutated on success."""
    if idle_s is None:
        idle_s = int(os.environ.get('JUDGE_IDLE_SECONDS', '600'))
    sha = prompt_sha256(prompt)
    calls = 0
    tokens = 0
    for session in sessions:
        if not judge_eligible(
            session.get('pr_state'),
            bool(session.get('pr_merged')),
            session.get('last_observation_at'),
            now,
            idle_s=idle_s,
        ):
            continue
        key = judge_key(session['session_id'], sha, model_id)
        if key in done:
            continue
        answer = complete(session, prompt, model_id)
        upsert(key, answer)
        done.add(key)
        calls += 1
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
            {'role': 'user', 'content': json.dumps({
                'session_id': session.get('session_id'),
                'pr_state': session.get('pr_state'),
                'last_observation_at': _stamp(session.get('last_observation_at')),
            })},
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


def main():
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
        done = load_judge_keys(conn)

        def upsert(key, answer):
            push_langfuse(key, answer)
            record_judge(conn, key, answer)
            conn.commit()

        calls, tokens = apply_judge(sessions, done, prompt, model, now, complete_openrouter, upsert)
    finally:
        conn.close()
    print('judge_calls=%d judge_tokens=%d' % (calls, tokens))
    return 0


if __name__ == '__main__':
    sys.exit(main())
