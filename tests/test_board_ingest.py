"""Ingest side of the board UI: idempotent migration, milestones, the snapshot refetch. No Postgres, no GitHub."""
import re
import unittest
from unittest import mock

from ingest import board_signal
from ingest.schema import EXTRA_SCHEMA, UI_ROLE_SQL, apply_extra_schema, check_ui_role
from ingest.store import ensure_schema


class RecordingCursor:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(' '.join(sql.split()))


class FakeError(Exception):
    pgcode = '2BP01'


class FakeConn:
    """psycopg2-like connection: records statements and commits; fails statements that start with `fail_on`."""

    def __init__(self, fail_on=None):
        self.sql, self.commits, self.commit_marks, self.notices = [], 0, [], []
        self.fail_on = fail_on

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params=None):
                text = ' '.join(sql.split())
                conn.sql.append(text)
                if conn.fail_on and text.startswith(conn.fail_on):
                    raise FakeError('dependent privileges exist')

            def fetchone(self):
                return (False,)

        return Cur()

    def commit(self):
        self.commits += 1
        self.commit_marks.append(len(self.sql))

    def rollback(self):
        pass


class MigrationTests(unittest.TestCase):
    def test_board_columns_are_added_idempotently(self):
        self.assertIn('ALTER TABLE IF EXISTS issues ADD COLUMN IF NOT EXISTS milestone_number int', EXTRA_SCHEMA)
        self.assertIn('ALTER TABLE IF EXISTS issues ADD COLUMN IF NOT EXISTS updated_at timestamptz', EXTRA_SCHEMA)
        self.assertIn('CREATE TABLE IF NOT EXISTS milestones', EXTRA_SCHEMA)
        self.assertIn('CREATE TABLE IF NOT EXISTS board_signal', EXTRA_SCHEMA)
        # QA A5: the exact label list, next to the unchanged comma-joined `labels` (Metabase).
        self.assertIn('ALTER TABLE IF EXISTS issues ADD COLUMN IF NOT EXISTS labels_json jsonb', EXTRA_SCHEMA)

    def test_ingest_writes_both_label_columns(self):
        import pathlib
        source = (pathlib.Path(__file__).resolve().parents[1] / 'ingest' / 'ingest.py').read_text()
        self.assertIn("'labels', 'labels_json', 'milestone_number'", source)
        self.assertIn("','.join(board_signal.issue_label_names(i)), board_signal.issue_label_names(i)", source)

    def test_label_names_keep_a_comma_inside_one_label(self):
        issue = {'labels': [{'name': 'area,state:review'}, {'name': 'type:fix'}, {'name': ''}, 'junk', {}]}
        self.assertEqual(board_signal.issue_label_names(issue), ['area,state:review', 'type:fix'])
        self.assertEqual(board_signal.issue_label_names({}), [])
        self.assertEqual(board_signal.issue_label_names({'labels': None}), [])
        # The old column is unchanged: the same comma-joined text as before.
        self.assertEqual(','.join(board_signal.issue_label_names(issue)), 'area,state:review,type:fix')

    def test_ui_role_block_is_not_part_of_the_common_migration(self):
        """A.4: the role block runs after the migration, in its own transaction (check_ui_role)."""
        cur = RecordingCursor()
        apply_extra_schema(cur)
        self.assertFalse(any('obs_ui' in sql for sql in cur.sql))
        role = ' '.join(UI_ROLE_SQL.split())
        self.assertTrue(role.startswith('DO $obs_ui$'))
        self.assertIn('CREATE ROLE obs_ui NOLOGIN', role)
        self.assertIn('pg_try_advisory_xact_lock', role)  # services never wait on it
        self.assertIn("EXCEPTION WHEN insufficient_privilege OR SQLSTATE '2BP01' THEN", role)
        self.assertNotRegex(role.upper(), r'(REVOKE|DROP)[^;]*CASCADE')
        self.assertNotIn('LOGIN PASSWORD', role)
        for table in ('issues', 'prs', 'milestones', 'ingest_log', 'board_signal'):
            self.assertIn("'%s'" % table, role)
        for table in ('runs', 'scores', 'traces', 'refresh_requests', 'judge_applied'):
            self.assertNotIn("'%s'" % table, role)

    def test_role_check_errors_never_reach_the_service(self):
        conn = FakeConn(fail_on='DO $obs_ui$')
        logged = []
        self.assertFalse(check_ui_role(conn, logged.append))
        self.assertEqual(logged[0], 'obs_ui role check failed (2BP01); turning its sign-in off')
        self.assertEqual(logged[-1], 'obs_ui sign-in is off')
        # Login off is its own committed statement, then sessions end, then a read-back.
        self.assertTrue(conn.sql[1].startswith('DO $obs_ui_off$'))
        self.assertIn('pg_terminate_backend', conn.sql[2])
        self.assertIn('rolcanlogin', conn.sql[3])
        self.assertGreaterEqual(conn.commits, 2)
        # Even when turning it off fails too, nothing is raised.
        conn = FakeConn(fail_on='DO $obs_ui')
        logged = []
        self.assertFalse(check_ui_role(conn, logged.append))
        self.assertIn('obs_ui sign-in could not be turned off (2BP01); the deploy check keeps the ui stopped', logged)

    def test_ensure_schema_commits_the_migration_before_the_role_check(self):
        conn = FakeConn(fail_on='DO $obs_ui$')
        with mock.patch('sys.stderr'):
            ensure_schema(conn)
        first_role = next(i for i, sql in enumerate(conn.sql) if sql.startswith('DO $obs_ui$'))
        self.assertEqual(conn.commit_marks[0], first_role)  # the migration committed first

    def test_migration_never_drops_or_retypes(self):
        """The Metabase cards read issues and prs: only additions are allowed."""
        upper = EXTRA_SCHEMA.upper()
        self.assertNotRegex(upper, r'\bDROP\b')
        self.assertNotRegex(upper, r'ALTER\s+COLUMN')
        self.assertNotRegex(upper, r'RENAME')
        for stmt in [s.strip() for s in EXTRA_SCHEMA.split(';') if s.strip()]:
            body = re.sub(r'--[^\n]*\n', '', stmt).strip()
            if body.upper().startswith('CREATE TABLE'):
                self.assertIn('IF NOT EXISTS', body.upper())
            if body.upper().startswith('ALTER TABLE'):
                self.assertIn('IF NOT EXISTS', body.upper())

    def test_every_split_statement_is_real_sql(self):
        """apply_extra_schema splits on ';': a ';' inside a comment would send an empty query."""
        for stmt in [s.strip() for s in EXTRA_SCHEMA.split(';') if s.strip()]:
            body = re.sub(r'--[^\n]*(\n|$)', '', stmt).strip()
            self.assertTrue(body, stmt[:80])
            self.assertRegex(body.upper(), r'^(CREATE|ALTER)\b', stmt[:80])

    def test_apply_twice_runs_the_same_statements(self):
        first, second = RecordingCursor(), RecordingCursor()
        apply_extra_schema(first)
        apply_extra_schema(second)
        self.assertEqual(first.sql, second.sql)


class MilestoneTests(unittest.TestCase):
    def test_issue_milestone(self):
        self.assertEqual(board_signal.issue_milestone({'milestone': {'number': 3, 'title': 'x'}}), 3)
        self.assertIsNone(board_signal.issue_milestone({'milestone': None}))
        self.assertIsNone(board_signal.issue_milestone({}))
        self.assertIsNone(board_signal.issue_milestone({'milestone': {'number': True}}))

    def test_cache_without_milestone_field_is_refetched(self):
        self.assertTrue(board_signal.cache_lacks_milestone({'issues': [{'number': 1, 'labels': []}]}))
        self.assertFalse(board_signal.cache_lacks_milestone({'issues': [{'number': 1, 'milestone': None}]}))
        self.assertFalse(board_signal.cache_lacks_milestone(None))

    def test_fetch_milestones_pages_until_short_page(self):
        pages = {1: [{'number': n} for n in range(100)], 2: [{'number': 100}]}
        seen = []

        def api(path):
            seen.append(path)
            page = int(path.rsplit('page=', 1)[1])
            return pages.get(page, [])

        rows = board_signal.fetch_milestones(api, 'OWNER/REPO')
        self.assertEqual(len(rows), 101)
        self.assertEqual(len(seen), 2)
        self.assertTrue(seen[0].startswith('repos/OWNER/REPO/milestones?state=all&per_page=100'))

    def test_fetch_milestones_refuses_a_truncated_list(self):
        """A.2: a list cut at MAX_PAGES raises, so ingest keeps the stored milestones instead of deleting."""
        full = [{'number': n} for n in range(board_signal.PAGE_SIZE)]
        with self.assertRaises(RuntimeError):
            board_signal.fetch_milestones(lambda path: full, 'OWNER/REPO')

    def test_milestone_rows_match_columns(self):
        rows = board_signal.milestone_rows('OWNER/REPO', [{
            'number': 3, 'title': 'Phase 1', 'description': 'd', 'state': 'OPEN', 'due_on': None, 'open_issues': 4,
            'closed_issues': 9, 'html_url': 'https://github.com/OWNER/REPO/milestone/3', 'updated_at': '2026-12-23T00:00:00Z'},
            {'title': 'no number'}])
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]), len(board_signal.MILESTONE_COLUMNS))
        self.assertEqual(dict(zip(board_signal.MILESTONE_COLUMNS, rows[0]))['state'], 'open')


if __name__ == '__main__':
    unittest.main()
