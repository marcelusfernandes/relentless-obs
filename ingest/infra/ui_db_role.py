#!/usr/bin/env python3
"""Print the SQL that creates the board UI's database role and lets it sign in.

    python3 -I ui_db_role.py --password-file /opt/obs/ui-db.password \
      | docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q'

The output is the role block from ingest/schema.py (SELECT on the five board
tables only, read-only transactions, no access to the Metabase database) and an
ALTER ROLE ... LOGIN PASSWORD with a SCRAM-SHA-256 verifier. The plain password
is read from the file and never printed, so it does not reach psql history,
the process list, or the Postgres log. Runs as the stack role (a superuser).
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

from schema import UI_ROLE, ui_role_sql  # noqa: E402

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
    return '%s;\nALTER ROLE %s WITH LOGIN PASSWORD \'%s\';\n' % (ui_role_sql(wait=True).strip(), UI_ROLE, verifier)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--password-file', required=True)
    args = ap.parse_args(argv)
    try:
        password = read_password(args.password_file)
    except (OSError, ValueError) as exc:
        sys.stderr.write('ui_db_role: cannot use the password file (%s)\n' % exc.__class__.__name__)
        return 2
    sys.stdout.write(role_sql(password))
    return 0


if __name__ == '__main__':
    sys.exit(main())
