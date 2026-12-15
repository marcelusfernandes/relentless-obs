"""Deterministic growth keys and the judge call contract."""
import datetime
import importlib.util
import os
import pathlib
import unittest

from scorer.eligibility import (
    growth_key,
    judge_eligible,
    judge_key,
    prompt_sha256,
    select_deterministic,
)
from scorer.judge_runner import apply_judge, assemble_judge_user_message, judge_enabled

NOW = datetime.datetime(2026, 6, 1, 12, 0, tzinfo=datetime.timezone.utc)
PROMPT = 'grade the session'
MODEL = 'PROVIDER/MODEL_ID'


def _load_score_dogfood():
    path = pathlib.Path(__file__).resolve().parents[1] / 'scorer' / 'score_dogfood.py'
    spec = importlib.util.spec_from_file_location('score_dogfood_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GrowthTests(unittest.TestCase):
    def test_key_changes_with_timestamp_or_count(self):
        base = growth_key('OWNER/REPO#1', '2026-06-01T00:00:00Z', 3)
        self.assertNotEqual(base, growth_key('OWNER/REPO#1', '2026-06-01T00:00:00Z', 4))
        self.assertNotEqual(base, growth_key('OWNER/REPO#1', '2026-06-01T00:05:00Z', 3))

    def test_selects_only_sessions_that_grew(self):
        sessions = [
            {'session_id': 'a', 'last_observation_at': 't1', 'observation_count': 2},
            {'session_id': 'b', 'last_observation_at': 't1', 'observation_count': 2},
        ]
        previous = {'a': growth_key('a', 't1', 2)}
        self.assertEqual(select_deterministic(sessions, previous), ['b'])

    def test_fingerprint_includes_growth_key(self):
        module = _load_score_dogfood()
        obs = [{
            'startTime': '2026-06-01T00:00:00Z',
            'endTime': '2026-06-01T00:00:01Z',
            'totalCost': 0,
            'traceId': 't',
            'level': 'DEFAULT',
        }]
        module.growth_key = lambda *args: 'SENTINEL-A'
        first = module.fingerprint('OWNER/REPO#1', 1, obs, None, [], ())
        module.growth_key = lambda *args: 'SENTINEL-B'
        second = module.fingerprint('OWNER/REPO#1', 1, obs, None, [], ())
        self.assertNotEqual(first, second)


class JudgeTests(unittest.TestCase):
    def test_open_session_spends_nothing(self):
        calls = []

        def complete(session, prompt, model):
            calls.append(session['session_id'])
            return {'value': 1, 'comment': 'x', 'tokens': 9}

        def upsert(key, answer):
            raise AssertionError('upsert before a closed session')

        session = {
            'session_id': 'OWNER/REPO#7',
            'pr_state': 'open',
            'pr_merged': False,
            'last_observation_at': NOW - datetime.timedelta(minutes=1),
        }
        calls_n, tokens = apply_judge([session], set(), PROMPT, MODEL, NOW, complete, upsert)
        self.assertEqual((calls_n, tokens, calls), (0, 0, []))

    def test_quiet_or_closed_sessions_are_eligible(self):
        self.assertFalse(judge_eligible('open', False, NOW - datetime.timedelta(minutes=9), NOW))
        self.assertTrue(judge_eligible('open', False, NOW - datetime.timedelta(minutes=11), NOW))
        self.assertTrue(judge_eligible('merged', True, NOW, NOW))
        self.assertTrue(judge_eligible('closed', False, NOW, NOW))
        self.assertFalse(judge_eligible('open', False, None, NOW))

    def test_upsert_only_after_the_answer_and_not_twice(self):
        order = []
        done = set()

        def complete(session, prompt, model):
            order.append('complete')
            self.assertEqual(model, MODEL)
            return {'value': 4, 'comment': 'grounded', 'tokens': 15}

        def upsert(key, answer):
            order.append('upsert')
            self.assertEqual(answer['value'], 4)
            self.assertEqual(key[0], 'OWNER/REPO#7')
            self.assertEqual(key[1], prompt_sha256(PROMPT))
            self.assertEqual(key[2], MODEL)

        session = {
            'session_id': 'OWNER/REPO#7',
            'pr_state': 'merged',
            'pr_merged': True,
            'last_observation_at': NOW,
        }
        calls_n, tokens = apply_judge([session], done, PROMPT, MODEL, NOW, complete, upsert)
        self.assertEqual((calls_n, tokens, order), (1, 15, ['complete', 'upsert']))
        self.assertEqual(done, {judge_key('OWNER/REPO#7', prompt_sha256(PROMPT), MODEL)})
        again, again_tokens = apply_judge([session], done, PROMPT, MODEL, NOW, complete, upsert)
        self.assertEqual((again, again_tokens), (0, 0))
        self.assertEqual(order, ['complete', 'upsert'])

    def test_failed_judge_does_not_upsert(self):
        def complete(session, prompt, model):
            raise RuntimeError('model failed')

        def upsert(key, answer):
            raise AssertionError('upserted a failed judgement')

        session = {'session_id': 'OWNER/REPO#7', 'pr_state': 'closed', 'pr_merged': False, 'last_observation_at': NOW}
        state = {}
        calls_n, tokens = apply_judge([session], state, PROMPT, MODEL, NOW, complete, upsert, max_attempts=5)
        self.assertEqual((calls_n, tokens), (1, 0))
        info = state[judge_key('OWNER/REPO#7', prompt_sha256(PROMPT), MODEL)]
        self.assertEqual(info['status'], 'retry')
        self.assertEqual(info['attempts'], 1)
        self.assertGreater(info['next_retry_at'], NOW)


class JudgeGuardTests(unittest.TestCase):
    def _session(self, sid, state='merged'):
        return {
            'session_id': sid,
            'pr_state': state,
            'pr_merged': state == 'merged',
            'last_observation_at': NOW,
            'pr_title': 'Fix the widget',
            'input': 'trace input',
            'output': 'trace output',
            'observations': [{'type': 'TOOL', 'name': 'delegate_reviewer', 'input': 'diff', 'output': 'verdict'}],
        }

    def test_one_failure_does_not_stop_the_next_session(self):
        seen = []

        def complete(session, prompt, model):
            seen.append(session['session_id'])
            if session['session_id'].endswith('#1'):
                raise RuntimeError('temporary')
            return {'value': 3, 'comment': 'ok', 'tokens': 4}

        upserts = []
        state = {}
        calls_n, tokens = apply_judge(
            [self._session('OWNER/REPO#1'), self._session('OWNER/REPO#2')],
            state, PROMPT, MODEL, NOW, complete, lambda key, answer: upserts.append(key))
        self.assertEqual(seen, ['OWNER/REPO#1', 'OWNER/REPO#2'])
        self.assertEqual(calls_n, 2)
        self.assertEqual(tokens, 4)
        self.assertEqual(len(upserts), 1)

    def test_backoff_and_give_up(self):
        def complete(session, prompt, model):
            raise RuntimeError('still down')

        state = {}
        key_session = self._session('OWNER/REPO#9')
        apply_judge([key_session], state, PROMPT, MODEL, NOW, complete, lambda *a: None, max_attempts=2)
        key = judge_key('OWNER/REPO#9', prompt_sha256(PROMPT), MODEL)
        self.assertEqual(state[key]['status'], 'retry')
        later = state[key]['next_retry_at']
        calls = []
        apply_judge([key_session], state, PROMPT, MODEL, later - datetime.timedelta(seconds=1),
                    lambda *a: calls.append(1), lambda *a: None, max_attempts=2)
        self.assertEqual(calls, [])
        apply_judge([key_session], state, PROMPT, MODEL, later, complete, lambda *a: None, max_attempts=2)
        self.assertEqual(state[key]['status'], 'gave_up')
        apply_judge([key_session], state, PROMPT, MODEL, later + datetime.timedelta(hours=1),
                    lambda *a: calls.append(1), lambda *a: None)
        self.assertEqual(calls, [])

    def test_call_cap(self):
        def complete(session, prompt, model):
            return {'value': 1, 'comment': 'x', 'tokens': 1}

        sessions = [self._session('OWNER/REPO#%d' % n) for n in range(5)]
        calls_n, _tokens = apply_judge(sessions, {}, PROMPT, MODEL, NOW, complete, lambda *a: None, max_calls=2)
        self.assertEqual(calls_n, 2)

    def test_message_includes_trace_text_and_truncates(self):
        session = self._session('OWNER/REPO#3')
        session['input'] = 'A' * 2000
        text = assemble_judge_user_message(session, token_budget=80)
        self.assertIn('PR title: Fix the widget', text)
        self.assertIn('PR state: merged', text)
        self.assertIn('delegate_reviewer', text)
        self.assertIn('trace output', text)
        self.assertLessEqual(len(text), 80 * 4)
        self.assertIn('[truncated]', text)

    def test_judge_disabled_by_default(self):
        old = os.environ.pop('JUDGE_ENABLED', None)
        try:
            self.assertFalse(judge_enabled())
        finally:
            if old is not None:
                os.environ['JUDGE_ENABLED'] = old
