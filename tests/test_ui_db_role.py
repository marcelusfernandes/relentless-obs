"""The board UI's own database role (`obs_ui`) against a real, throwaway Postgres 16.

Proves: obs_ui signs in with the SCRAM verifier from ingest/infra/ui_db_role.py,
reads the board tables and the dashboard view, cannot write anything or read other tables even
after turning read-only off, cannot connect to the Metabase database, and still
gets LISTEN/NOTIFY. An obs_ui that already exists with too many privileges is
fixed in the same transaction that lets it sign in; privileges it would get
through PUBLIC refuse the deploy, keep it NOLOGIN and end its open sessions;
a migration that finds one turns its sign-in off. The server runs on a Unix socket in a temp dir and is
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
from unittest import mock

import psycopg2
import psycopg2.errors
import psycopg2.extensions

from ingest.ingest import SCHEMA
from ingest.schema import UI_READ_TABLES, apply_extra_schema
from ingest.store import ensure_schema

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
            # Login off (own transaction) -> BEGIN -> restrict and check -> LOGIN -> COMMIT.
            order = [out.stdout.index(m) for m in ('ALTER ROLE obs_ui NOLOGIN', 'pg_terminate_backend', '\nBEGIN;',
                                                  'REVOKE ALL ON', "RAISE EXCEPTION 'obs_ui refused: %'",
                                                  'WITH LOGIN PASSWORD', '\nCOMMIT;')]
            self.assertEqual(order, sorted(order))
            self.assertEqual(out.stdout.count('\nBEGIN;'), 1)
            self.assertTrue(out.stdout.rstrip().endswith('COMMIT;'))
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
            ensure_schema(cls.stack)
            ensure_schema(cls.stack)  # twice, as every service start does
            # Pre-deploy step on the host: audit, then take CONNECT/TEMPORARY away from PUBLIC.
            cls.psql(cls.script_sql('--audit'))
            cls.psql(cls.script_sql('--restrict-public'))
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
    def script_sql(cls, *args):
        return subprocess.run([sys.executable, '-I', str(ROLE_SCRIPT)] + list(args),
                              capture_output=True, text=True, check=True).stdout

    @classmethod
    def psql(cls, sql, check=True, dbname='obs'):
        env = dict(os.environ, PGPASSWORD=STACK_PASSWORD)
        return subprocess.run([os.path.join(cls.pg_bin, 'psql'), '-h', cls.sock, '-p', str(cls.port), '-U', STACK_USER,
                               '-d', dbname, '-v', 'ON_ERROR_STOP=1', '-q'],
                              input=sql, env=env, capture_output=True, text=True, check=check)

    @classmethod
    def apply_role_script(cls, check=True):
        """Exactly what deploy-pull.sh does: the script's output piped into psql as the stack role."""
        pw = os.path.join(cls.tmp, 'ui-db.password')
        with open(pw, 'w') as fh:
            fh.write(UI_PASSWORD)
        return cls.psql(cls.script_sql('--password-file', pw), check=check)

    def ui(self, dbname='obs', **kwargs):
        return self.connect(dbname, user='obs_ui', password=UI_PASSWORD, **kwargs)

    def stack_sql(self, *statements):
        conn = self.connect('obs')
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                for stmt in statements:
                    cur.execute(stmt)
        finally:
            conn.close()

    def query(self, sql, *args):
        with self.stack.cursor() as cur:
            cur.execute(sql, args)
            row = cur.fetchone()
        self.stack.rollback()
        return row

    def can_login(self):
        return self.query("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'obs_ui'")[0]

    def assertEnded(self, conn):
        with self.assertRaises((psycopg2.OperationalError, psycopg2.InterfaceError)):
            with conn.cursor() as cur:
                cur.execute('SELECT 1')
        conn.close()

    def assertCannotSignIn(self):
        with self.assertRaises(psycopg2.OperationalError) as caught:
            self.ui()
        self.assertIn('not permitted to log in', str(caught.exception))

    def assertHealthy(self):
        """The role as the deploy leaves it: signs in, the board tables and view, nothing else."""
        self.assertTrue(self.can_login())
        self.assertEqual(self.query(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolinherit, rolconnlimit, "
            "(SELECT count(*) FROM pg_auth_members WHERE member = r.oid), "
            "(SELECT count(*) FROM pg_db_role_setting WHERE setrole = r.oid AND setdatabase <> 0) "
            "FROM pg_roles r WHERE rolname = 'obs_ui'"), (False, False, False, False, False, False, 30, 0, 0))
        conn = self.ui()
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT count(*) FROM issues')
            conn.rollback()
            for stmt in ("SET TRANSACTION READ WRITE; INSERT INTO issues (repo, issue_number) VALUES ('OWNER/REPO', 98)",
                         "SET TRANSACTION READ WRITE; UPDATE issues SET title = 'x'",
                         'SELECT 1 FROM runs', 'SET TRANSACTION READ WRITE; CREATE TEMP TABLE ui_tmp (x int)',
                         'SET TRANSACTION READ WRITE; CREATE TABLE public.ui_owned (x int)'):
                with self.subTest(stmt=stmt):
                    with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                        with conn.cursor() as cur:
                            cur.execute(stmt)
                    conn.rollback()
        finally:
            conn.close()
        with self.assertRaises(psycopg2.OperationalError):
            self.ui('metabase')

    def refused(self):
        result = self.apply_role_script(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(UI_PASSWORD, result.stdout + result.stderr)
        self.assertNotIn('SCRAM-SHA-256$', result.stdout + result.stderr)
        return result.stderr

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

    def test_dashboard_view_gives_aggregates_per_repo_only(self):
        from ui.dashboard import build_dashboard
        self.stack_sql(
            "INSERT INTO runs (session_id, repo, issue_number, resolved, cost_total, ci_rounds_total, tool_error_count, "
            "turns_used, hit_turn_cap) VALUES "
            "('DASH/REPO#1', 'DASH/REPO', 1, true, 1.0, 2, 3, 10, false), "
            "('DASH/REPO#2', 'DASH/REPO', 2, false, 0.5, 1, 0, 40, true), "
            "('DASH/REPO#3', 'DASH/REPO', 3, true, 0.25, NULL, NULL, 5, NULL), "
            "('DASH/OTHER#1', 'DASH/OTHER', 1, true, 9.0, 7, 7, 70, true)",
            "INSERT INTO issues (repo, issue_number, title, state) VALUES ('DASH/REPO', 1, 'i', 'open'), "
            "('DASH/EMPTY', 1, 'i', 'open')",
            "INSERT INTO prs (repo, pr_number, issue_number, title, state) VALUES ('DASH/REPO', 1, 1, 'p', 'open')",
            "INSERT INTO traces (trace_id, session_id) VALUES ('dash-t1', 'DASH/REPO#2'), ('dash-t2', 'DASH/OTHER#1')",
            "INSERT INTO scores (score_id, name, session_id, trace_id) VALUES "
            "('dash-s1', 'x', 'DASH/REPO#1', NULL), ('dash-s2', 'x', NULL, 'dash-t1'), "
            "('dash-s3', 'x', '', 'dash-t2'), ('dash-s4', 'x', 'DASH/OTHER#1', NULL)")
        try:
            store = self.store()
            result = build_dashboard(store.dashboard('DASH/REPO'))
            reports = result.pop('reports')
            self.assertEqual([r['number'] for r in reports['pullRequests']], [1])
            self.assertEqual([r['number'] for r in reports['byIssue']], [1, 2, 3])
            self.assertEqual(reports['byIssue'][0]['related'], [1])
            self.assertEqual(result, {
                'runs': 3, 'prs': 1, 'issues': 1, 'scores': 2, 'resolutionRate': 66.7, 'totalCost': 1.75,
                'costPerResolution': 0.88, 'ciRework': 3, 'toolErrors': 3, 'turns': 55, 'turnCap': 1})
            empty = build_dashboard(store.dashboard('DASH/EMPTY'))
            self.assertEqual(empty.pop('reports'), {'pullRequests': [], 'byIssue': [], 'agents': [], 'tools': [], 'lastIngest': None})
            self.assertEqual(empty, {
                'runs': 0, 'prs': 0, 'issues': 1, 'scores': 0, 'resolutionRate': None, 'totalCost': None,
                'costPerResolution': None, 'ciRework': 0, 'toolErrors': 0, 'turns': 0, 'turnCap': 0})
            self.assertEqual(store.dashboard('NOBODY/REPO'), {})
            # The view gives obs_ui the aggregates, never the rows behind them.
            conn = self.ui()
            try:
                for table in ('runs', 'scores', 'traces'):
                    with self.subTest(table=table):
                        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                            with conn.cursor() as cur:
                                cur.execute('SELECT 1 FROM %s LIMIT 1' % table)
                        conn.rollback()
            finally:
                conn.close()
            self.assertHealthy()
        finally:
            self.stack_sql("DELETE FROM runs WHERE repo LIKE 'DASH/%'", "DELETE FROM issues WHERE repo LIKE 'DASH/%'",
                           "DELETE FROM prs WHERE repo LIKE 'DASH/%'", "DELETE FROM traces WHERE trace_id LIKE 'dash-%'",
                           "DELETE FROM scores WHERE score_id LIKE 'dash-%'")

    def test_delivery_isolates_batches_roles_and_tools(self):
        self.stack_sql(
            "INSERT INTO runs (session_id,repo,issue_number) VALUES ('T/A#2','T/A',2), ('T/B#2','T/B',2)",
            "INSERT INTO prs (repo,pr_number,head_ref,merged) VALUES ('T/A',7,'relentless/issue-2-ui',true), "
            "('T/A',8,'relentless/20',false), ('T/B',9,'relentless/2',true)",
            "INSERT INTO ingest_log (repo,observations) VALUES ('T/A',31),('T/B',55)",
            "INSERT INTO tool_usage VALUES ('T/A#2','read',12,2), ('T/B#2','read',100,10)",
            "INSERT INTO agent_stats (session_id,agent_role,agent_id,cost) VALUES "
            "('T/A#2','qa','legacy:qa',1), ('T/A#2','qa','a',3), ('T/B#2','qa','b',5)")
        try:
            report = self.store().dashboard('T/A')['reports']
            self.assertEqual(report['byIssue'][0]['related'], [7])
            self.assertEqual([p['number'] for p in report['pullRequests']], [8, 7])
            self.assertEqual(report['pullRequests'][1]['state'], 'merged')
            self.assertEqual(report['tools'], [{'name':'read', 'calls':12, 'errors':2}])
            self.assertEqual(report['lastIngest']['observations'], 31)
            self.assertEqual([(x['agents'],x['cost']) for x in report['agents']], [(1,4)])
            json.dumps(report)
        finally:
            self.stack_sql("DELETE FROM agent_stats WHERE session_id LIKE 'T/%'", "DELETE FROM tool_usage WHERE session_id LIKE 'T/%'",
                           "DELETE FROM ingest_log WHERE repo LIKE 'T/%'", "DELETE FROM prs WHERE repo LIKE 'T/%'",
                           "DELETE FROM runs WHERE repo LIKE 'T/%'")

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
        ensure_schema(self.stack)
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
        ensure_schema(self.stack)
        before = snapshot()
        ensure_schema(self.stack)
        self.assertEqual(snapshot(), before)

    def test_services_skip_the_role_block_while_another_holds_it(self):
        holder = self.connect('obs')
        holder.autocommit = True
        try:
            with holder.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(hashtext('obs_ui_role'))")
            started = time.monotonic()
            ensure_schema(self.stack)
            self.assertLess(time.monotonic() - started, 3)
            self.assertTrue(any(re.search('another transaction is applying it', n) for n in self.stack.notices))
        finally:
            with holder.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(hashtext('obs_ui_role'))")
            holder.close()

    # ---- an obs_ui that already exists with too many privileges
    def test_existing_role_with_too_many_privileges_is_fixed_in_the_deploy_transaction(self):
        self.stack_sql(
            'CREATE ROLE obs_writers NOLOGIN',
            'GRANT INSERT, UPDATE, DELETE ON issues TO obs_writers',
            'GRANT SELECT ON runs TO obs_writers',
            'GRANT obs_writers TO obs_ui WITH INHERIT TRUE',
            'ALTER ROLE obs_ui CREATEDB INHERIT CONNECTION LIMIT -1',
            "ALTER ROLE obs_ui SET statement_timeout = '0'",
            'ALTER ROLE obs_ui IN DATABASE obs SET default_transaction_read_only = off',
            'GRANT SELECT, INSERT ON runs TO obs_ui',
            'GRANT UPDATE (title) ON issues TO obs_ui',
            'GRANT CREATE ON SCHEMA public TO obs_ui',
            'GRANT CREATE, TEMPORARY ON DATABASE obs TO obs_ui',
            'GRANT CONNECT ON DATABASE metabase TO obs_ui',
            'CREATE SCHEMA obs_extra',
            'GRANT USAGE, CREATE ON SCHEMA obs_extra TO obs_ui',
            'CREATE TABLE obs_extra.t (x int)',
            'GRANT ALL ON obs_extra.t TO obs_ui',
            'CREATE SEQUENCE obs_extra.s',
            'GRANT USAGE, UPDATE ON SEQUENCE obs_extra.s TO obs_ui',
        )
        try:
            before = self.ui()  # it can sign in with all of that right now
            with before.cursor() as cur:
                cur.execute('SET TRANSACTION READ WRITE')
                cur.execute("INSERT INTO issues (repo, issue_number) VALUES ('OWNER/REPO', 97)")
            before.rollback()
            self.apply_role_script()  # the deploy fixes it all, then gives LOGIN back
            self.assertEnded(before)
            self.assertHealthy()
            self.assertEqual(self.query(
                "SELECT has_table_privilege('obs_ui', 'obs_extra.t', 'SELECT'), "
                "has_schema_privilege('obs_ui', 'obs_extra', 'USAGE'), has_schema_privilege('obs_ui', 'public', 'CREATE'), "
                "has_sequence_privilege('obs_ui', 'obs_extra.s', 'USAGE'), "
                "has_column_privilege('obs_ui', 'issues', 'title', 'UPDATE'), pg_has_role('obs_ui', 'obs_writers', 'MEMBER')"),
                (False, False, False, False, False, False))
            conn = self.ui()
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                with conn.cursor() as cur:
                    cur.execute('SET ROLE obs_writers')
            conn.close()
        finally:
            self.stack_sql('DROP SCHEMA obs_extra CASCADE', 'REVOKE ALL ON issues, runs FROM obs_writers',
                           'DROP ROLE obs_writers')
            self.apply_role_script()

    # ---- what PUBLIC grants cannot be revoked from one role: the ui stays out
    def test_privileges_through_public_refuse_the_deploy_and_keep_the_ui_out(self):
        cases = [
            ('GRANT INSERT ON issues TO PUBLIC', 'REVOKE INSERT ON issues FROM PUBLIC', 'write on public.issues'),
            ('GRANT UPDATE (title) ON prs TO PUBLIC', 'REVOKE UPDATE (title) ON prs FROM PUBLIC', 'write on public.prs'),
            ('GRANT SELECT ON runs TO PUBLIC', 'REVOKE SELECT ON runs FROM PUBLIC', 'read on public.runs'),
            ('GRANT CREATE ON SCHEMA public TO PUBLIC', 'REVOKE CREATE ON SCHEMA public FROM PUBLIC', 'CREATE on schema public'),
            ('GRANT TEMPORARY ON DATABASE obs TO PUBLIC', 'REVOKE TEMPORARY ON DATABASE obs FROM PUBLIC',
             'TEMPORARY on this database'),
            ('GRANT CONNECT ON DATABASE metabase TO PUBLIC', 'REVOKE CONNECT ON DATABASE metabase FROM PUBLIC',
             'CONNECT on database metabase'),
            ("CREATE FUNCTION public.obs_sd() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
             'DROP FUNCTION public.obs_sd()', 'security definer function obs_sd()'),
            ('CREATE ROLE obs_grp NOLOGIN; GRANT obs_grp TO obs_ui WITH ADMIN OPTION GRANTED BY stack_admin',
             'DROP ROLE IF EXISTS obs_grp', None),
        ]
        for grant, undo, problem in cases:
            with self.subTest(grant=grant):
                open_session = self.ui()
                self.stack_sql(grant)
                try:
                    if problem is None:  # a membership is revoked, not refused
                        self.apply_role_script()
                        self.assertEqual(self.query(
                            "SELECT count(*) FROM pg_auth_members WHERE member = 'obs_ui'::regrole")[0], 0)
                        open_session.close()
                        continue
                    stderr = self.refused()
                    self.assertIn('obs_ui refused: ', stderr)
                    self.assertIn(problem, stderr)
                    self.assertFalse(self.can_login())
                    self.assertEnded(open_session)
                    self.assertCannotSignIn()
                finally:
                    self.stack_sql(undo)
                self.apply_role_script()
                self.assertHealthy()

    def test_default_public_privileges_refuse_the_ui_until_the_pre_deploy_step(self):
        # What a fresh cluster grants PUBLIC; setUpClass ran --restrict-public before the deploy.
        default = ['GRANT CONNECT, TEMPORARY ON DATABASE %s TO PUBLIC' % d for d in ('metabase', 'postgres', 'template1')]
        self.stack_sql(*(default + ['GRANT TEMPORARY ON DATABASE obs TO PUBLIC']))
        try:
            stderr = self.refused()
            for problem in ('TEMPORARY on this database', 'CONNECT on database metabase',
                            'CONNECT on database postgres', 'CONNECT on database template1'):
                self.assertIn(problem, stderr)
            self.assertFalse(self.can_login())
            self.assertCannotSignIn()
            audit = self.psql(self.script_sql('--audit')).stdout
            self.assertIn('Login roles that are not superusers', audit)
            self.assertIn('Open sessions per role and database', audit)
        finally:
            self.psql(self.script_sql('--restrict-public'))
        self.assertEqual(self.query(
            "SELECT bool_or(has_database_privilege('obs_ui', oid, 'CONNECT')) FILTER (WHERE datname <> 'obs'), "
            "bool_or(has_database_privilege('obs_ui', oid, 'TEMPORARY')) FROM pg_database WHERE datallowconn"),
            (False, False))
        self.apply_role_script()
        self.assertHealthy()

    def test_the_deploy_input_takes_public_away_and_passes_on_a_fresh_cluster(self):
        # What a fresh cluster grants PUBLIC, plus a non-superuser login role relying on it.
        default = ['GRANT CONNECT, TEMPORARY ON DATABASE %s TO PUBLIC' % d for d in ('metabase', 'postgres', 'template1')]
        self.stack_sql(*(default + ['GRANT TEMPORARY ON DATABASE obs TO PUBLIC',
                                    "CREATE ROLE reporter LOGIN PASSWORD 'reporter-placeholder'"]))
        try:
            env = dict(os.environ, PGPASSWORD=STACK_PASSWORD)
            audit = subprocess.run([os.path.join(self.pg_bin, 'psql'), '-h', self.sock, '-p', str(self.port),
                                    '-U', STACK_USER, '-d', 'obs', '-v', 'ON_ERROR_STOP=1', '-At', '-F', ' '],
                                   input=self.script_sql('--audit'), env=env, capture_output=True, text=True,
                                   check=True).stdout.splitlines()
            self.assertIn('reporter metabase t t f t', audit)
            self.assertIn('reporter obs t t f f', audit)  # obs keeps CONNECT; only TEMPORARY goes
            # deploy-core.sh: --restrict-public, then the role SQL, in one psql run.
            pw = os.path.join(self.tmp, 'ui-db.password')
            with open(pw, 'w') as fh:
                fh.write(UI_PASSWORD)
            self.psql(self.script_sql('--restrict-public') + self.script_sql('--password-file', pw))
            self.assertHealthy()
            self.assertEqual(self.query(
                "SELECT has_database_privilege('reporter', 'metabase', 'CONNECT'), "
                "has_database_privilege('reporter', 'obs', 'CONNECT'), has_database_privilege('reporter', 'obs', 'TEMPORARY')"),
                (False, True, False))
        finally:
            self.stack_sql('DROP ROLE IF EXISTS reporter')
            self.psql(self.script_sql('--restrict-public'))

    def test_a_migration_that_finds_a_problem_turns_sign_in_off(self):
        open_session = self.ui()
        self.stack_sql('GRANT SELECT ON runs TO PUBLIC')
        try:
            self.stack.notices.clear()
            ensure_schema(self.stack)  # every service start; it must not fail
            self.assertTrue(any('obs_ui cannot sign in until fixed: read on public.runs' in n for n in self.stack.notices))
            self.assertFalse(self.can_login())
            self.assertEnded(open_session)
            self.assertCannotSignIn()
            ensure_schema(self.stack)  # stays off, still does not fail
            self.assertFalse(self.can_login())
        finally:
            self.stack_sql('REVOKE SELECT ON runs FROM PUBLIC')
        ensure_schema(self.stack)
        self.assertFalse(self.can_login())  # only the deploy gives LOGIN back
        self.apply_role_script()
        self.assertHealthy()

    def test_privileges_obs_ui_passed_on_never_break_the_migration(self):
        """Review A.4 / security C.9: obs_ui re-granted SELECT on runs (2BP01 on REVOKE).

        The webhook's and the worker's migration still commits, sign-in stays off,
        the other role keeps its privilege (no CASCADE), and the deploy refuses
        with a reason. Fixed by hand, the next deploy check lets the ui in again."""
        open_session = self.ui()
        self.stack_sql('CREATE ROLE obs_reader NOLOGIN',
                       'GRANT SELECT ON runs TO obs_ui WITH GRANT OPTION',
                       'SET ROLE obs_ui; GRANT SELECT ON runs TO obs_reader; RESET ROLE')
        try:
            for attempt in range(2):
                with self.subTest(attempt=attempt):
                    self.stack.notices.clear()
                    ensure_schema(self.stack)  # must not raise
                    self.assertTrue(any('obs_ui restrictions not applied' in n and 'dependent privileges' in n
                                        for n in self.stack.notices), self.stack.notices)
                    self.assertTrue(any('obs_ui cannot sign in until fixed: read on public.runs' in n
                                        for n in self.stack.notices))
                    # The common migration committed: a new board table would exist.
                    self.assertEqual(self.query("SELECT to_regclass('public.board_signal') IS NOT NULL")[0], True)
                    self.assertFalse(self.can_login())
                    self.assertTrue(self.query("SELECT has_table_privilege('obs_reader', 'runs', 'SELECT')")[0])
            self.assertEnded(open_session)
            self.assertCannotSignIn()
            stderr = self.refused()
            self.assertIn('obs_ui refused: it granted its privileges on to other roles', stderr)
            self.assertFalse(self.can_login())
            self.assertTrue(self.query("SELECT has_table_privilege('obs_reader', 'runs', 'SELECT')")[0])
        finally:
            self.stack_sql('SET ROLE obs_ui; REVOKE SELECT ON runs FROM obs_reader; RESET ROLE',
                           'REVOKE ALL ON runs FROM obs_ui', 'DROP ROLE obs_reader')
        self.apply_role_script()
        self.assertHealthy()

    def test_a_failing_role_block_turns_sign_in_off_in_its_own_transaction(self):
        """Any other error in the block (here: a statement timeout) cannot leave the old login on."""
        from ingest import schema
        self.assertTrue(self.can_login())
        open_session = self.ui()
        logged = []
        with mock.patch.object(schema, 'UI_ROLE_SQL', "DO $x$ BEGIN RAISE EXCEPTION USING ERRCODE = '57014'; END $x$"):
            self.assertFalse(schema.check_ui_role(self.stack, logged.append))
        self.assertIn('obs_ui role check failed (57014); turning its sign-in off', logged)
        self.assertIn('obs_ui sign-in is off', logged)
        self.assertFalse(self.can_login())
        self.assertEnded(open_session)
        self.apply_role_script()
        self.assertHealthy()

    def test_the_ingest_migration_does_not_touch_the_role(self):
        """ingest.py runs SCHEMA + apply_extra_schema in its upsert transaction: no role block there."""
        with self.stack, self.stack.cursor() as cur:
            cur.execute('SET LOCAL lock_timeout = 1')
            cur.execute(SCHEMA)
            apply_extra_schema(cur)
            cur.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()")
            self.assertEqual(cur.fetchone()[0], 0)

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
