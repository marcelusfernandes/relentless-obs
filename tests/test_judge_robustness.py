"""Judge robustness: missing-verdict backoff, clip priority, trace ordering, empty spans."""
import datetime
import unittest
from unittest import mock

from scorer import judge_runner
from scorer.eligibility import judge_key, prompt_sha256
from scorer.judge_runner import (
    apply_judge, assemble_judge_user_message, fetch_langfuse_material, newest_first, select_verdict,
)

NOW = datetime.datetime(2026, 6, 1, 12, 0, tzinfo=datetime.timezone.utc)
PROMPT = 'grade the session'
MODEL = 'PROVIDER/MODEL_ID'


def _session(sid, **extra):
    session = {
        'session_id': sid,
        'pr_state': 'merged',
        'pr_merged': True,
        'last_observation_at': NOW,
        'pr_title': 'Fix the widget',
        'has_verdict': True,
        'input': 'trace input',
        'output': 'trace output',
        'observations': [],
        'verdicts': [],
    }
    session.update(extra)
    return session


class MissingVerdictBackoffTests(unittest.TestCase):
    def test_has_verdict_but_traces_lag_is_not_scored_then_recorded_missing(self):
        session = _session('OWNER/REPO#1')
        key = judge_key('OWNER/REPO#1', prompt_sha256(PROMPT), MODEL)
        state, calls, upserts, failures = {}, [], [], []

        def run(now, fetch_result):
            apply_judge([session], state, PROMPT, MODEL, now,
                        lambda *a: calls.append(1) or {'value': 1, 'comment': 'x', 'tokens': 1},
                        lambda k, a: upserts.append(k), fetch=lambda s: fetch_result,
                        on_failure=lambda k, rec: failures.append(rec), max_attempts=3)

        run(NOW, {'verdicts': []})
        self.assertEqual(state[key]['status'], 'retry')
        self.assertEqual(state[key]['attempts'], 1)
        self.assertEqual(calls, [])
        self.assertEqual(upserts, [])
        # Still waiting on backoff: no fetch result is even looked at.
        retry_at = state[key]['next_retry_at']
        run(retry_at - datetime.timedelta(seconds=1), {'verdicts': []})
        self.assertEqual(state[key]['attempts'], 1)
        run(retry_at, {'verdicts': []})
        self.assertEqual(state[key]['attempts'], 2)
        run(state[key]['next_retry_at'], {'verdicts': []})
        self.assertEqual(state[key]['status'], 'gave_up')
        self.assertIn('verdict not found', state[key]['error'])
        self.assertEqual(calls, [])
        self.assertEqual(upserts, [])
        self.assertEqual(len(failures), 3)
        # Once given up it is never fetched or scored again.
        run(NOW + datetime.timedelta(days=1), {'verdicts': [{'name': 'apply_review_verdict', 'input': 'v', 'output': ''}]})
        self.assertEqual(calls, [])

    def test_verdict_appearing_on_a_retry_is_scored(self):
        session = _session('OWNER/REPO#2')
        state, upserts = {}, []
        apply_judge([session], state, PROMPT, MODEL, NOW, lambda *a: {'value': 4, 'comment': 'ok', 'tokens': 1},
                    lambda k, a: upserts.append(k), fetch=lambda s: {'verdicts': []})
        key = judge_key('OWNER/REPO#2', prompt_sha256(PROMPT), MODEL)
        found = {'verdicts': [{'name': 'apply_review_verdict', 'input': 'v', 'output': '', 'startTime': 'T'}]}
        apply_judge([session], state, PROMPT, MODEL, state[key]['next_retry_at'],
                    lambda *a: {'value': 4, 'comment': 'ok', 'tokens': 1},
                    lambda k, a: upserts.append(k), fetch=lambda s: found)
        self.assertEqual(upserts, [key])
        self.assertEqual(state[key]['status'], 'applied')

    def test_unknown_has_verdict_stays_silent(self):
        session = _session('OWNER/REPO#3', has_verdict=None)
        state = {}
        apply_judge([session], state, PROMPT, MODEL, NOW, lambda *a: {}, lambda *a: None,
                    fetch=lambda s: {'verdicts': []})
        self.assertEqual(state, {})


class ClipBudgetTests(unittest.TestCase):
    def test_long_body_does_not_truncate_the_verdict(self):
        verdict_input = 'VERDICT-START ' + ('review text ' * 150) + ' VERDICT-END'
        session = _session(
            'OWNER/REPO#4',
            input='B' * 50000,
            output='C' * 50000,
            observations=[{'type': 'TOOL', 'name': 'other', 'input': 'D' * 50000, 'output': ''}],
            verdicts=[{'name': 'apply_review_verdict', 'input': verdict_input, 'output': 'ok',
                       'startTime': '2026-06-01T11:00:00Z'}],
        )
        text = assemble_judge_user_message(session, token_budget=1000)
        self.assertLessEqual(len(text), 1000 * 4)
        self.assertIn(verdict_input, text)
        self.assertIn('[truncated]', text)
        verdict_part = text.split('apply_review_verdict call output:')[0]
        self.assertNotIn('[truncated]', verdict_part)

    def test_verdict_alone_over_budget_is_still_clipped_to_budget(self):
        session = _session('OWNER/REPO#5', verdicts=[
            {'name': 'apply_review_verdict', 'input': 'V' * 10000, 'output': '', 'startTime': 'T'}])
        text = assemble_judge_user_message(session, token_budget=100)
        self.assertLessEqual(len(text), 400)


class TraceOrderingTests(unittest.TestCase):
    def test_listing_asks_for_newest_first_and_uses_the_newest_five(self):
        traces = [{'id': 't%d' % n, 'timestamp': '2026-06-01T%02d:00:00Z' % n} for n in range(8)]
        listing = {'data': list(traces)}  # oldest first, as a server might return it
        seen = []

        def fake_get(path):
            seen.append(path)
            if path.startswith('/api/public/traces?'):
                return listing
            tid = path.rsplit('/', 1)[1]
            return {'id': tid, 'input': 'in-' + tid, 'output': 'out-' + tid, 'observations': []}

        with mock.patch.object(judge_runner, '_lf_get', fake_get):
            material = fetch_langfuse_material('OWNER/REPO#6')
        self.assertIn('orderBy=timestamp.desc', seen[0])
        self.assertEqual([p.rsplit('/', 1)[1] for p in seen[1:]], ['t7', 't6', 't5', 't4', 't3'])
        self.assertTrue(material['input'].startswith('in-t7'))

    def test_newest_first_helper_puts_untimestamped_traces_last(self):
        ordered = newest_first([
            {'id': 'a', 'timestamp': '2026-06-01T01:00:00Z'},
            {'id': 'none'},
            {'id': 'c', 'timestamp': '2026-06-01T03:00:00Z'},
            {'id': 'b', 'timestamp': '2026-06-01T02:00:00Z'},
        ])
        self.assertEqual([t['id'] for t in ordered], ['c', 'b', 'a', 'none'])


class EmptySpanTests(unittest.TestCase):
    def test_empty_verdict_span_is_not_selected(self):
        session = _session('OWNER/REPO#7', verdicts=[
            {'name': 'apply_review_verdict', 'input': 'real', 'output': '', 'startTime': '2026-06-01T10:00:00Z'},
            {'name': 'apply_review_verdict', 'input': '', 'output': 'null', 'startTime': '2026-06-01T11:00:00Z'},
            {'name': 'apply_review_verdict', 'input': None, 'output': None, 'startTime': '2026-06-01T12:00:00Z'},
        ])
        self.assertEqual(select_verdict(session)['input'], 'real')
        session['verdicts'] = session['verdicts'][1:]
        self.assertIsNone(select_verdict(session))

    def test_session_with_only_empty_spans_is_not_judged(self):
        session = _session('OWNER/REPO#8', verdicts=[
            {'name': 'apply_review_verdict', 'input': '', 'output': '', 'startTime': 'T'}])
        calls = []
        apply_judge([session], {}, PROMPT, MODEL, NOW, lambda *a: calls.append(1), lambda *a: None)
        self.assertEqual(calls, [])

    def test_fetch_and_message_drop_empty_spans(self):
        trace = {'id': 't1', 'input': 'i', 'output': 'o', 'observations': [
            {'name': 'apply_review_verdict', 'type': 'TOOL', 'input': None, 'output': None, 'startTime': 'T'},
            {'name': 'noise', 'type': 'SPAN', 'input': '', 'output': None, 'startTime': 'T'},
            {'name': 'delegate_reviewer', 'type': 'TOOL', 'input': 'diff', 'output': '', 'startTime': 'T'},
        ]}

        def fake_get(path):
            return {'data': [{'id': 't1', 'timestamp': 'X'}]} if path.startswith('/api/public/traces?') else trace

        with mock.patch.object(judge_runner, '_lf_get', fake_get):
            material = fetch_langfuse_material('OWNER/REPO#9')
        self.assertEqual(material['verdicts'], [])
        self.assertEqual([o['name'] for o in material['observations']], ['delegate_reviewer'])
        session = _session('OWNER/REPO#9', observations=[
            {'type': 'SPAN', 'name': 'noise', 'input': '', 'output': ''}, 'plain text', ''])
        text = assemble_judge_user_message(session)
        self.assertNotIn('noise', text)
        self.assertIn('plain text', text)


if __name__ == '__main__':
    unittest.main()
