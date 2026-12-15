#!/usr/bin/env python3
"""Idempotent Metabase bootstrap: admin user, Postgres data source, SQL questions, 2 dashboards. Reads creds from the environment (see .env.example)."""
import json, os, sys, time, urllib.error, urllib.request

env = os.environ
BASE = sys.argv[1].rstrip('/')
EMAIL, PW = env['MB_ADMIN_EMAIL'], env['MB_ADMIN_PASSWORD']
TOKEN = None

def api(method, path, body=None, auth=True, ok404=False):
    h = {'Content-Type': 'application/json'}
    if auth and TOKEN: h['X-Metabase-Session'] = TOKEN
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            t = r.read().decode(); return json.loads(t) if t else None
    except urllib.error.HTTPError as e:
        if ok404 and e.code == 404: return None
        raise SystemExit('%s %s -> %s %s' % (method, path, e.code, e.read().decode()[:400]))

props = api('GET', '/api/session/properties', auth=False)
if props.get('setup-token'):
    api('POST', '/api/setup', {'token': props['setup-token'], 'user': {'email': EMAIL, 'password': PW, 'first_name': env.get('MB_ADMIN_FIRST_NAME', 'Admin'), 'last_name': env.get('MB_ADMIN_LAST_NAME', 'User'), 'site_name': 'Relentless Cloud'},
        'prefs': {'site_name': 'Relentless Cloud — Observabilidade de Entrega', 'site_locale': 'pt', 'allow_tracking': False}}, auth=False)
    print('setup done')
TOKEN = api('POST', '/api/session', {'username': EMAIL, 'password': PW}, auth=False)['id']

# data source
dbs = api('GET', '/api/database')
dbs = dbs['data'] if isinstance(dbs, dict) else dbs
db = next((d for d in dbs if d['name'] == 'Relentless Obs'), None)
details = {'host': 'postgres', 'port': 5432, 'dbname': env['PG_DB'], 'user': env['PG_USER'], 'password': env['PG_PASSWORD'], 'ssl': False}
if not db:
    db = api('POST', '/api/database', {'name': 'Relentless Obs', 'engine': 'postgres', 'details': details, 'is_full_sync': True, 'auto_run_queries': True})
DB = db['id']
api('POST', '/api/database/%d/sync_schema' % DB)

coll = api('GET', '/api/collection')
col = next((c for c in coll if c['name'] == 'Relentless Cloud'), None) or api('POST', '/api/collection', {'name': 'Relentless Cloud'})
CID = col['id']

existing = {c['name']: c for c in api('GET', '/api/card') if c.get('collection_id') == CID and not c.get('archived')}
def card(name, sql, display, viz=None, desc=None):
    body = {'name': name, 'display': display, 'collection_id': CID, 'description': desc, 'visualization_settings': viz or {},
            'dataset_query': {'type': 'native', 'database': DB, 'native': {'query': sql}}}
    if name in existing: return api('PUT', '/api/card/%d' % existing[name]['id'], body)['id']
    return api('POST', '/api/card', body)['id']

RUNS_OK = "FROM runs"
C = {}
# --- scalars
C['runs'] = card('Runs (sessões de agente)', 'SELECT count(*) AS "Runs" FROM runs', 'scalar')
C['resrate'] = card('Taxa de resolução (%)', 'SELECT round(100.0 * avg(resolved::int), 1) AS "Taxa de resolução (%)" FROM runs', 'scalar')
C['cost'] = card('Custo total (US$)', 'SELECT round(sum(cost_total)::numeric, 2) AS "Custo total (US$)" FROM runs', 'scalar')
C['cpr'] = card('Custo por resolução (US$)', 'SELECT round((sum(cost_total) / nullif(sum(resolved::int), 0))::numeric, 2) AS "Custo por resolução (US$)" FROM runs', 'scalar',
                desc='Custo total de todas as runs dividido pelas issues resolvidas (inclui custo de runs que não resolveram).')
C['ci'] = card('Retrabalho: rounds de CI (soma)', 'SELECT coalesce(sum(ci_rounds_total), 0) AS "Rounds de CI" FROM runs', 'scalar')
C['errs'] = card('Erros de tool (soma)', 'SELECT coalesce(sum(tool_error_count), 0) AS "Erros de tool" FROM runs', 'scalar')
C['cap'] = card('Runs que bateram o turn cap', 'SELECT count(*) FILTER (WHERE hit_turn_cap) AS "Turn cap" FROM runs', 'scalar')
C['turns'] = card('Turns usados (soma)', 'SELECT coalesce(sum(turns_used), 0) AS "Turns" FROM runs', 'scalar')
# --- charts
C['cost_issue'] = card('Custo por issue (US$)', "SELECT '#' || issue_number AS issue, round(cost_total::numeric, 3) AS custo FROM runs ORDER BY issue_number", 'bar',
                       {'graph.dimensions': ['issue'], 'graph.metrics': ['custo']})
C['turns_issue'] = card('Turns por issue', "SELECT '#' || issue_number AS issue, turns_used AS turns FROM runs ORDER BY issue_number", 'bar',
                        {'graph.dimensions': ['issue'], 'graph.metrics': ['turns']})
C['tools'] = card('Uso e erros por tool', "SELECT tool, sum(calls) AS chamadas, sum(errors) AS erros FROM tool_usage GROUP BY tool ORDER BY sum(calls) DESC LIMIT 15", 'bar',
                  {'graph.dimensions': ['tool'], 'graph.metrics': ['chamadas', 'erros']})
C['pr_state'] = card('PRs por estado', "SELECT CASE WHEN merged THEN 'merged' ELSE state END AS estado, count(*) AS prs FROM prs GROUP BY 1 ORDER BY 2 DESC", 'pie',
                     {'pie.dimension': 'estado', 'pie.metric': 'prs'})
C['quality'] = card('Qualidade das runs (escopo / higiene / sem turn cap)',
                    """
SELECT count(*) FILTER (WHERE scope_adherence) || ' / ' || count(scope_adherence) AS "escopo ok",
       count(*) FILTER (WHERE hygiene) || ' / ' || count(hygiene) AS "higiene ok",
       count(*) FILTER (WHERE NOT hit_turn_cap) || ' / ' || count(*) AS "sem turn cap", count(*) AS runs,
       count(*) FILTER (WHERE scope_adherence IS NULL) AS "sem PR (n/a)"
FROM runs""", 'table', desc='Escopo e higiene contam só runs com PR (score nulo = n/a, não falha).')
# --- tables
C['by_issue'] = card('Por issue: resultado, custo, turns, erros, CI e PR', """
SELECT '#' || r.issue_number || ' · ' || left(coalesce(r.issue_title, ''), 34) AS "Issue", CASE WHEN r.resolved THEN '✅ sim' ELSE '❌ não' END AS "Resolvido",
       round(r.cost_total::numeric, 2) AS "Custo US$", r.turns_used AS "Turns",
       CASE WHEN r.hit_turn_cap THEN '⚠️ ' || coalesce(r.turn_cap_role, '?') ELSE 'não' END AS "Turn cap (papel)",
       r.tool_error_count AS "Erros tool", r.ci_rounds_total AS "CI", '#' || r.pr_number AS "PR", r.pr_state AS "Estado PR",
       (SELECT string_agg('#' || x.pr_number || ' (' || CASE WHEN x.merged THEN 'merged' ELSE x.state END || ')', ', ' ORDER BY x.pr_number) FROM prs x
         WHERE x.repo = r.repo AND (x.issue_number = r.issue_number OR x.head_ref ~ ('^relentless/(issue-)?' || r.issue_number || '([^0-9]|$)'))) AS "Todos os PRs",
       replace(replace(coalesce(r.models, '-'), 'us.anthropic.', ''), 'global.anthropic.', '') AS "Modelo"
FROM runs r ORDER BY r.issue_number""", 'table', {'table.column_widths': [], 'table.pivot': False})
C['by_issue_det'] = card('Por issue: detalhes (CI, escopo, higiene, tempo, tokens)', """
SELECT '#' || r.issue_number AS "Issue", p.ci_status AS "CI do PR", CASE WHEN r.scope_adherence THEN 'ok' WHEN r.scope_adherence IS NULL THEN '-' ELSE 'violou' END AS "Escopo",
       CASE WHEN r.hygiene THEN 'ok' WHEN r.hygiene IS NULL THEN '-' ELSE 'falhou' END AS "Higiene", r.stop_reasons AS "Stop reasons", r.turn_cap_count AS "Turn caps (eventos)",
       r.duration_min AS "Duração (min)", r.n_llm_calls AS "Chamadas LLM", r.input_tokens AS "Tokens in", r.output_tokens AS "Tokens out", r.started_at AS "Início"
FROM runs r LEFT JOIN prs p ON p.repo = r.repo AND p.pr_number = r.pr_number ORDER BY r.issue_number""", 'table')
C['cap_role'] = card('Turn caps por papel', """
SELECT role AS papel, count(*) AS estouros FROM runs, unnest(string_to_array(turn_cap_role, ', ')) AS role WHERE hit_turn_cap GROUP BY 1 ORDER BY 2 DESC""", 'bar',
    {'graph.dimensions': ['papel'], 'graph.metrics': ['estouros']})
C['prs'] = card('PRs do repo (todos)', """
SELECT p.pr_number AS "PR", p.title AS "Título", p.issue_number AS "Issue", CASE WHEN p.merged THEN 'merged' ELSE p.state END AS "Estado", p.ci_status AS "CI",
       p.ci_rounds_total AS "Rounds de CI", p.changed_files AS "Arquivos", p.additions AS "+", p.deletions AS "-", p.created_at AS "Criado", p.merged_at AS "Merge", p.url AS "Link"
FROM prs p ORDER BY p.pr_number DESC""", 'table')
C['traces'] = card('Traces por run (turns, erros, custo)', """
SELECT '#' || split_part(t.session_id, '#', 2) AS "Issue", t.root_name AS "Raiz", t.turns AS "Turns", t.tool_errors AS "Erros de tool", round(t.cost::numeric, 4) AS "Custo (US$)",
       t.n_llm_calls AS "Chamadas LLM", t.started_at AS "Início", t.ended_at AS "Fim", t.trace_id AS "Trace"
FROM traces t ORDER BY t.started_at DESC, t.session_id""", 'table',
                    desc='Uma linha por fatia (trace, sessão): um trace que cruza 2 sessões aparece em cada issue com a sua parte.')
C['scores'] = card('Scores de sessão (Langfuse)', """
SELECT '#' || split_part(session_id, '#', 2) AS "Issue", name AS "Score", coalesce(value::text, string_value) AS "Valor", comment AS "Comentário", source AS "Fonte"
FROM scores WHERE subject_kind = 'session' ORDER BY split_part(session_id, '#', 2)::int, name""", 'table')
C['agents'] = card('Placar por agente (role): chamadas LLM, custo e erros', """
SELECT agent_role AS "Role", count(DISTINCT agent_id) FILTER (WHERE agent_id NOT LIKE 'legacy:%' AND agent_id <> '') AS "Agentes", sum(n_llm_calls) AS "Chamadas LLM", sum(n_tool_calls) AS "Chamadas de tool", sum(tool_errors) AS "Erros de tool",
       round(sum(cost)::numeric, 4) AS "Custo (US$)", sum(input_tokens) AS "Tokens in", sum(output_tokens) AS "Tokens out"
FROM agent_stats GROUP BY agent_role ORDER BY sum(cost) DESC""", 'table',
                 desc="Agentes = agent_ids reais; ids sintéticos 'legacy:<role>' (runs antigas sem agent_id) não entram na contagem, mas o custo sim.")
C['agent_cost'] = card('Custo por role de agente (US$)', 'SELECT agent_role AS role, round(sum(cost)::numeric, 4) AS custo FROM agent_stats GROUP BY 1 ORDER BY 2 DESC', 'bar', {'graph.dimensions': ['role'], 'graph.metrics': ['custo']})
C['agents_run'] = card('Agentes por run (role:id)', """
SELECT '#' || split_part(session_id, '#', 2) AS "Issue", agent_role AS "Role", agent_id AS "Agent ID", n_llm_calls AS "Chamadas LLM", n_tool_calls AS "Tools",
       tool_errors AS "Erros", round(cost::numeric, 4) AS "Custo (US$)", started_at AS "Início"
FROM agent_stats ORDER BY started_at DESC""", 'table')
C['ingest'] = card('Última ingestão', "SELECT to_char(ran_at AT TIME ZONE 'America/Sao_Paulo', 'DD/MM/YYYY HH24:MI') || ' (BRT)' AS \"Quando\", runs || ' runs · ' || prs || ' PRs · ' || issues || ' issues · ' || scores || ' scores · ' || observations || ' observations' AS \"Ingerido\" FROM ingest_log ORDER BY id DESC LIMIT 1", 'table')

def dashboard(name, desc, layout):
    ds = api('GET', '/api/dashboard') if False else None
    lst = api('GET', '/api/collection/%d/items?models=dashboard' % CID)
    items = lst['data'] if isinstance(lst, dict) else lst
    ex = next((d for d in items if d['name'] == name), None)
    did = ex['id'] if ex else api('POST', '/api/dashboard', {'name': name, 'description': desc, 'collection_id': CID})['id']
    dcs = [{'id': -(i + 1), 'card_id': C[k], 'row': r, 'col': c, 'size_x': w, 'size_y': h, 'parameter_mappings': [], 'visualization_settings': {}} for i, (k, c, r, w, h) in enumerate(layout)]
    api('PUT', '/api/dashboard/%d' % did, {'dashcards': dcs, 'name': name, 'description': desc})
    return did

d1 = dashboard('Visão geral — Entrega do relentless-cloud', 'Runs, resolução, custo, retrabalho e erros dos agentes no dogfood.', [
    ('runs', 0, 0, 4, 3), ('resrate', 4, 0, 4, 3), ('cost', 8, 0, 4, 3), ('cpr', 12, 0, 4, 3), ('ci', 16, 0, 4, 3), ('errs', 20, 0, 4, 3),
    ('cap', 0, 3, 4, 3), ('turns', 4, 3, 4, 3), ('cap_role', 8, 3, 8, 3), ('quality', 16, 3, 8, 3),
    ('cost_issue', 0, 6, 12, 6), ('turns_issue', 12, 6, 12, 6), ('tools', 0, 12, 24, 6), ('by_issue', 0, 18, 24, 8), ('pr_state', 0, 26, 6, 6), ('agent_cost', 6, 26, 6, 6), ('agents', 12, 26, 12, 6), ('ingest', 0, 32, 24, 3)])
d2 = dashboard('Por issue e PR', 'Tabela por issue (resultado, custo, turns, erros, CI, PR) e todos os PRs, traces e scores.', [
    ('by_issue', 0, 0, 24, 8), ('by_issue_det', 0, 8, 24, 7), ('prs', 0, 15, 24, 10), ('traces', 0, 25, 24, 7), ('scores', 0, 32, 24, 10), ('agents_run', 0, 42, 24, 8), ('ingest', 0, 50, 24, 3)])
# make overview the home page
try: api('PUT', '/api/setting/custom-homepage', {'value': True}); api('PUT', '/api/setting/custom-homepage-dashboard', {'value': d1})
except SystemExit as e: print('homepage setting skipped:', str(e)[:100])
print(json.dumps({'overview': d1, 'por_issue': d2, 'cards': len(C)}))
