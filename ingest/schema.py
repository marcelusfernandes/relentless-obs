"""Tables added for the on-host event-driven ingest.

Created with IF NOT EXISTS so an existing Postgres volume picks them up
without a re-init. The Metabase init script does not create these.
"""
import sys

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

# Database role of the board UI service (obs_ui). It may only read the tables in
# UI_READ_TABLES and starts every transaction read-only. One DO block does two things:
# 1. Restrict: create the role NOLOGIN if absent, reset its attributes and settings,
#    drop its group memberships (a member can SET ROLE even with NOINHERIT) and every
#    privilege granted to it directly, except CONNECT on this database, USAGE on
#    schema public and SELECT on the five tables, which it grants. Writes the catalog
#    only when something differs.
# 2. Check the role's effective privileges, including what PUBLIC grants: no write
#    anywhere, no read outside the five tables, no CREATE or TEMPORARY, no CONNECT to
#    another database (Metabase's included), no owned objects, no executable SECURITY
#    DEFINER function, no foreign server, no large object.
# Two modes:
# - service (check_ui_role, after every service's migration, in its own transaction):
#   skips when another transaction holds the lock or when the connection cannot
#   manage roles. When the check fails, the role loses LOGIN and its sessions end;
#   a WARNING names the problems. Privileges obs_ui passed on to other roles (a
#   REVOKE that would need CASCADE, SQLSTATE 2BP01) are left in place and count as
#   a problem. If the block itself errors, sign-in is turned off in a separate,
#   verified statement. The common migration (apply_extra_schema), the webhook and
#   the ingest never fail because of this role (A12).
# - deploy (ingest/infra/ui_db_role.py on the host): waits for the lock and raises
#   "obs_ui refused: <problems>" instead, so the transaction that would give the role
#   LOGIN rolls back and deploy-pull.sh does not start the ui.
# PUBLIC's own privileges are never changed here (other roles may depend on them);
# ui_db_role.py --audit and --restrict-public are the pre-deploy step for that.
UI_ROLE = 'obs_ui'
# ui_dashboard is a view of aggregates over runs, prs, issues and scores (ingest/ingest.py).
UI_READ_TABLES = ('issues', 'prs', 'milestones', 'ingest_log', 'board_signal', 'ui_dashboard', 'ui_delivery')
UI_CONNECTION_LIMIT = 30
UI_ROLE_SETTINGS = ('default_transaction_read_only=on', 'statement_timeout=10s', 'idle_in_transaction_session_timeout=30s')
UI_ROLE_LOCK = "hashtext('obs_ui_role')"
UI_REFUSED = 'obs_ui refused'

_USER_SCHEMA = "n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_(toast|temp_)'"

_UI_ROLE_TEMPLATE = """
DO $obs_ui$
DECLARE
  rid oid;
  rel record;
  wanted text[] := ARRAY[%(settings)s];
  have_settings text[];
  problems text[] := '{}';
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND (rolsuper OR rolcreaterole)) THEN
    %(cannot_manage)s
  END IF;
  %(lock)s
  BEGIN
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
    IF EXISTS (SELECT 1 FROM pg_db_role_setting WHERE setrole = rid AND setdatabase <> 0) THEN
      FOR rel IN SELECT d.datname FROM pg_db_role_setting s JOIN pg_database d ON d.oid = s.setdatabase
                 WHERE s.setrole = rid LOOP
        EXECUTE format('ALTER ROLE %(role)s IN DATABASE %%I RESET ALL', rel.datname);
      END LOOP;
    END IF;
    FOR rel IN SELECT roleid::regrole::text AS grp, grantor::regrole::text AS grantor
               FROM pg_auth_members WHERE member = rid LOOP
      EXECUTE format('REVOKE %%s FROM %(role)s GRANTED BY %%s', rel.grp, rel.grantor);
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_database d, aclexplode(d.datacl) a
               WHERE d.datname = current_database() AND a.grantee = rid AND a.privilege_type <> 'CONNECT') THEN
      EXECUTE format('REVOKE CREATE, TEMPORARY ON DATABASE %%I FROM %(role)s', current_database());
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_database d, aclexplode(d.datacl) a
                   WHERE d.datname = current_database() AND a.grantee = rid AND a.privilege_type = 'CONNECT') THEN
      EXECUTE format('GRANT CONNECT ON DATABASE %%I TO %(role)s', current_database());
    END IF;
    FOR rel IN SELECT d.datname FROM pg_database d
               WHERE d.datname <> current_database() AND EXISTS (SELECT 1 FROM aclexplode(d.datacl) a WHERE a.grantee = rid) LOOP
      EXECUTE format('REVOKE ALL ON DATABASE %%I FROM %(role)s', rel.datname);
    END LOOP;
    FOR rel IN SELECT n.nspname FROM pg_namespace n
               WHERE %(user_schema)s AND EXISTS (SELECT 1 FROM aclexplode(n.nspacl) a WHERE a.grantee = rid
                                                 AND NOT (n.nspname = 'public' AND a.privilege_type = 'USAGE')) LOOP
      EXECUTE format('REVOKE ALL ON SCHEMA %%I FROM %(role)s', rel.nspname);
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM pg_namespace n, aclexplode(n.nspacl) a
                   WHERE n.nspname = 'public' AND a.grantee = rid AND a.privilege_type = 'USAGE') THEN
      GRANT USAGE ON SCHEMA public TO %(role)s;
    END IF;
    FOR rel IN SELECT c.oid, n.nspname, c.relname, c.relkind, c.relacl,
                      (n.nspname = 'public' AND c.relkind <> 'S' AND c.relname = ANY (ARRAY[%(tables)s])) AS board
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE %(user_schema)s AND c.relkind IN ('r', 'v', 'm', 'p', 'f', 'S') LOOP
      IF EXISTS (SELECT 1 FROM aclexplode(rel.relacl) a WHERE a.grantee = rid AND NOT (rel.board AND a.privilege_type = 'SELECT'))
         OR EXISTS (SELECT 1 FROM pg_attribute t, aclexplode(t.attacl) a WHERE t.attrelid = rel.oid AND a.grantee = rid) THEN
        EXECUTE format('REVOKE ALL ON %%s %%I.%%I FROM %(role)s',
                       CASE WHEN rel.relkind = 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, rel.nspname, rel.relname);
      END IF;
      IF rel.board AND NOT EXISTS (SELECT 1 FROM pg_class c, aclexplode(c.relacl) a
                                   WHERE c.oid = rel.oid AND a.grantee = rid AND a.privilege_type = 'SELECT') THEN
        EXECUTE format('GRANT SELECT ON %%I.%%I TO %(role)s', rel.nspname, rel.relname);
      END IF;
    END LOOP;
    FOR rel IN SELECT p.oid::regprocedure::text AS fn FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
               WHERE %(user_schema)s AND EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = rid) LOOP
      EXECUTE format('REVOKE ALL ON FUNCTION %%s FROM %(role)s', rel.fn);
    END LOOP;
  %(restrict_handler)s
  END;

  -- Effective privileges, PUBLIC included (has_*_privilege counts it).
  IF EXISTS (SELECT 1 FROM pg_roles WHERE oid = rid AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)) THEN
    problems := problems || 'role attributes'::text;
  END IF;
  FOR rel IN SELECT roleid::regrole::text AS grp FROM pg_auth_members WHERE member = rid LOOP
    problems := problems || ('member of ' || rel.grp);
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_class WHERE relowner = rid) OR EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner = rid)
     OR EXISTS (SELECT 1 FROM pg_proc WHERE proowner = rid) OR EXISTS (SELECT 1 FROM pg_type WHERE typowner = rid)
     OR EXISTS (SELECT 1 FROM pg_database WHERE datdba = rid) OR EXISTS (SELECT 1 FROM pg_largeobject_metadata WHERE lomowner = rid) THEN
    problems := problems || 'owns objects'::text;
  END IF;
  IF has_database_privilege(rid, current_database(), 'CREATE') THEN
    problems := problems || 'CREATE on this database'::text;
  END IF;
  IF has_database_privilege(rid, current_database(), 'TEMPORARY') THEN
    problems := problems || 'TEMPORARY on this database'::text;
  END IF;
  FOR rel IN SELECT datname FROM pg_database
             WHERE datallowconn AND datname <> current_database() AND has_database_privilege(rid, oid, 'CONNECT')
             ORDER BY datname LOOP
    problems := problems || ('CONNECT on database ' || rel.datname);
  END LOOP;
  FOR rel IN SELECT n.nspname FROM pg_namespace n WHERE %(user_schema)s AND has_schema_privilege(rid, n.oid, 'CREATE') LOOP
    problems := problems || ('CREATE on schema ' || rel.nspname);
  END LOOP;
  FOR rel IN SELECT c.oid, c.relkind, format('%%I.%%I', n.nspname, c.relname) AS name,
                    (n.nspname = 'public' AND c.relkind <> 'S' AND c.relname = ANY (ARRAY[%(tables)s])) AS board
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE %(user_schema)s AND c.relkind IN ('r', 'v', 'm', 'p', 'f', 'S') ORDER BY 3 LOOP
    IF rel.relkind = 'S' THEN
      IF has_sequence_privilege(rid, rel.oid, 'USAGE,SELECT,UPDATE') THEN
        problems := problems || ('sequence ' || rel.name);
      END IF;
    ELSE
      IF has_table_privilege(rid, rel.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
         OR has_any_column_privilege(rid, rel.oid, 'INSERT,UPDATE,REFERENCES') THEN
        problems := problems || ('write on ' || rel.name);
      END IF;
      IF NOT rel.board AND has_any_column_privilege(rid, rel.oid, 'SELECT') THEN
        problems := problems || ('read on ' || rel.name);
      END IF;
    END IF;
  END LOOP;
  FOR rel IN SELECT p.oid::regprocedure::text AS fn FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE %(user_schema)s AND p.prosecdef AND has_function_privilege(rid, p.oid, 'EXECUTE') LOOP
    problems := problems || ('security definer function ' || rel.fn);
  END LOOP;
  FOR rel IN SELECT srvname FROM pg_foreign_server WHERE has_server_privilege(rid, oid, 'USAGE') LOOP
    problems := problems || ('foreign server ' || rel.srvname);
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_largeobject_metadata m, aclexplode(m.lomacl) a WHERE a.grantee IN (rid, 0)) THEN
    problems := problems || 'large objects'::text;
  END IF;
  IF cardinality(problems) > 0 THEN
    %(on_problems)s
  END IF;
END
$obs_ui$
"""

_SERVICE = {
    'cannot_manage': "RAISE WARNING 'obs_ui role skipped: this connection cannot manage roles';\n    RETURN;",
    'lock': """IF NOT pg_try_advisory_xact_lock(%s) THEN
    RAISE NOTICE 'obs_ui role skipped: another transaction is applying it';
    RETURN;
  END IF;""" % UI_ROLE_LOCK,
    'restrict_handler': """EXCEPTION WHEN insufficient_privilege OR SQLSTATE '2BP01' THEN
    -- Never CASCADE: other roles' privileges stay. The check below finds what is left.
    RAISE WARNING 'obs_ui restrictions not applied: %%', SQLERRM;
    SELECT oid INTO rid FROM pg_roles WHERE rolname = '%s';
    IF rid IS NULL THEN
      RETURN;
    END IF;""" % UI_ROLE,
    'on_problems': """BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE oid = rid AND rolcanlogin) THEN
        ALTER ROLE %(role)s NOLOGIN;
      END IF;
      -- Every time, not only the first: a session that got in before NOLOGIN committed ends here.
      PERFORM pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '%(role)s' AND pid <> pg_backend_pid();
    EXCEPTION WHEN insufficient_privilege THEN
      RAISE WARNING 'obs_ui sign-in could not be disabled: %%', SQLERRM;
    END;
    RAISE WARNING 'obs_ui cannot sign in until fixed: %%', array_to_string(problems, ', ');""",
}
_DEPLOY = {
    'cannot_manage': "RAISE EXCEPTION '%s: this connection cannot manage roles';" % UI_REFUSED,
    'lock': 'PERFORM pg_advisory_xact_lock(%s);' % UI_ROLE_LOCK,
    'restrict_handler': """EXCEPTION WHEN SQLSTATE '2BP01' THEN
    RAISE EXCEPTION '%s: it granted its privileges on to other roles; revoke those grants by hand (%%)', SQLERRM;""" % UI_REFUSED,
    'on_problems': "RAISE EXCEPTION '%s: %%', array_to_string(problems, ', ');" % UI_REFUSED,
}

# Deploy only, before the role block, as two committed statements: obs_ui loses LOGIN,
# then (once that is committed, so nobody can sign in again) its open sessions end.
# It stays NOLOGIN until the transaction that checks it gives LOGIN back.
UI_LOGIN_OFF_SQL = """
DO $obs_ui_off$
BEGIN
  PERFORM pg_advisory_xact_lock(%(lock)s);
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '%(role)s' AND rolcanlogin) THEN
    ALTER ROLE %(role)s NOLOGIN;
  END IF;
END
$obs_ui_off$;
DO $obs_ui_end$
BEGIN
  PERFORM pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '%(role)s' AND pid <> pg_backend_pid();
END
$obs_ui_end$
""" % {'role': UI_ROLE, 'lock': UI_ROLE_LOCK}


def ui_role_sql(wait=False):
    """The role block. wait=False: service mode (skip when busy, disable LOGIN on a
    failed check). wait=True: deploy mode (wait for the lock, raise on any problem)."""
    mode = _DEPLOY if wait else _SERVICE
    values = {
        'role': UI_ROLE,
        'limit': UI_CONNECTION_LIMIT,
        'tables': ', '.join("'%s'" % t for t in UI_READ_TABLES),
        'settings': ', '.join("'%s'" % s for s in UI_ROLE_SETTINGS),
        'user_schema': _USER_SCHEMA,
    }
    parts = {k: (v % values if '%(role)s' in v else v) for k, v in mode.items()}
    return _UI_ROLE_TEMPLATE % dict(values, **parts)


UI_ROLE_SQL = ui_role_sql()

# Services only, when the role block itself failed: no lock (it must not wait), two
# committed statements like UI_LOGIN_OFF_SQL, then a read-back.
UI_SERVICE_LOGIN_OFF = (
    "DO $obs_ui_off$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '%(role)s' AND rolcanlogin) THEN "
    "ALTER ROLE %(role)s NOLOGIN; END IF; END $obs_ui_off$" % {'role': UI_ROLE},
    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE usename = '%s' AND pid <> pg_backend_pid()" % UI_ROLE,
)
UI_CAN_LOGIN_SQL = "SELECT rolcanlogin FROM pg_roles WHERE rolname = '%s'" % UI_ROLE


def apply_extra_schema(cur):
    """The common migration only. psycopg2 executes one statement at a time.

    EXTRA_SCHEMA is split on ';', so its comments must not contain one. The obs_ui
    role is not touched here (see check_ui_role).
    """
    for stmt in EXTRA_SCHEMA.split(';'):
        sql = stmt.strip()
        if sql:
            cur.execute(sql)


def _stderr(msg):
    sys.stderr.write(msg + '\n')


def _error_code(exc):
    return getattr(exc, 'pgcode', None) or type(exc).__name__


def ui_login_off(conn, log=_stderr):
    """Turn obs_ui sign-in off and end its sessions, then read it back. Never raises.

    Returns True when obs_ui cannot sign in afterwards (or does not exist)."""
    try:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute(UI_SERVICE_LOGIN_OFF[0])
        conn.commit()
        with conn.cursor() as cur:
            cur.execute(UI_SERVICE_LOGIN_OFF[1])
            cur.execute(UI_CAN_LOGIN_SQL)
            row = cur.fetchone()
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log('obs_ui sign-in could not be turned off (%s); the deploy check keeps the ui stopped' % _error_code(exc))
        return False
    if row and row[0]:
        log('obs_ui sign-in is still on after turning it off')
        return False
    log('obs_ui sign-in is off')
    return True


def check_ui_role(conn, log=_stderr):
    """The obs_ui block (service mode) in its own transaction. Never raises.

    Call it after the caller's migration has committed. A failure here leaves the
    migration, the webhook and the ingest alone; the block's own WARNINGs are
    logged. When the block errors, sign-in is turned off and checked instead.
    Returns True when the block ran without error.
    """
    seen = set(conn.notices)
    try:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute(UI_ROLE_SQL)
        conn.commit()
        ok = True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log('obs_ui role check failed (%s); turning its sign-in off' % _error_code(exc))
        ok = False
    for notice in conn.notices:
        if notice not in seen and 'obs_ui' in notice:
            log(notice.strip())
    if not ok:
        ui_login_off(conn, log)
    return ok
