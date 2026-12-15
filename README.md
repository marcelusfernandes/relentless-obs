# relentless-obs

Delivery-observability pipeline for the Relentless Cloud dogfood: it pulls agent traces and scores from Langfuse and issues/PRs/CI from GitHub into Postgres, which backs a Metabase dashboard.

## Layout
- `ingest/ingest.py` – idempotent ingest: Langfuse observations (v2) and scores (v3) plus GitHub via the `gh` CLI, upserted into Postgres. Rows that are no longer produced are deleted in the same transaction.
- `ingest/run_ingest.sh` – runs the scorer, then the ingest, under a `flock` lock. It opens port 5432 to this machine's egress IP for the duration of the run and revokes it afterwards (to be removed once the pipeline runs on the instance itself). If the scorer fails, nothing is ingested.
- `ingest/setup_metabase.py <url>` – idempotent Metabase bootstrap (admin, data source, SQL cards, dashboards). `ingest/mbdump.py` dumps card results to JSON.
- `ingest/infra/` – Docker Compose (Postgres 16, Metabase, Caddy with automatic TLS), the DB init SQL, the instance bootstrap `user-data.sh` and an example least-privilege IAM policy.
- `scorer/score_dogfood.py` – computes deterministic per-session scores (resolved, turns, CI rounds, tool errors, cost, scope adherence, hygiene, prompt-injection refusal) and writes them to Langfuse with deterministic IDs, so reruns are idempotent. `scorer/setup_reviewer_judge.py` + `reviewer_judge_prompt.txt` create the LLM-as-judge evaluator.

## Required environment
All config is read from environment variables; see `.env.example` for the full list. Required for a run: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `GITHUB_REPO`, `PG_HOST`, `PG_USER`, `PG_PASSWORD`, `PG_DB`, plus `AWS_PROFILE`, `AWS_REGION`, `OBS_SG_ID` for `run_ingest.sh`. The `gh` CLI must be authenticated.

## Run
```bash
cp .env.example .env   # fill in real values locally; .env is git-ignored
pip install -r requirements.txt
./ingest/run_ingest.sh            # scorer + ingest (SKIP_SCORER=1 to skip the scorer)
python3 scorer/score_dogfood.py --dry-run
python3 ingest/setup_metabase.py "$MB_URL"
```

## Rules
No secrets, account IDs, ARNs, IPs, emails or personal names in the repo; use env vars and placeholders. CI runs a syntax check, ruff and gitleaks.
