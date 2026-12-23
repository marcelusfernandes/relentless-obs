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
  attempts int NOT NULL DEFAULT 0,
  next_retry_at timestamptz,
  status text NOT NULL DEFAULT 'applied',
  error text,
  PRIMARY KEY (session_id, prompt_sha, model_id)
);
ALTER TABLE judge_applied ADD COLUMN IF NOT EXISTS attempts int NOT NULL DEFAULT 0;
ALTER TABLE judge_applied ADD COLUMN IF NOT EXISTS next_retry_at timestamptz;
ALTER TABLE judge_applied ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'applied';
ALTER TABLE judge_applied ADD COLUMN IF NOT EXISTS error text;

-- Board UI. New columns only, so the Metabase cards over `issues` keep working.
-- IF EXISTS: on a fresh volume ingest.py creates `issues` first and applies this again.
ALTER TABLE IF EXISTS issues ADD COLUMN IF NOT EXISTS milestone_number int;
ALTER TABLE IF EXISTS issues ADD COLUMN IF NOT EXISTS updated_at timestamptz;

CREATE TABLE IF NOT EXISTS milestones (
  repo text NOT NULL,
  milestone_number int NOT NULL,
  title text,
  description text,
  state text,
  due_on timestamptz,
  open_issues int,
  closed_issues int,
  url text,
  updated_at timestamptz,
  PRIMARY KEY (repo, milestone_number)
);

CREATE TABLE IF NOT EXISTS board_signal (
  repo text PRIMARY KEY,
  fingerprint text NOT NULL,
  changed_at timestamptz NOT NULL DEFAULT now()
);
"""


def apply_extra_schema(cur):
    """psycopg2 executes one statement at a time."""
    for stmt in EXTRA_SCHEMA.split(';'):
        sql = stmt.strip()
        if sql:
            cur.execute(sql)
