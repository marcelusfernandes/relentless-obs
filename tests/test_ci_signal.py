"""CI signal comes from commit statuses and Actions runs only; check runs are never requested."""
import ast
import os
import unittest
from unittest import mock

from ingest import ci_signal
from ingest import ingest as ingest_mod
from scorer import score_dogfood

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHA = 'a' * 40
REPO = 'OWNER/REPO'


def run(status='completed', conclusion='success', wf=1, number=1, attempt=1, event='pull_request'):
    return {'workflow_id': wf, 'run_number': number, 'run_attempt': attempt, 'event': event, 'status': status, 'conclusion': conclusion}


class FakeApi:
    """Answers the two allowed endpoints; anything touching check runs answers 403, like the real token."""

    def __init__(self, statuses=(), runs=(), combined='pending', fail=None):
        self.statuses, self.runs, self.combined, self.fail, self.calls = list(statuses), list(runs), combined, fail, []

    def __call__(self, path):
        self.calls.append(path)
        if 'check-runs' in path or 'check_runs' in path:
            raise RuntimeError('gh api %s: HTTP 403: Resource not accessible by personal access token' % path)
        if self.fail:
            raise RuntimeError(self.fail)
        if '/status' in path:
            return {'state': self.combined, 'total_count': len(self.statuses), 'statuses': [{'context': 'ci/x', 'state': s} for s in self.statuses]}
        if '/actions/runs' in path:
            return {'total_count': len(self.runs), 'workflow_runs': self.runs}
        if '/pulls/' in path:
            return {'head': {'sha': SHA}}
        raise AssertionError('unexpected path ' + path)


class ClassifyTests(unittest.TestCase):
    def test_no_statuses_and_no_runs_is_unknown_never_passing(self):
        self.assertEqual(ci_signal.classify([], []), 'unknown')
        self.assertEqual(ci_signal.classify(None, None), 'unknown')
        # GitHub reports a SHA without statuses as combined "pending" or "success"; only the list counts
        for combined in ('pending', 'success'):
            api = FakeApi(combined=combined)
            self.assertEqual(ci_signal.ci_for_sha(api, REPO, SHA), {'state': 'unknown', 'statuses': 0, 'runs': 0})

    def test_mapping_from_statuses_and_workflow_runs(self):
        c = ci_signal.classify
        self.assertEqual(c([{'state': 'success'}], []), 'passing')
        self.assertEqual(c([], [run(conclusion='success')]), 'passing')
        self.assertEqual(c([], [run(conclusion='skipped'), run(wf=2, conclusion='neutral')]), 'passing')
        self.assertEqual(c([{'state': 'success'}], [run(conclusion='failure')]), 'failing')
        self.assertEqual(c([{'state': 'error'}], [run()]), 'failing')
        self.assertEqual(c([], [run(conclusion='cancelled')]), 'failing')
        self.assertEqual(c([], [run(status='in_progress', conclusion=None)]), 'pending')
        self.assertEqual(c([{'state': 'pending'}], [run()]), 'pending')
        self.assertEqual(c([], [run(conclusion='failure'), run(wf=2, status='queued', conclusion=None)]), 'failing')

    def test_a_rerun_supersedes_the_failed_attempt(self):
        runs = ci_signal.latest_runs([run(conclusion='failure', number=1), run(conclusion='success', number=2), run(wf=2, number=7)])
        self.assertEqual(len(runs), 2)
        self.assertEqual(ci_signal.classify([], runs), 'passing')


class NoCheckRunsTests(unittest.TestCase):
    def test_check_runs_403_does_not_fail_and_is_never_requested(self):
        api = FakeApi(statuses=['success'], runs=[run()])
        out = ci_signal.ci_for_pr(api, REPO, {'number': 3, 'headRefOid': SHA})
        self.assertEqual(out, {'state': 'passing', 'statuses': 1, 'runs': 1})
        self.assertEqual(len(api.calls), 2)
        self.assertTrue(all('check-runs' not in p and 'check_runs' not in p for p in api.calls), api.calls)
        self.assertTrue(any('/actions/runs?head_sha=' + SHA in p for p in api.calls))

    def test_a_check_run_node_in_old_cached_rollup_is_ignored(self):
        pr = {'number': 3, 'headRefOid': SHA, 'statusCheckRollup': [{'__typename': 'CheckRun', 'name': 'lint', 'conclusion': 'FAILURE'}]}
        self.assertEqual(ingest_mod.ci_status(REPO, pr, api=FakeApi(statuses=['success'])), 'passing')

    def test_api_error_degrades_to_unknown_without_raising(self):
        api = FakeApi(fail='gh api x: HTTP 403')
        with mock.patch('sys.stderr'):
            self.assertEqual(ingest_mod.ci_status(REPO, {'number': 3, 'headRefOid': SHA}, api=api), 'unknown')

    def test_pr_without_head_sha_looks_it_up_and_without_signal_is_unknown(self):
        api = FakeApi()
        self.assertEqual(ingest_mod.ci_status(REPO, {'number': 9}, api=api), 'unknown')
        self.assertIn('repos/%s/pulls/9' % REPO, api.calls)

    def test_no_code_path_names_status_check_rollup_or_check_runs(self):
        bad = ('statusCheckRollup', 'check-runs', 'check_runs', 'checkRun')
        for sub in ('ingest', 'scorer'):
            for name in sorted(os.listdir(os.path.join(ROOT, sub))):
                if not name.endswith('.py'):
                    continue
                with open(os.path.join(ROOT, sub, name)) as fh:
                    tree = ast.parse(fh.read())
                docs = {id(n.body[0].value) for n in ast.walk(tree)
                        if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                        and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
                for n in ast.walk(tree):
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                        for b in bad:
                            self.assertNotIn(b, n.value, '%s/%s requests %s' % (sub, name, b))


class ScorerTests(unittest.TestCase):
    def test_ci_info_green_only_with_a_passing_signal(self):
        pr = {'number': 3, 'headRefOid': SHA, 'headRefName': 'b'}
        with mock.patch.object(score_dogfood, 'gh_json', return_value=[]):
            self.assertFalse(score_dogfood.ci_info(REPO, dict(pr), api=FakeApi())['green'])
            self.assertTrue(score_dogfood.ci_info(REPO, dict(pr), api=FakeApi(statuses=['success']))['green'])
            self.assertFalse(score_dogfood.ci_info(REPO, dict(pr), api=FakeApi(runs=[run(conclusion='failure')]))['green'])

    def test_load_prs_does_not_request_the_rollup(self):
        listed = [{'number': 3, 'state': 'OPEN', 'mergedAt': None, 'createdAt': '2026-01-01T00:00:00Z', 'headRefName': 'relentless/3',
                   'headRefOid': SHA, 'closingIssuesReferences': [], 'title': 't'}]
        with mock.patch.object(score_dogfood, 'gh_json', return_value=listed) as gj, \
                mock.patch.object(score_dogfood, 'ci_for_pr', return_value={'state': 'passing', 'statuses': 1, 'runs': 0}):
            by_issue = score_dogfood.load_prs(REPO)
        self.assertNotIn('statusCheckRollup', ' '.join(gj.call_args.args))
        self.assertEqual(by_issue[3][0]['ciSignal']['state'], 'passing')


if __name__ == '__main__':
    unittest.main()
