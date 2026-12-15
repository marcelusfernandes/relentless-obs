"""Deterministic growth keys and the judge call contract."""
import datetime
import importlib.util
import pathlib
import unittest

from scorer.eligibility import (
    growth_key,
    judge_eligible,
    judge_key,
    prompt_sha256,
    select_deterministic,
)
from scorer.judge_runner import apply_judge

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
        with self.assertRaises(RuntimeError):
            apply_judge([session], set(), PROMPT, MODEL, NOW, complete, upsert)
