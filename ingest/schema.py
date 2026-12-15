"""Tables added for the on-host event-driven ingest.

Created with IF NOT EXISTS so an existing Postgres volume picks them up
without a re-init. The Metabase init script does not create these.
"""

EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS refresh_requests (
  id bigserial PRIMARY KEY,
  delivery_id text NOT NULL UNIQUE,
  event text NOT NULL,
  repo text NOT NULL,
  status text NOT NULL DEFAULT 'pending',
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  error text
);
CREATE INDEX IF NOT EXISTS refresh_requests_status_idx ON refresh_requests (status, created_at);

CREATE TABLE IF NOT EXISTS ingest_runs (
  id bigserial PRIMARY KEY,
  reason text NOT NULL,
  status text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  error text,
  request_ids bigint[] NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS ingest_cursors (
  name text PRIMARY KEY,
  cursor timestamptz NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS judge_applied (
  session_id text NOT NULL,
  prompt_sha text NOT NULL,
  model_id text NOT NULL,
  value double precision,
  comment text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (session_id, prompt_sha, model_id)
);
"""


def apply_extra_schema(cur):
    """psycopg2 executes one statement at a time."""
    for stmt in EXTRA_SCHEMA.split(';'):
        sql = stmt.strip()
        if sql:
            cur.execute(sql)
