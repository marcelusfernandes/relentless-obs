"""The board UI's own database role (`obs_ui`) against a real, throwaway Postgres 16.

Proves: obs_ui signs in with the SCRAM verifier from ingest/infra/ui_db_role.py,
reads the five board tables, cannot write anything or read other tables even
after turning read-only off, cannot connect to the Metabase database, and still
gets LISTEN/NOTIFY. The server runs on a Unix socket in a temp dir and is
removed afterwards. Needs Postgres server binaries: PG_BIN, or
/usr/lib/postgresql/*/bin. Without them the Postgres part is skipped, unless
OBS_REQUIRE_PG_TEST=1 (CI), where it fails instead.
"""
import glob
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import psycopg2
import psycopg2.errors
import psycopg2.extensions

from ingest.ingest import SCHEMA
from ingest.schema import UI_READ_TABLES, apply_extra_schema

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROLE_SCRIPT = ROOT / 'ingest' / 'infra' / 'ui_db_role.py'
sys.path.insert(0, str(ROLE_SCRIPT.parent))
import ui_db_role  # noqa: E402

STACK_USER = 'stack_admin'
STACK_PASSWORD = 'stack-password-placeholder-0123456789'
UI_PASSWORD = 'uiPasswordPlaceholder_0123456789abcdef'


def find_pg_bin():
    candidates = [os.environ.get('PG_BIN', '')] + sorted(glob.glob('/usr/lib/postgresql/*/bin'), reverse=True)
    for path in candidates:
        if path and os.path.isfile(os.path.join(path, 'initdb')) and os.path.isfile(os.path.join(path, 'pg_ctl')):
            return path
    return None


class ScramTests(unittest.TestCase):
    def test_verifier_format_and_no_plaintext(self):
        verifier = ui_db_role.scram_verifier(UI_PASSWORD, salt=b'0123456789abcdef')
        self.assertRegex(verifier, r'^SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+$')
        self.assertNotIn(UI_PASSWORD, verifier)
        self.assertEqual(verifier, ui_db_role.scram_verifier(UI_PASSWORD, salt=b'0123456789abcdef'))
        self.assertNotEqual(ui_db_role.scram_verifier(UI_PASSWORD), ui_db_role.scram_verifier(UI_PASSWORD))

    def test_script_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, 'pw')
            with open(good, 'w') as fh:
                fh.write(UI_PASSWORD + '\n')
            out = subprocess.run([sys.executable, '-I', str(ROLE_SCRIPT), '--password-file', good],
                                 capture_output=True, text=True, check=True)
            self.assertNotIn(UI_PASSWORD, out.stdout + out.stderr)
            self.assertIn('pg_advisory_xact_lock', out.stdout)  # the host script waits for the lock
            self.assertRegex(out.stdout, r"ALTER ROLE obs_ui WITH LOGIN PASSWORD 'SCRAM-SHA-256\$4096:")
            for bad in ('short', "quote'injection-0123456789abcdefghij", ''):
                with open(good, 'w') as fh:
                    fh.write(bad)
                result = subprocess.run([sys.executable, '-I', str(ROLE_SCRIPT), '--password-file', good],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, bad)
                self.assertEqual(result.stdout, '')
                if bad:
                    self.assertNotIn(bad, result.stderr)
            missing = subprocess.run([sys.executable, '-I', str(ROLE_SCRIPT), '--password-file', os.path.join(tmp, 'no')],
                                     capture_output=True, text=True)
            self.assertEqual(missing.returncode, 2)


class PgRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg_bin = find_pg_bin()
        if cls.pg_bin is None:
            if os.environ.get('OBS_REQUIRE_PG_TEST') == '1':
                raise AssertionError('OBS_REQUIRE_PG_TEST=1 but no Postgres binaries (set PG_BIN)')
            raise unittest.SkipTest('no Postgres server binaries (set PG_BIN)')
        cls.tmp = tempfile.mkdtemp(prefix='obs-pg-')
        cls.data = os.path.join(cls.tmp, 'data')
        cls.sock = os.path.join(cls.tmp, 's')
        os.mkdir(cls.sock)
        pwfile = os.path.join(cls.tmp, 'stackpw')
        with open(pwfile, 'w') as fh:
            fh.write(STACK_PASSWORD)
        cls.port = 5432
        cls._run('initdb', '-D', cls.data, '-U', STACK_USER, '--pwfile', pwfile, '--auth-local=scram-sha-256',
                 '--auth-host=scram-sha-256', '--no-sync', '-E', 'UTF8', '--locale=C')
        cls._run('pg_ctl', '-D', cls.data, '-w', '-l', os.path.join(cls.tmp, 'log'), '-o',
                 "-k %s -c listen_addresses='' -c port=%d -c fsync=off" % (cls.sock, cls.port), 'start')
        try:
            admin = cls.connect('postgres')
            admin.autocommit = True
            with admin.cursor() as cur:
                cur.execute('CREATE DATABASE obs')
                cur.execute('CREATE DATABASE metabase')
            admin.close()
            cls.stack = cls.connect('obs')
            with cls.stack, cls.stack.cursor() as cur:
                cur.execute(SCHEMA)
                apply_extra_schema(cur)
            with cls.stack, cls.stack.cursor() as cur:
                apply_extra_schema(cur)  # twice, as every service start does
            cls.apply_role_script()
            with cls.stack, cls.stack.cursor() as cur:
                cur.execute("INSERT INTO issues (repo, issue_number, title, state, labels, labels_json, created_at) VALUES "
                            "('OWNER/REPO', 5, 'comma label', 'open', 'area,state:review', %s, now()), "
                            "('OWNER/REPO', 6, 'old row', 'open', 'state:todo', NULL, now())",
                            (json.dumps(['area,state:review']),))
                cur.execute("INSERT INTO prs (repo, pr_number, issue_number, title, state, merged, ci_status, url, created_at) "
                            "VALUES ('OWNER/REPO', 9, 6, 'pr', 'open', false, 'passing', 'https://github.com/OWNER/REPO/pull/9', now())")
                cur.execute("INSERT INTO ingest_log (ran_at) VALUES (now())")
                cur.execute("INSERT INTO board_signal (repo, fingerprint) VALUES ('OWNER/REPO', 'fp1')")
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, 'pg_bin', None) is None or not getattr(cls, 'tmp', None):
            return
        for conn in (getattr(cls, 'stack', None),):
            if conn is not None and not conn.closed:
                conn.close()
        subprocess.run([os.path.join(cls.pg_bin, 'pg_ctl'), '-D', cls.data, '-m', 'immediate', '-w', 'stop'],
                       capture_output=True)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _run(cls, tool, *args, **kwargs):
        return subprocess.run([os.path.join(cls.pg_bin, tool)] + list(args), check=True, capture_output=True,
                              text=True, **kwargs)

    @classmethod
    def connect(cls, dbname, user=STACK_USER, password=STACK_PASSWORD, **kwargs):
        return psycopg2.connect(host=cls.sock, port=cls.port, dbname=dbname, user=user, password=password,
                                connect_timeout=5, **kwargs)

    @classmethod
    def apply_role_script(cls):
        """Exactly what deploy-pull.sh does: the script's output piped into psql as the stack role."""
        pw = os.path.join(cls.tmp, 'ui-db.password')
        with open(pw, 'w') as fh:
            fh.write(UI_PASSWORD)
        sql = subprocess.run([sys.executable, '-I', str(ROLE_SCRIPT), '--password-file', pw],
                             capture_output=True, text=True, check=True).stdout
        env = dict(os.environ, PGPASSWORD=STACK_PASSWORD)
        cls._run('psql', '-h', cls.sock, '-p', str(cls.port), '-U', STACK_USER, '-d', 'obs', '-v', 'ON_ERROR_STOP=1',
                 '-q', input=sql, env=env)

    def ui(self, dbname='obs', **kwargs):
        return self.connect(dbname, user='obs_ui', password=UI_PASSWORD, **kwargs)

    # ---- sign-in
    def test_ui_role_signs_in_with_scram_and_wrong_password_fails(self):
        conn = self.ui()
        with conn.cursor() as cur:
            cur.execute('SELECT current_user, current_setting(%s)', ('default_transaction_read_only',))
            self.assertEqual(cur.fetchone(), ('obs_ui', 'on'))
        conn.close()
        with self.assertRaises(psycopg2.OperationalError):
            self.connect('obs', user='obs_ui', password='wrong-password-placeholder')
        with self.stack.cursor() as cur:
            cur.execute("SELECT rolpassword FROM pg_authid WHERE rolname = 'obs_ui'")
            stored = cur.fetchone()[0]
        self.stack.rollback()
        self.assertTrue(stored.startswith('SCRAM-SHA-256$4096:'))
        self.assertNotIn(UI_PASSWORD, stored)

    def test_role_attributes(self):
        with self.stack.cursor() as cur:
            cur.execute("SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolinherit, "
                        "rolcanlogin, rolconnlimit FROM pg_roles WHERE rolname = 'obs_ui'")
            self.assertEqual(cur.fetchone(), (False, False, False, False, False, False, True, 30))
            cur.execute("SELECT setconfig FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
                        "WHERE r.rolname = 'obs_ui' AND s.setdatabase = 0")
            self.assertEqual(sorted(cur.fetchone()[0]), sorted([
                'default_transaction_read_only=on', 'statement_timeout=10s', 'idle_in_transaction_session_timeout=30s']))
        self.stack.rollback()

    # ---- reads
    def test_reads_the_board_tables_only(self):
        conn = self.ui()
        try:
            for table in UI_READ_TABLES:
                with conn.cursor() as cur:
                    cur.execute('SELECT count(*) FROM %s' % table)
                    self.assertGreaterEqual(cur.fetchone()[0], 0)
                conn.rollback()
            for table in ('runs', 'scores', 'traces', 'tool_usage', 'agent_stats', 'refresh_requests', 'ingest_runs',
                          'ingest_cursors', 'judge_applied'):
                with self.subTest(table=table):
                    with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                        with conn.cursor() as cur:
                            cur.execute('SELECT 1 FROM %s LIMIT 1' % table)
                    conn.rollback()
        finally:
            conn.close()

    # ---- writes
    def test_cannot_write_even_with_read_only_turned_off(self):
        statements = [
            "INSERT INTO issues (repo, issue_number) VALUES ('OWNER/REPO', 99)",
            "UPDATE issues SET title = 'x'",
            'DELETE FROM issues',
            'TRUNCATE issues',
            "INSERT INTO board_signal (repo, fingerprint) VALUES ('x', 'y')",
            "UPDATE ingest_log SET ran_at = now()",
            'CREATE TABLE public.ui_owned (x int)',
            'ALTER TABLE issues ADD COLUMN ui_col int',
            'DROP TABLE prs',
        ]
        conn = self.ui()
        try:
            for stmt in statements:
                for turn_off in (False, True):
                    with self.subTest(stmt=stmt, read_write=turn_off):
                        with self.assertRaises((psycopg2.errors.InsufficientPrivilege, psycopg2.errors.ReadOnlySqlTransaction)) as caught:
                            with conn.cursor() as cur:
                                if turn_off:
                                    cur.execute('SET TRANSACTION READ WRITE')
                                cur.execute(stmt)
                        if turn_off:
                            self.assertIsInstance(caught.exception, psycopg2.errors.InsufficientPrivilege)
                        conn.rollback()
        finally:
            conn.close()
        with self.stack.cursor() as cur:
            cur.execute("SELECT count(*) FROM issues")
            self.assertEqual(cur.fetchone()[0], 2)
        self.stack.rollback()

    # ---- other databases
    def test_cannot_connect_to_the_metabase_database(self):
        with self.assertRaises(psycopg2.OperationalError) as caught:
            self.ui('metabase')
        self.assertIn('permission denied', str(caught.exception))
        stack = self.connect('metabase')  # Metabase itself signs in as the stack role
        stack.close()

    # ---- the ui's own code
    def store(self):
        from ui.server import PgBoardStore

        def connect(read_only=True):
            options = '-c default_transaction_read_only=on -c statement_timeout=10000' if read_only else ''
            return self.ui(application_name='obs-ui', options=options)
        return PgBoardStore(connect)

    def test_ui_store_reads_and_exact_labels(self):
        from ui import board
        store = self.store()
        data = store.board_data('OWNER/REPO', 30)
        rows = {r['issue_number']: r for r in data['issues']}
        self.assertEqual(rows[5]['labels_json'], ['area,state:review'])
        self.assertIsNone(rows[6]['labels_json'])
        card = board.issue_card('OWNER/REPO', rows[5], None)
        self.assertEqual((card['column'], card['anomaly'], card['labels']), ('none', 'missing-state', ['area,state:review']))
        self.assertEqual(board.issue_card('OWNER/REPO', rows[6], None)['column'], 'todo')
        self.assertIsNotNone(data['last_ingest_at'])
        self.assertEqual(store.signal('OWNER/REPO'), 'fp1')
        self.assertEqual(store.latest_pr('OWNER/REPO', 6)['pr_number'], 9)

    def test_listen_works_for_the_ui_role(self):
        store = self.store()
        try:
            self.assertFalse(store.wait_for_signal(0.05))  # opens the LISTEN connection

            def notify():
                time.sleep(0.2)
                conn = self.connect('obs')
                conn.autocommit = True
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_notify('obs_board', 'OWNER/REPO')")
                conn.close()
            threading.Thread(target=notify).start()
            self.assertTrue(store.wait_for_signal(5))
        finally:
            store.reset_listener()

    # ---- the migration keeps it that way
    def test_migration_removes_stray_grants_and_grants_new_board_tables(self):
        with self.stack, self.stack.cursor() as cur:
            cur.execute('GRANT INSERT, UPDATE ON issues TO obs_ui')
            cur.execute('GRANT SELECT ON runs TO obs_ui')
            cur.execute('REVOKE SELECT ON milestones FROM obs_ui')
        with self.stack, self.stack.cursor() as cur:
            apply_extra_schema(cur)
        with self.stack.cursor() as cur:
            cur.execute("SELECT has_table_privilege('obs_ui', 'issues', 'INSERT'), has_table_privilege('obs_ui', 'issues', 'UPDATE'), "
                        "has_table_privilege('obs_ui', 'issues', 'SELECT'), has_table_privilege('obs_ui', 'runs', 'SELECT'), "
                        "has_table_privilege('obs_ui', 'milestones', 'SELECT')")
            self.assertEqual(cur.fetchone(), (False, False, True, False, True))
        self.stack.rollback()

    def test_a_second_migration_writes_nothing(self):
        def snapshot():
            with self.stack.cursor() as cur:
                cur.execute("SELECT (SELECT xmin::text FROM pg_authid WHERE rolname = 'obs_ui'), "
                            "(SELECT xmin::text FROM pg_class WHERE oid = 'public.issues'::regclass), "
                            "(SELECT s.xmin::text FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
                            " WHERE r.rolname = 'obs_ui' AND s.setdatabase = 0), "
                            "(SELECT xmin::text FROM pg_database WHERE datname = 'metabase')")
                row = cur.fetchone()
            self.stack.rollback()
            return row
        with self.stack, self.stack.cursor() as cur:
            apply_extra_schema(cur)
        before = snapshot()
        with self.stack, self.stack.cursor() as cur:
            apply_extra_schema(cur)
        self.assertEqual(snapshot(), before)

    def test_services_skip_the_role_block_while_another_holds_it(self):
        holder = self.connect('obs')
        holder.autocommit = True
        try:
            with holder.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(hashtext('obs_ui_role'))")
            started = time.monotonic()
            with self.stack, self.stack.cursor() as cur:
                apply_extra_schema(cur)
            self.assertLess(time.monotonic() - started, 3)
            self.assertTrue(any(re.search('another transaction is applying it', n) for n in self.stack.notices))
        finally:
            with holder.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(hashtext('obs_ui_role'))")
            holder.close()

    def test_a_role_without_rights_skips_the_block(self):
        conn = self.ui()
        try:
            with conn.cursor() as cur:
                from ingest.schema import UI_ROLE_SQL
                cur.execute(UI_ROLE_SQL)
            self.assertTrue(any('cannot manage roles' in n for n in conn.notices))
        finally:
            conn.rollback()
            conn.close()


if __name__ == '__main__':
    unittest.main()
