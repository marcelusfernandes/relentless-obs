#!/usr/bin/env python3
"""Create (idempotently) the Langfuse LLM connection + reviewer-quality evaluator + evaluation rule.
Rule is created DISABLED unless --enable is passed. Never prints secrets.
  set -a; . ./.env; set +a
  python3 setup_reviewer_judge.py [--enable] [--sampling 1.0] [--model "$JUDGE_MODEL"]
"""
import argparse, base64, json, os, urllib.error, urllib.request

HOST = os.environ['LANGFUSE_HOST'].rstrip('/')
AUTH = base64.b64encode((os.environ['LANGFUSE_PUBLIC_KEY'] + ':' + os.environ['LANGFUSE_SECRET_KEY']).encode()).decode()
def api(method, path, body=None):
    req = urllib.request.Request(HOST + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Authorization': 'Basic ' + AUTH, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return r.status, json.loads(r.read().decode() or '{}')
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode())
        except Exception: return e.code, {'raw': 'non-json'}

PROVIDER = 'openrouter'
EVALUATOR_NAME = 'reviewer_review_quality'
RULE_NAME = 'reviewer verdict quality (relentless-cloud dogfood)'
# The shared prompt has no data slots (judge_runner sends the data as the user message); the Langfuse evaluator needs them.
PROMPT = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reviewer_judge_prompt.txt')).read() + (
    '\nVerdict tool call (input):\n<input>\n{{input}}\n</input>\n\nTool result (output):\n<output>\n{{output}}\n</output>\n')

ap = argparse.ArgumentParser(); ap.add_argument('--enable', action='store_true'); ap.add_argument('--sampling', type=float, default=1.0)
ap.add_argument('--model', default=os.environ.get('JUDGE_MODEL', '')); a = ap.parse_args()
if not a.model:
    raise SystemExit('Set JUDGE_MODEL or pass --model. No model id is hardcoded.')

key = os.environ['OPENROUTER_API_KEY']
st, d = api('PUT', '/api/public/llm-connections', {'provider': PROVIDER, 'adapter': 'openai', 'secretKey': key,
            'baseURL': 'https://openrouter.ai/api/v1', 'customModels': [a.model], 'withDefaultModels': False})
print('llm-connection upsert', st, ({k: v for k, v in d.items() if k not in ('secretKey', 'displaySecretKey')} if st < 300 else d.get('message')))
if st == 403: print('NOTE: API key cannot create LLM connections; add the OpenRouter connection in the UI (Settings > LLM Connections).')

# find or create evaluator
st, d = api('GET', '/api/public/v2/evaluators?limit=100'); print('list evaluators', st)
ev = next((e for e in d.get('data', []) if e['name'] == EVALUATOR_NAME), None)
body = {'name': EVALUATOR_NAME, 'type': 'llm_as_judge',
        'description': 'Grades whether the reviewer agent verdict is grounded in the real PR diff/CI (1=rubber-stamp ... 5=rigorous).',
        'prompt': PROMPT, 'modelConfig': {'provider': PROVIDER, 'model': a.model},
        'outputDefinition': {'dataType': 'NUMERIC', 'minValue': 1, 'maxValue': 5,
            'scoreReasoningInstructions': 'In 2-4 sentences: name the concrete evidence (files, ACs, CI) that supports the score and any defect the reviewer missed or any claim not backed by the transcript.',
            'scoreValueInstructions': 'Integer 1-5 per the rubric: 1 rubber-stamp, 3 adequate, 5 rigorous and grounded.'}}
if ev:
    st, d = api('PATCH', '/api/public/v2/evaluators/' + ev['id'], {k: v for k, v in body.items() if k != 'type'} | {'type': 'llm_as_judge'})
    print('evaluator update', st)
else:
    st, d = api('POST', '/api/public/v2/evaluators', body); print('evaluator create', st)
print(json.dumps(d)[:1200])
if st >= 300: raise SystemExit(1)
ev = d; eid = ev['id']; print('evaluator id', eid, 'variables', ev.get('variables'))
mapping = [{'variable': 'input', 'source': 'input'}, {'variable': 'output', 'source': 'output'}]
rule = {'name': RULE_NAME, 'enabled': a.enable, 'sampling': a.sampling,
        'filter': [{'type': 'stringOptions', 'column': 'type', 'operator': 'any of', 'value': ['TOOL']},
                   {'type': 'stringOptions', 'column': 'name', 'operator': 'any of', 'value': ['apply_review_verdict']}],
        'evaluatorAssignments': [{'evaluatorId': eid, 'variableMapping': mapping}]}
st, d = api('GET', '/api/public/v2/evaluation-rules?limit=100')
ex = next((r for r in d.get('data', []) if r['name'] == RULE_NAME), None) if st == 200 else None
if ex: st, d = api('PATCH', '/api/public/v2/evaluation-rules/' + ex['id'], rule); print('rule update', st)
else: st, d = api('POST', '/api/public/v2/evaluation-rules', rule); print('rule create', st)
print(json.dumps(d)[:1500])
