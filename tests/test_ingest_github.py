"""GitHub side of ingest.py against a real, throwaway Postgres 16 (review A.1, A.2).

A.1: the snapshot cache and the cursors belong to one repository. Two
repositories sharing one state dir never see each other's rows, and a row
without a GitHub URL of the repository is dropped (and blocks deletions).
A.2: issue and PR lists are read past 1,000 rows; a read that stops at the
cap deletes nothing, and neither the cache nor the cursor moves.
GitHub, Langfuse and CI are fakes; no network.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from ingest import delta
from ingest import ingest as ingest_mod
from tests.pg_cluster import Cluster


def issue(repo, number, title=None, url_repo=None):
    return {'number': number, 'title': title or '%s issue %d' % (repo, number), 'state': 'OPEN', 'stateReason': None,
            'createdAt': '2026-12-01T00:00:00Z', 'closedAt': None, 'labels': [], 'updatedAt': '2026-12-02T00:00:00Z',
            'milestone': None, 'url': 'https://github.com/%s/issues/%d' % (url_repo or repo, number)}


def pull(repo, number, url_repo=None):
    return {'number': number, 'title': '%s pr %d' % (repo, number), 'state': 'OPEN', 'mergedAt': None,
            'createdAt': '2026-12-01T00:00:00Z', 'updatedAt': '2026-12-02T00:00:00Z', 'headRefName': 'feat/x',
            'closingIssuesReferences': [], 'headRefOid': 'abc', 'additions': 1, 'deletions': 0, 'changedFiles': 1,
            'url': 'https://github.com/%s/pull/%d' % (url_repo or repo, number)}


class FakeGitHub:
    """`gh issue|pr list -R REPO --limit N ...` over fixed lists. Records each call's limit."""

    def __init__(self):
        self.issues, self.prs, self.calls = {}, {}, []

    def __call__(self, *args):
        kind, repo, limit = args[0], args[args.index('-R') + 1], int(args[args.index('--limit') + 1])
        self.calls.append((kind, repo, limit, '--search' in args))
        rows = (self.issues if kind == 'issue' else self.prs).get(repo, [])
        if '--search' in args:
            rows = rows[:1000]  # the search API stops at 1,000 results whatever the limit
        return [dict(r) for r in rows[:limit]]


class IngestGitHubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg = Cluster()
        try:
            cls.pg.create_db('obs')
        except Exception:
            cls.pg.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.pg.stop()

    def setUp(self):
        self.state = tempfile.mkdtemp(prefix='obs-state-')
        self.gh = FakeGitHub()
        conn = self.pg.connect('obs')
        with conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('issues')")
            if cur.fetchone()[0]:
                cur.execute('TRUNCATE issues, prs, ingest_cursors')
        conn.close()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.state, ignore_errors=True)

    def ingest(self, repo, *extra, env=None):
        argv = ['ingest.py', '--repo', repo, '--incremental', '--state-dir', self.state] + list(extra)
        patches = [
            mock.patch.object(ingest_mod, 'gh_json', self.gh),
            mock.patch.object(ingest_mod, 'gh_api', lambda path: []),
            mock.patch.object(ingest_mod, 'ci_rounds', lambda repo, branch: 0),
            mock.patch.object(ingest_mod, 'ci_status', lambda repo, pr: 'none'),
            mock.patch.object(ingest_mod, 'fetch_observations', lambda since, until: []),
            mock.patch.object(ingest_mod, 'fetch_scores', lambda since=None: []),
            mock.patch.object(sys, 'argv', argv),
            mock.patch.dict(os.environ, dict(self.pg.env('obs'), **(env or {}))),
        ]
        err = io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stderr(err))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            ingest_mod.main()
        return err.getvalue()

    def query(self, sql, params=None):
        conn = self.pg.connect('obs')
        with conn, conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.close()
        return rows

    # ---- A.1
    def test_two_repositories_in_one_state_dir_keep_their_own_rows(self):
        self.gh.issues = {'OWNER/A': [issue('OWNER/A', 1), issue('OWNER/A', 7)], 'OWNER/B': [issue('OWNER/B', 1)]}
        self.gh.prs = {'OWNER/A': [pull('OWNER/A', 9)], 'OWNER/B': []}
        self.ingest('OWNER/A')
        self.ingest('OWNER/B')
        # Second run of each: a delta merged into its own snapshot only.
        self.ingest('OWNER/A')
        self.ingest('OWNER/B')
        rows = self.query('SELECT repo, issue_number, title FROM issues ORDER BY repo, issue_number')
        self.assertEqual(rows, [('OWNER/A', 1, 'OWNER/A issue 1'), ('OWNER/A', 7, 'OWNER/A issue 7'),
                                ('OWNER/B', 1, 'OWNER/B issue 1')])
        self.assertEqual(self.query('SELECT repo, pr_number FROM prs'), [('OWNER/A', 9)])
        files = sorted(os.listdir(self.state))
        self.assertEqual(files, ['ingest_cache-owner_a.json', 'ingest_cache-owner_b.json'])
        with open(os.path.join(self.state, 'ingest_cache-owner_b.json')) as fh:
            cache_b = json.load(fh)
        self.assertEqual(cache_b['repo'], 'OWNER/B')
        self.assertEqual([r['number'] for r in cache_b['issues']], [1])
        names = [r[0] for r in self.query('SELECT name FROM ingest_cursors ORDER BY name')]
        self.assertEqual(names, ['github:owner/a', 'github:owner/b', 'langfuse:owner/a', 'langfuse:owner/b'])
        # The second run of each was a delta (search) over its own snapshot.
        self.assertTrue(any(c[1] == 'OWNER/B' and c[3] for c in self.gh.calls))

    def test_a_snapshot_of_another_repository_is_never_merged(self):
        """The old bug: one shared cache, merged by number. B's file holding A's snapshot is ignored."""
        self.gh.issues = {'OWNER/A': [issue('OWNER/A', 1, 'secret A title'), issue('OWNER/A', 2)],
                          'OWNER/B': [issue('OWNER/B', 3)]}
        self.ingest('OWNER/A')
        os.replace(os.path.join(self.state, 'ingest_cache-owner_a.json'),
                   os.path.join(self.state, 'ingest_cache-owner_b.json'))
        # Also the pre-fix shared file name: never read.
        with open(os.path.join(self.state, 'ingest_cache.json'), 'w') as fh:
            json.dump({'version': 1, 'github_cursor': '2026-12-01T00:00:00Z', 'issues': [issue('OWNER/A', 1)]}, fh)
        self.ingest('OWNER/B')
        self.assertEqual(self.query("SELECT issue_number, title FROM issues WHERE repo = 'OWNER/B'"),
                         [(3, 'OWNER/B issue 3')])
        b_calls = [c for c in self.gh.calls if c[1] == 'OWNER/B']
        self.assertFalse(any(c[3] for c in b_calls), 'B must do a full read, not a delta over A')

    def test_rows_without_proof_of_origin_are_dropped_and_block_deletions(self):
        self.gh.issues = {'OWNER/B': [issue('OWNER/B', 1), issue('OWNER/B', 2)]}
        self.ingest('OWNER/B')
        cache_file = os.path.join(self.state, 'ingest_cache-owner_b.json')
        with open(cache_file) as fh:
            before = fh.read()
        # GitHub now answers with a row whose URL points at another repository (and issue 2 is gone).
        self.gh.issues = {'OWNER/B': [issue('OWNER/B', 1), issue('OWNER/B', 5, 'foreign', url_repo='OWNER/A')]}
        err = self.ingest('OWNER/B', '--full')
        self.assertIn('without a URL of OWNER/B dropped', err)
        self.assertIn('GitHub read incomplete', err)
        self.assertEqual(self.query("SELECT issue_number FROM issues WHERE repo = 'OWNER/B' ORDER BY 1"), [(1,), (2,)])
        with open(cache_file) as fh:
            self.assertEqual(fh.read(), before)

    # ---- A.2
    def test_more_than_1000_issues_are_read_and_a_capped_read_deletes_nothing(self):
        self.gh.issues = {'OWNER/C': [issue('OWNER/C', n) for n in range(1, 1002)]}
        self.ingest('OWNER/C')
        self.assertEqual(self.query("SELECT count(*) FROM issues WHERE repo = 'OWNER/C'"), [(1001,)])
        limits = [c[2] for c in self.gh.calls if c[0] == 'issue']
        self.assertEqual(limits, [1000, 4000])
        cursor_before = self.query("SELECT cursor FROM ingest_cursors WHERE name = 'github:owner/c'")
        cache_file = os.path.join(self.state, 'ingest_cache-owner_c.json')
        with open(cache_file) as fh:
            before = fh.read()
        # Same 1,001 issues, but the read stops at the cap: 1,000 rows come back.
        err = self.ingest('OWNER/C', '--full', env={'INGEST_GH_MAX_ITEMS': '1000'})
        self.assertIn('issue list stopped at 1000 rows', err)
        self.assertEqual(self.query("SELECT count(*) FROM issues WHERE repo = 'OWNER/C'"), [(1001,)])
        self.assertEqual(self.query("SELECT cursor FROM ingest_cursors WHERE name = 'github:owner/c'"), cursor_before)
        with open(cache_file) as fh:
            self.assertEqual(fh.read(), before)
        # A complete read still deletes what GitHub no longer lists.
        self.gh.issues = {'OWNER/C': [issue('OWNER/C', n) for n in range(1, 11)]}
        self.ingest('OWNER/C', '--full')
        self.assertEqual(self.query("SELECT count(*) FROM issues WHERE repo = 'OWNER/C'"), [(10,)])

    def test_a_delta_search_at_the_1000_cap_lists_everything(self):
        self.gh.issues = {'OWNER/E': [issue('OWNER/E', n) for n in range(1, 1502)]}
        self.ingest('OWNER/E')
        self.gh.calls.clear()
        # Every issue changed; the one past the search cap must still be seen.
        self.gh.issues = {'OWNER/E': [issue('OWNER/E', n, 'changed %d' % n) for n in range(1, 1502)]}
        err = self.ingest('OWNER/E')
        self.assertIn('issue search hit the 1000-result cap; listing all', err)
        self.assertEqual([c[3] for c in self.gh.calls if c[0] == 'issue'][0], True)
        self.assertEqual(self.query("SELECT title FROM issues WHERE repo = 'OWNER/E' AND issue_number = 1501"), [('changed 1501',)])
        self.assertEqual(self.query("SELECT count(*) FROM issues WHERE repo = 'OWNER/E'"), [(1501,)])

    def test_null_updated_at_stays_null(self):
        row = issue('OWNER/D', 4)
        row['updatedAt'] = None
        self.gh.issues = {'OWNER/D': [row]}
        self.ingest('OWNER/D')
        self.assertEqual(self.query("SELECT updated_at FROM issues WHERE repo = 'OWNER/D'"), [(None,)])


class FetchAllTests(unittest.TestCase):
    def test_limit_grows_until_a_short_answer(self):
        seen = []

        def fetch(limit):
            seen.append(limit)
            return list(range(min(limit, 5000)))

        rows, complete = delta.fetch_all(fetch)
        self.assertTrue(complete)
        self.assertEqual(len(rows), 5000)
        self.assertEqual(seen, [1000, 4000, 16000])

    def test_cap_reached_is_incomplete(self):
        rows, complete = delta.fetch_all(lambda limit: list(range(limit)), cap=4000)
        self.assertFalse(complete)
        self.assertEqual(len(rows), 4000)

    def test_exactly_the_limit_asks_once_more(self):
        seen = []

        def fetch(limit):
            seen.append(limit)
            return list(range(1000))

        rows, complete = delta.fetch_all(fetch)
        self.assertTrue(complete)
        self.assertEqual(seen, [1000, 4000])


if __name__ == '__main__':
    unittest.main()
