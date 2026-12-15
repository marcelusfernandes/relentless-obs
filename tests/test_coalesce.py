"""Coalescing: a burst is one run, or two if one was already in progress."""
import datetime
import unittest

from ingest.coalesce import plan
from ingest.lock import try_advisory

T0 = datetime.datetime(2026, 6, 1, tzinfo=datetime.timezone.utc)


class CoalesceTests(unittest.TestCase):
    def test_burst_of_ten_is_one_run_after_the_window(self):
        created = [T0 + datetime.timedelta(seconds=i) for i in range(10)]
        action, _wait = plan(created, T0 + datetime.timedelta(seconds=20), None)
        self.assertEqual(action, 'wait')
        action, wait = plan(created, T0 + datetime.timedelta(seconds=30), None)
        self.assertEqual(action, 'run')
        self.assertEqual(wait, 0.0)

    def test_in_flight_run_plus_burst_is_at_most_two(self):
        created = [T0] * 10
        action, _wait = plan(created, T0 + datetime.timedelta(seconds=1), None, busy=True)
        self.assertEqual(action, 'busy')
        action, _wait = plan(created, T0 + datetime.timedelta(seconds=30), T0, busy=False)
        self.assertEqual(action, 'run')

    def test_fallback_when_idle(self):
        action, _wait = plan([], T0, None)
        self.assertEqual(action, 'fallback')
        action, _wait = plan([], T0 + datetime.timedelta(seconds=60), T0)
        self.assertEqual(action, 'idle')
        action, _wait = plan([], T0 + datetime.timedelta(seconds=300), T0)
        self.assertEqual(action, 'fallback')


class _Cursor:
    def __init__(self, held):
        self.held = held
        self.sql = ''

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchone(self):
        if 'pg_try_advisory_lock' in self.sql:
            if self.held[0]:
                return (False,)
            self.held[0] = True
            return (True,)
        return (True,)


class _Conn:
    def __init__(self):
        self.held = [False]
        self.cur = _Cursor(self.held)

    def cursor(self):
        return self.cur


class LockTests(unittest.TestCase):
    def test_advisory_lock_is_single_writer(self):
        conn = _Conn()
        self.assertTrue(try_advisory(conn))
        self.assertFalse(try_advisory(conn))
        self.assertIn('pg_try_advisory_lock', conn.cur.sql)
