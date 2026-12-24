"""A throwaway Postgres 16 on a Unix socket in a temp dir, for tests that need a real server.

Needs server binaries: PG_BIN, or /usr/lib/postgresql/*/bin. Without them the
caller skips, unless OBS_REQUIRE_PG_TEST=1 (CI), where it fails instead.
"""
import glob
import os
import shutil
import subprocess
import tempfile
import unittest

import psycopg2

USER = 'stack_admin'
PASSWORD = 'stack-password-placeholder-0123456789'
PORT = 5432


def find_pg_bin():
    candidates = [os.environ.get('PG_BIN', '')] + sorted(glob.glob('/usr/lib/postgresql/*/bin'), reverse=True)
    for path in candidates:
        if path and os.path.isfile(os.path.join(path, 'initdb')) and os.path.isfile(os.path.join(path, 'pg_ctl')):
            return path
    return None


class Cluster:
    def __init__(self):
        self.pg_bin = find_pg_bin()
        if self.pg_bin is None:
            if os.environ.get('OBS_REQUIRE_PG_TEST') == '1':
                raise AssertionError('OBS_REQUIRE_PG_TEST=1 but no Postgres binaries (set PG_BIN)')
            raise unittest.SkipTest('no Postgres server binaries (set PG_BIN)')
        self.tmp = tempfile.mkdtemp(prefix='obs-pg-')
        self.data = os.path.join(self.tmp, 'data')
        self.sock = os.path.join(self.tmp, 's')
        os.mkdir(self.sock)
        pwfile = os.path.join(self.tmp, 'pw')
        with open(pwfile, 'w') as fh:
            fh.write(PASSWORD)
        try:
            self.run('initdb', '-D', self.data, '-U', USER, '--pwfile', pwfile, '--auth-local=scram-sha-256',
                     '--auth-host=scram-sha-256', '--no-sync', '-E', 'UTF8', '--locale=C')
            self.run('pg_ctl', '-D', self.data, '-w', '-l', os.path.join(self.tmp, 'log'), '-o',
                     "-k %s -c listen_addresses='' -c port=%d -c fsync=off" % (self.sock, PORT), 'start')
        except Exception:
            self.stop()
            raise

    def run(self, tool, *args, **kwargs):
        return subprocess.run([os.path.join(self.pg_bin, tool)] + list(args), check=True, capture_output=True,
                              text=True, **kwargs)

    def connect(self, dbname='postgres', user=USER, password=PASSWORD):
        return psycopg2.connect(host=self.sock, port=PORT, dbname=dbname, user=user, password=password, connect_timeout=5)

    def create_db(self, name):
        conn = self.connect()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('CREATE DATABASE %s' % name)
        conn.close()

    def env(self, dbname):
        """Connection settings in the shape ingest.py and the services read."""
        return {'PG_HOST': self.sock, 'PG_USER': USER, 'PG_PASSWORD': PASSWORD, 'PG_DB': dbname}

    def stop(self):
        if os.path.isdir(self.data):
            subprocess.run([os.path.join(self.pg_bin, 'pg_ctl'), '-D', self.data, '-m', 'immediate', '-w', 'stop'],
                           capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)
