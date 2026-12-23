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
-- Exact label list as a JSON array. `labels` stays comma-joined for the Metabase cards,
-- but a label that contains a comma reads as two there. The board reads this one.
ALTER TABLE IF EXISTS issues ADD COLUMN IF NOT EXISTS labels_json jsonb;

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

# Database role of the board UI service. It may only read the five tables the
# board shows, starts every transaction read-only, and cannot connect to the
# Metabase database (CONNECT is revoked from PUBLIC there; Metabase itself signs in
# as the stack role, a superuser, which CONNECT does not limit). The role is created
# NOLOGIN; ingest/infra/ui_db_role.py gives it LOGIN and a password on the host.
# Runs with every migration so a new table gets its grant and a stray grant goes
# away, but it only writes the catalog when something differs. A connection that
# cannot manage roles (not the stack role) skips it with a notice. Services take the
# lock without waiting (another transaction is already applying it); the host
# script waits for it.
UI_ROLE = 'obs_ui'
UI_READ_TABLES = ('issues', 'prs', 'milestones', 'ingest_log', 'board_signal')
UI_CONNECTION_LIMIT = 30
UI_ROLE_SETTINGS = ('default_transaction_read_only=on', 'statement_timeout=10s', 'idle_in_transaction_session_timeout=30s')

_UI_ROLE_TEMPLATE = """
DO $obs_ui$
DECLARE
  rid oid;
  rel record;
  wanted text[] := ARRAY[%(settings)s];
  have_settings text[];
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND (rolsuper OR rolcreaterole)) THEN
    RAISE NOTICE 'obs_ui role skipped: this connection cannot manage roles';
    RETURN;
  END IF;
  %(lock)s
  SELECT oid INTO rid FROM pg_roles WHERE rolname = '%(role)s';
  IF rid IS NULL THEN
    CREATE ROLE %(role)s NOLOGIN;
    SELECT oid INTO rid FROM pg_roles WHERE rolname = '%(role)s';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE oid = rid AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                 AND NOT rolreplication AND NOT rolbypassrls AND NOT rolinherit AND rolconnlimit = %(limit)d) THEN
    ALTER ROLE %(role)s NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT %(limit)d;
  END IF;
  SELECT setconfig INTO have_settings FROM pg_db_role_setting WHERE setrole = rid AND setdatabase = 0;
  IF NOT coalesce(have_settings @> wanted AND have_settings <@ wanted, false) THEN
    ALTER ROLE %(role)s RESET ALL;
    ALTER ROLE %(role)s SET default_transaction_read_only = on;
    ALTER ROLE %(role)s SET statement_timeout = '10s';
    ALTER ROLE %(role)s SET idle_in_transaction_session_timeout = '30s';
  END IF;
  IF NOT has_database_privilege(rid, current_database(), 'CONNECT') THEN
    EXECUTE format('GRANT CONNECT ON DATABASE %%I TO %(role)s', current_database());
  END IF;
  IF NOT has_schema_privilege(rid, 'public', 'USAGE') THEN
    GRANT USAGE ON SCHEMA public TO %(role)s;
  END IF;
  IF has_schema_privilege(rid, 'public', 'CREATE') THEN
    REVOKE CREATE ON SCHEMA public FROM %(role)s;
  END IF;
  FOR rel IN SELECT c.oid, c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p', 'f', 'S') LOOP
    IF rel.relkind = 'S' THEN
      IF has_sequence_privilege(rid, rel.oid, 'USAGE,SELECT,UPDATE') THEN
        EXECUTE format('REVOKE ALL ON SEQUENCE public.%%I FROM %(role)s', rel.relname);
      END IF;
    ELSIF rel.relname = ANY (ARRAY[%(tables)s]) THEN
      IF has_table_privilege(rid, rel.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') THEN
        EXECUTE format('REVOKE ALL ON public.%%I FROM %(role)s', rel.relname);
      END IF;
      IF NOT has_table_privilege(rid, rel.oid, 'SELECT') THEN
        EXECUTE format('GRANT SELECT ON public.%%I TO %(role)s', rel.relname);
      END IF;
    ELSIF has_table_privilege(rid, rel.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') THEN
      EXECUTE format('REVOKE ALL ON public.%%I FROM %(role)s', rel.relname);
    END IF;
  END LOOP;
  IF current_database() <> 'metabase' AND EXISTS (SELECT 1 FROM pg_database WHERE datname = 'metabase')
     AND has_database_privilege(rid, 'metabase', 'CONNECT') THEN
    REVOKE CONNECT ON DATABASE metabase FROM PUBLIC;
    REVOKE ALL ON DATABASE metabase FROM %(role)s;
  END IF;
EXCEPTION WHEN insufficient_privilege THEN
  RAISE NOTICE 'obs_ui role not fully applied: %%', SQLERRM;
END
$obs_ui$
"""

_TRY_LOCK = """IF NOT pg_try_advisory_xact_lock(hashtext('obs_ui_role')) THEN
    RAISE NOTICE 'obs_ui role skipped: another transaction is applying it';
    RETURN;
  END IF;"""
_WAIT_LOCK = "PERFORM pg_advisory_xact_lock(hashtext('obs_ui_role'));"


def ui_role_sql(wait=False):
    """The role block. wait=True blocks on the lock (host script); False skips when busy."""
    return _UI_ROLE_TEMPLATE % {
        'role': UI_ROLE,
        'limit': UI_CONNECTION_LIMIT,
        'tables': ', '.join("'%s'" % t for t in UI_READ_TABLES),
        'settings': ', '.join("'%s'" % s for s in UI_ROLE_SETTINGS),
        'lock': _WAIT_LOCK if wait else _TRY_LOCK,
    }


UI_ROLE_SQL = ui_role_sql()


def apply_extra_schema(cur):
    """psycopg2 executes one statement at a time. The role block is one statement.

    EXTRA_SCHEMA is split on ';', so its comments must not contain one.
    """
    for stmt in EXTRA_SCHEMA.split(';'):
        sql = stmt.strip()
        if sql:
            cur.execute(sql)
    cur.execute(UI_ROLE_SQL)
