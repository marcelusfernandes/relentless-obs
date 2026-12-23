"""Ingest side of the board UI: idempotent migration, milestones, the snapshot refetch. No Postgres, no GitHub."""
import re
import unittest

from ingest import board_signal
from ingest.schema import EXTRA_SCHEMA, apply_extra_schema


class RecordingCursor:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(' '.join(sql.split()))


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

    def test_ui_role_block_runs_with_the_migration(self):
        cur = RecordingCursor()
        apply_extra_schema(cur)
        role = cur.sql[-1]
        self.assertTrue(role.startswith('DO $obs_ui$'))
        self.assertIn('CREATE ROLE obs_ui NOLOGIN', role)
        self.assertIn('pg_try_advisory_xact_lock', role)  # services never wait on it
        self.assertNotIn('LOGIN PASSWORD', role)
        for table in ('issues', 'prs', 'milestones', 'ingest_log', 'board_signal'):
            self.assertIn("'%s'" % table, role)
        for table in ('runs', 'scores', 'traces', 'refresh_requests', 'judge_applied'):
            self.assertNotIn("'%s'" % table, role)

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
