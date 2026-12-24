#!/usr/bin/env python3
"""Print the SQL that restricts the board UI's database role, checks it, and lets it sign in.

    python3 -I ui_db_role.py --password-file /opt/obs/ui-db.password \
      | docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q'

Output, run as the stack role (a superuser):
1. obs_ui loses LOGIN (committed on its own), then its open sessions end;
2. one transaction: the role block of ingest/schema.py in deploy mode (restrict,
   then check effective privileges including PUBLIC's; any problem raises
   "obs_ui refused: ..."), then ALTER ROLE ... LOGIN PASSWORD with a SCRAM-SHA-256
   verifier, then COMMIT.
So obs_ui signs in again only when the check passed in the same transaction. With
ON_ERROR_STOP, psql exits non-zero on a refusal and deploy-pull.sh keeps the ui down.
The plain password is read from the file and never printed, so it does not reach
psql history, the process list, or the Postgres log.

Pre-deploy step for PUBLIC (other roles may depend on it, so the deploy never changes it):
    --audit            read-only: login roles other than obs_ui, the databases they can
                       connect to and their open sessions;
    --restrict-public  REVOKE CONNECT, TEMPORARY FROM PUBLIC on every other database and
                       TEMPORARY on this one. Run it only after the audit shows no one
                       depends on them.
Standard library only; no database driver needed on the host.
"""
import argparse
import base64
import hashlib
import hmac
import os
import re
import secrets
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from schema import UI_LOGIN_OFF_SQL, UI_ROLE, ui_role_sql  # noqa: E402

ITERATIONS = 4096
PASSWORD = re.compile(r'^[A-Za-z0-9_-]{32,}$')


def scram_verifier(password, salt=None, iterations=ITERATIONS):
    """The verifier Postgres stores for password_encryption = scram-sha-256."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    b64 = lambda raw: base64.b64encode(raw).decode('ascii')  # noqa: E731
    return 'SCRAM-SHA-256$%d:%s$%s:%s' % (iterations, b64(salt), b64(stored_key), b64(server_key))


def read_password(path):
    with open(path) as fh:
        value = fh.read().strip()
    if not PASSWORD.match(value):
        raise ValueError('password file is malformed')
    return value


def role_sql(password):
    verifier = scram_verifier(password)
    # The verifier is base64 plus '$:' only, so it cannot close the literal.
    assert "'" not in verifier
    return '%s;\nBEGIN;\n%s;\nALTER ROLE %s WITH LOGIN PASSWORD \'%s\';\nCOMMIT;\n' % (
        UI_LOGIN_OFF_SQL.strip(), ui_role_sql(wait=True).strip(), UI_ROLE, verifier)


AUDIT_SQL = """\\echo Login roles that are not superusers (%(role)s excluded), per database:
SELECT r.rolname AS role, d.datname AS database,
       has_database_privilege(r.oid, d.oid, 'CONNECT') AS can_connect,
       has_database_privilege(r.oid, d.oid, 'TEMPORARY') AS can_temp,
       EXISTS (SELECT 1 FROM aclexplode(d.datacl) a WHERE a.grantee = r.oid AND a.privilege_type = 'CONNECT') AS own_connect_grant,
       d.datname <> current_database() AND has_database_privilege(r.oid, d.oid, 'CONNECT')
         AND NOT EXISTS (SELECT 1 FROM aclexplode(d.datacl) a WHERE a.grantee = r.oid AND a.privilege_type = 'CONNECT')
         AS loses_connect
FROM pg_roles r CROSS JOIN pg_database d
WHERE r.rolcanlogin AND NOT r.rolsuper AND r.rolname <> '%(role)s' AND d.datallowconn
ORDER BY 1, 2;
\\echo Open sessions per role and database:
SELECT usename AS role, datname AS database, count(*) AS sessions
FROM pg_stat_activity WHERE backend_type = 'client backend' GROUP BY 1, 2 ORDER BY 1, 2;
""" % {'role': UI_ROLE}

RESTRICT_PUBLIC_SQL = """DO $obs_public$
DECLARE
  d record;
BEGIN
  FOR d IN SELECT datname FROM pg_database WHERE datallowconn AND datname <> current_database() LOOP
    EXECUTE format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', d.datname);
  END LOOP;
  EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
END
$obs_public$;
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--password-file')
    mode.add_argument('--audit', action='store_true', help='print the read-only pre-deploy audit')
    mode.add_argument('--restrict-public', action='store_true', help='print the PUBLIC revokes (after the audit)')
    args = ap.parse_args(argv)
    if args.audit:
        sys.stdout.write(AUDIT_SQL)
        return 0
    if args.restrict_public:
        sys.stdout.write(RESTRICT_PUBLIC_SQL)
        return 0
    try:
        password = read_password(args.password_file)
    except (OSError, ValueError) as exc:
        sys.stderr.write('ui_db_role: cannot use the password file (%s)\n' % exc.__class__.__name__)
        return 2
    sys.stdout.write(role_sql(password))
    return 0


if __name__ == '__main__':
    sys.exit(main())
