"""Incremental merge keeps rows the delta did not return."""
import unittest

from ingest.delta import gather_sources, github_search_day, observation_from

NOW = '2026-06-02T00:00:00Z'
UNTIL = '2026-06-03T00:00:00Z'


class DeltaTests(unittest.TestCase):
    def test_window_moves_back_by_the_overlap(self):
        start, mode = observation_from('2026-06-02T12:00:00Z', 1, '2026-01-01')
        self.assertEqual(mode, 'incremental')
        self.assertEqual(start, '2026-06-02T11:00:00Z')
        self.assertEqual(github_search_day('2026-06-02T12:00:00Z', 1), '2026-06-01')
        full, mode = observation_from(None, 1, '2026-01-01')
        self.assertEqual((full, mode), ('2026-01-01T00:00:00Z', 'full'))

    def test_delta_merges_and_keeps_untouched_rows(self):
        cache = {
            'github_cursor': '2026-06-01T00:00:00Z',
            'langfuse_cursor': '2026-06-01T00:00:00Z',
            'issues': [{'number': 1, 'title': 'old'}],
            'prs': [{'number': 9, 'title': 'old pr'}],
            'obs': [{'id': 'o1', 'sessionId': 'OWNER/REPO#1'}],
            'scores': [{'id': 's1', 'name': 'resolved'}],
        }
        seen = {}

        def fetch_issues(day):
            seen['issue_day'] = day
            self.assertIsNotNone(day)
            return [{'number': 2, 'title': 'new'}]

        def fetch_prs(day):
            return [{'number': 9, 'title': 'updated pr'}]

        def fetch_obs(start, until):
            seen['obs_start'] = start
            return [{'id': 'o2', 'sessionId': 'OWNER/REPO#2'}]

        def fetch_scores(since):
            self.assertEqual(since, '2026-05-31T23:00:00Z')
            return [{'id': 's1', 'name': 'resolved', 'value': 1}, {'id': 's2', 'name': 'cost_total'}]

        issues, prs, obs, scores, payload = gather_sources(
            cache, '2026-01-01', UNTIL, NOW, 1, 1, fetch_issues, fetch_prs, fetch_obs, fetch_scores)
        self.assertEqual(sorted(row['number'] for row in issues), [1, 2])
        self.assertEqual([row for row in prs if row['number'] == 9][0]['title'], 'updated pr')
        self.assertEqual(sorted(row['id'] for row in obs), ['o1', 'o2'])
        self.assertEqual(sorted(row['id'] for row in scores), ['s1', 's2'])
        self.assertEqual([row for row in scores if row['id'] == 's1'][0]['value'], 1)
        self.assertEqual(payload['github_mode'], 'delta')
        self.assertEqual(payload['langfuse_mode'], 'incremental')
        self.assertEqual(payload['github_cursor'], NOW)
        self.assertEqual(seen['obs_start'], '2026-05-31T23:00:00Z')

    def test_empty_cache_is_a_full_fetch(self):
        def fetch_issues(day):
            self.assertIsNone(day)
            return [{'number': 1}]

        def fetch_prs(day):
            self.assertIsNone(day)
            return []

        def fetch_obs(start, until):
            self.assertTrue(start.startswith('2026-01-01'))
            return []

        def fetch_scores(since):
            self.assertIsNone(since)
            return []

        _i, _p, _o, _s, payload = gather_sources(
            None, '2026-01-01', UNTIL, NOW, 1, 1, fetch_issues, fetch_prs, fetch_obs, fetch_scores)
        self.assertEqual(payload['github_mode'], 'full')
        self.assertEqual(payload['langfuse_mode'], 'full')


if __name__ == '__main__':
    unittest.main()
