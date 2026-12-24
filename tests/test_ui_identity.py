"""Board UI after the 23/12 security review: identity by account id, repository access
checked with the person's own token (at sign-in and again while the session lives),
token expiry required, and ended sessions swept without a new request. No network.
"""
import json
import threading
import time
import unittest

from ui import app as appmod
from ui import github as ghmod
from ui import sessions as sessmod
from ui_fakes import (CLIENT_ID, USER_IDS, Clock, callback, make_app, set_cookie_value, sign_in, start_login,
                      user_token)


def revokes(http):
    return [json.loads(c['body'])['access_token'] for c in http.calls_to('DELETE', '/applications/%s/token' % CLIENT_ID)]


class IdentityTests(unittest.TestCase):
    def test_a_reused_login_with_another_id_is_refused(self):
        """Someone who takes over the name "alice" after a rename does not inherit her access."""
        app, _store, http = make_app()
        http.add_user('alice', user_id=987654)
        state, nonce = start_login(app)
        response = callback(app, 'alice', state, nonce)
        self.assertEqual(response.status, 403)
        self.assertIsNone(set_cookie_value(response, '__Host-obs_board'))
        self.assertEqual(app.sessions.count(), 0)
        self.assertEqual(revokes(http), [user_token('alice')])

    def test_a_renamed_decider_keeps_access_and_shows_the_new_login(self):
        app, _store, http = make_app()
        http.users[user_token('alice')]['login'] = 'alice-renamed'
        cookies, _csrf = sign_in(app, 'alice')
        self.assertEqual(app.handle('GET', '/api/me', cookies).json()['login'], 'alice-renamed')

    def test_user_without_a_numeric_id_gets_502_and_no_session(self):
        app, _store, http = make_app()
        for bad in (None, '1001', True, 0, -1):
            with self.subTest(id=bad):
                http.users[user_token('alice')]['id'] = bad
                state, nonce = start_login(app)
                self.assertIn(callback(app, 'alice', state, nonce).status, (403, 502))
        self.assertEqual(app.sessions.count(), 0)

    def test_session_is_keyed_to_the_account_id(self):
        app, _store, _http = make_app()
        cookies, _csrf = sign_in(app, 'bob')
        session = app.sessions.get(cookies['Cookie'].split('=', 1)[1])
        self.assertEqual(session.user_id, USER_IDS['bob'])
        self.assertEqual(repr(session), 'Session(user_id=%d)' % USER_IDS['bob'])

    def test_decider_ids_fail_closed(self):
        self.assertEqual(appmod.parse_decider_ids(['1001', ' 1002 ', '']), frozenset({1001, 1002}))
        self.assertEqual(appmod.parse_decider_ids([1001, 1002]), frozenset({1001, 1002}))
        for bad in (['1001', 'alice'], ['0'], ['-1'], ['1e3'], [True], ['1' * 21]):
            self.assertEqual(appmod.parse_decider_ids(bad), frozenset(), bad)

    def test_account_id_helper(self):
        self.assertEqual(ghmod.account_id({'id': 5}), 5)
        for bad in ({}, {'id': '5'}, {'id': True}, {'id': 0}, {'id': -3}, {'id': 1.5}, None):
            self.assertIsNone(ghmod.account_id(bad), bad)


class SignInAccessTests(unittest.TestCase):
    def test_decider_without_access_to_the_repo_is_refused_and_revoked(self):
        app, _store, http = make_app()
        http.repo_denied.add(user_token('alice'))
        state, nonce = start_login(app)
        response = callback(app, 'alice', state, nonce)
        self.assertEqual(response.status, 403)
        self.assertIn(b'cannot read the board repository', response.body)
        self.assertEqual(app.sessions.count(), 0)
        self.assertEqual(revokes(http), [user_token('alice')])
        check = http.calls_to('GET', '/repos/OWNER/REPO')[0]
        self.assertEqual(check['headers']['Authorization'], 'Bearer ' + user_token('alice'))

    def test_access_check_answers_for_another_repo_or_no_pull_are_denied(self):
        app, _store, http = make_app()
        for answer in ({'full_name': 'OTHER/REPO', 'permissions': {'pull': True}},
                       {'full_name': 'OWNER/REPO', 'permissions': {'pull': False}}, ['x']):
            with self.subTest(answer=answer):
                http.overrides[('GET', r'/repos/OWNER/REPO$')] = (200, {}, json.dumps(answer).encode())
                self.assertEqual(app.github.repo_access(user_token('alice')), 'denied')

    def test_access_check_classification(self):
        app, _store, http = make_app()
        cases = [((401, {}, b'{}'), 'revoked'), ((404, {}, b'{}'), 'denied'), ((403, {}, b'{}'), 'denied'),
                 ((410, {}, b'{}'), 'denied')]
        for answer, verdict in cases:
            http.overrides[('GET', r'/repos/OWNER/REPO$')] = answer
            self.assertEqual(app.github.repo_access(user_token('alice')), verdict, answer)
        for answer in ((403, {'Retry-After': '60'}, b'{}'), (403, {'X-RateLimit-Remaining': '0'}, b'{}'),
                       (500, {}, b'{}'), (502, {}, b'{}')):
            http.overrides[('GET', r'/repos/OWNER/REPO$')] = answer
            with self.assertRaises(ghmod.GitHubError):
                app.github.repo_access(user_token('alice'))

    def test_github_down_at_sign_in_is_502_and_no_session(self):
        app, _store, http = make_app()
        http.repo_down = True
        state, nonce = start_login(app)
        self.assertEqual(callback(app, 'alice', state, nonce).status, 502)
        self.assertEqual(app.sessions.count(), 0)
        self.assertEqual(revokes(http), [user_token('alice')])


class RecheckTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.app, self.store, self.http = make_app(clock=self.clock, keepalive_seconds=0.01)
        self.cookies, self.csrf = sign_in(self.app)
        self.base_checks = len(self.http.calls_to('GET', '/repos/OWNER/REPO'))

    def checks(self):
        return len([c for c in self.http.calls if c['url'].endswith('/repos/OWNER/REPO')]) - self.base_checks

    def test_no_recheck_inside_the_interval(self):
        for _ in range(5):
            self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 200)
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS - 1
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 200)
        self.assertEqual(self.checks(), 0)
        self.clock.now += 2
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 200)
        self.assertEqual(self.checks(), 1)

    def test_revoked_token_ends_the_session_at_the_next_check(self):
        """Revoking the app on GitHub cuts reads within ACCESS_RECHECK_SECONDS, not at session expiry."""
        self.http.repo_revoked.add(user_token('alice'))
        self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 200)
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        response = self.app.handle('GET', '/api/board', self.cookies)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.json()['error'], 'unauthorized')
        self.assertEqual(self.app.sessions.count(), 0)
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 401)
        self.assertEqual(revokes(self.http), [])  # already revoked on GitHub; nothing to revoke

    def test_lost_repo_access_ends_the_session_and_revokes(self):
        self.http.repo_denied.add(user_token('alice'))
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        reads_before = len(self.store.calls)
        self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 401)
        self.assertEqual(len(self.store.calls), reads_before)
        self.assertEqual(self.app.sessions.count(), 0)
        self.assertEqual(revokes(self.http), [user_token('alice')])

    def test_comment_is_refused_after_access_is_lost(self):
        self.http.repo_revoked.add(user_token('alice'))
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        headers = dict(self.cookies, Origin='https://board.placeholder.example', **{'X-CSRF-Token': self.csrf})
        response = self.app.handle('POST', '/api/issues/142/comments', headers, b'{"body":"hi"}')
        self.assertEqual(response.status, 401)
        self.assertEqual(self.http.calls_to('POST', '/comments'), [])

    def test_github_down_keeps_the_session_during_grace_then_503(self):
        self.http.repo_down = True
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 200)
        self.clock.now = self.clock.now - appmod.ACCESS_RECHECK_SECONDS + appmod.ACCESS_GRACE_SECONDS + 1
        response = self.app.handle('GET', '/api/board', self.cookies)
        self.assertEqual(response.status, 503)
        self.assertEqual(response.json()['error'], 'github_unavailable')
        self.assertEqual(self.app.sessions.count(), 1)
        # Retries are spaced; a burst of requests does not hammer GitHub.
        before = self.checks()
        for _ in range(5):
            self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 503)
        self.assertEqual(self.checks(), before)
        self.http.repo_down = False
        self.clock.now += appmod.ACCESS_RETRY_SECONDS
        self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 200)

    def test_event_stream_ends_when_access_is_lost(self):
        response = self.app.handle('GET', '/api/events', self.cookies)
        self.assertEqual(response.status, 200)
        stream = iter(response.stream)
        next(stream)
        next(stream)
        self.http.repo_revoked.add(user_token('alice'))
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        with self.assertRaises(StopIteration):
            for _ in range(5):
                next(stream)
        response.stream.close()
        self.assertEqual(self.app.sessions.count(), 0)

    def _held_check(self):
        """Make the next access check block until released. Returns (started, release)."""
        started, release = threading.Event(), threading.Event()
        real = self.app.github.repo_access

        def slow(token):
            started.set()
            self.assertTrue(release.wait(5))
            return real(token)
        self.app.github.repo_access = slow
        return started, release

    def _run(self, results, key):
        results[key] = self.app.handle('GET', '/api/board', self.cookies)

    def test_requests_wait_for_the_running_check_and_read_nothing_when_access_is_gone(self):
        """24/12 review: while a due check runs, another request of the session must not read."""
        self.http.repo_revoked.add(user_token('alice'))
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        started, release = self._held_check()
        reads_before = len(self.store.calls)
        results = {}
        first = threading.Thread(target=self._run, args=(results, 'first'))
        first.start()
        self.assertTrue(started.wait(5))
        second = threading.Thread(target=self._run, args=(results, 'second'))
        second.start()
        second.join(0.3)
        self.assertTrue(second.is_alive(), 'the second request must wait for the check')
        self.assertEqual(len(self.store.calls), reads_before)
        release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(results['first'].status, 401)
        self.assertEqual(results['second'].status, 401)
        self.assertEqual(results['second'].json()['error'], 'unauthorized')
        self.assertEqual(len(self.store.calls), reads_before)
        self.assertEqual(self.checks(), 1)

    def test_waiting_requests_share_one_confirmation(self):
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        started, release = self._held_check()
        results = {}
        threads = [threading.Thread(target=self._run, args=(results, i)) for i in range(4)]
        threads[0].start()
        self.assertTrue(started.wait(5))
        for t in threads[1:]:
            t.start()
        release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(sorted(r.status for r in results.values()), [200] * 4)
        self.assertEqual(self.checks(), 1)

    def test_a_request_that_cannot_get_the_result_in_time_gets_503(self):
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        raw = self.cookies['Cookie'].split('=', 1)[1]
        session = self.app.sessions.get(raw)
        reads_before = len(self.store.calls)
        saved = appmod.ACCESS_WAIT_SECONDS
        appmod.ACCESS_WAIT_SECONDS = 0.05
        self.assertTrue(session.check_lock.acquire(blocking=False))
        try:
            response = self.app.handle('GET', '/api/board', self.cookies)
        finally:
            session.check_lock.release()
            appmod.ACCESS_WAIT_SECONDS = saved
        self.assertEqual(response.status, 503)
        self.assertEqual(response.json()['error'], 'github_unavailable')
        self.assertEqual(len(self.store.calls), reads_before)
        self.assertEqual(self.app.sessions.count(), 1)
        # Not due yet: a held lock does not matter.
        self.assertEqual(self.checks(), 0)

    def test_grace_only_after_a_confirmed_failure_and_retries_are_spaced(self):
        self.http.repo_down = True
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 200)
        self.assertEqual(self.checks(), 1)
        self.clock.now += appmod.ACCESS_RETRY_SECONDS - 1
        for _ in range(3):
            self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 200)
        self.assertEqual(self.checks(), 1)
        # GitHub answers again and says the token is revoked: the next attempt ends the session.
        self.http.repo_down = False
        self.http.repo_revoked.add(user_token('alice'))
        self.clock.now += 1
        self.assertEqual(self.app.handle('GET', '/api/board', self.cookies).status, 401)
        self.assertEqual(self.checks(), 2)

    def test_a_check_that_ends_the_session_answers_401_to_whoever_waited(self):
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        raw = self.cookies['Cookie'].split('=', 1)[1]
        session = self.app.sessions.get(raw)
        self.app.sessions.drop(raw)
        self.assertEqual(self.app._access(raw, session).status, 401)
        self.assertEqual(self.checks(), 0)


class DeadlineTests(unittest.TestCase):
    """24/12 review, security and QA: the grace is measured when the failure is known, the
    next attempt counts from that failure, the clock and the session are read again after
    the call, and ACCESS_WAIT_SECONDS bounds every request, the one that started the check too."""

    def setUp(self):
        self.clock = Clock()
        self.app, self.store, self.http = make_app(clock=self.clock, keepalive_seconds=0.01)
        self.cookies, _csrf = sign_in(self.app)
        self.t0 = self.clock.now
        self.raw = self.cookies['Cookie'].split('=', 1)[1]
        self.calls = 0

    def failing_after(self, seconds):
        def call(_token):
            self.calls += 1
            self.clock.now += seconds
            raise ghmod.GitHubError(0, 'GET repo')
        self.app.github.repo_access = call

    def board(self):
        return self.app.handle('GET', '/api/board', self.cookies)

    def test_failure_known_after_the_grace_is_503_and_reads_nothing(self):
        """QA step: check starts at 297 s, the communication failure comes 5 s later."""
        for start, took in ((297, 5), (299, 12)):
            with self.subTest(start=start, took=took):
                self.setUp()
                self.failing_after(took)
                self.clock.now = self.t0 + start
                reads = len(self.store.calls)
                response = self.board()
                self.assertEqual(response.status, 503)
                self.assertEqual(response.json()['error'], 'github_unavailable')
                self.assertEqual(len(self.store.calls), reads)
                self.assertEqual(self.app.sessions.count(), 1)

    def test_failure_known_inside_the_grace_is_served(self):
        self.failing_after(5)
        self.clock.now = self.t0 + 250
        self.assertEqual(self.board().status, 200)
        self.assertEqual(self.calls, 1)

    def test_next_attempt_counts_from_the_failure(self):
        self.failing_after(8)
        self.clock.now = self.t0 + appmod.ACCESS_RECHECK_SECONDS  # due at 60 s, fails at 68 s
        self.assertEqual(self.board().status, 200)
        self.assertEqual(self.calls, 1)
        self.clock.now = self.t0 + 75   # 15 s after the start, 7 s after the failure
        self.assertEqual(self.board().status, 200)
        self.assertEqual(self.calls, 1)
        self.clock.now = self.t0 + 68 + appmod.ACCESS_RETRY_SECONDS
        self.assertEqual(self.board().status, 200)
        self.assertEqual(self.calls, 2)

    def test_session_ended_during_the_call_is_401(self):
        def call(_token):
            self.app.sessions.drop(self.raw)  # signed out in another tab while GitHub answered
            return 'ok'
        self.app.github.repo_access = call
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        reads = len(self.store.calls)
        response = self.board()
        self.assertEqual(response.status, 401)
        self.assertEqual(len(self.store.calls), reads)

    def test_total_deadline_holds_for_the_request_that_started_the_check(self):
        """QA step: the access answer is late; the initiator and a waiter both get 503 in time."""
        release = threading.Event()
        started = threading.Event()

        def call(_token):
            self.calls += 1
            started.set()
            release.wait(5)
            return 'ok'
        self.app.github.repo_access = call
        self.clock.now += appmod.ACCESS_RECHECK_SECONDS
        saved = appmod.ACCESS_WAIT_SECONDS
        appmod.ACCESS_WAIT_SECONDS = 0.2
        results, elapsed = {}, {}

        def run(key):
            began = time.monotonic()
            results[key] = self.board()
            elapsed[key] = time.monotonic() - began
        reads = len(self.store.calls)
        try:
            first = threading.Thread(target=run, args=('initiator',))
            first.start()
            self.assertTrue(started.wait(5))
            second = threading.Thread(target=run, args=('waiter',))
            second.start()
            first.join(5)
            second.join(5)
        finally:
            appmod.ACCESS_WAIT_SECONDS = saved
        for key in ('initiator', 'waiter'):
            self.assertEqual(results[key].status, 503, key)
            self.assertEqual(results[key].json()['error'], 'github_unavailable')
            self.assertLess(elapsed[key], 2, key)
        self.assertEqual(len(self.store.calls), reads)
        release.set()
        session = self.app.sessions.get(self.raw)
        for _ in range(100):
            if session.check is None:
                break
            time.sleep(0.02)
        self.assertEqual(self.board().status, 200)
        self.assertEqual(self.calls, 1)


class ExpiryTests(unittest.TestCase):
    def test_session_life_rules(self):
        self.assertIsNone(sessmod.session_life(None))
        for bad in (0, -5, 10, 60, 899, True, '28800', 1.5):
            self.assertIsNone(sessmod.session_life(bad), bad)
        self.assertEqual(sessmod.session_life(900), 600)
        self.assertEqual(sessmod.session_life(28800), 28800 - sessmod.TOKEN_MARGIN_SECONDS)
        self.assertEqual(sessmod.session_life(10 ** 9), sessmod.SESSION_MAX_SECONDS)

    def test_parse_expires_in(self):
        self.assertEqual(ghmod.parse_expires_in(28800), 28800)
        self.assertEqual(ghmod.parse_expires_in('28800'), 28800)
        for bad in (None, '', 'abc', True, 1.5, '-5', [1]):
            self.assertIsNone(ghmod.parse_expires_in(bad), bad)

    def test_token_without_usable_expiry_is_refused_and_revoked(self):
        for expires_in in (None, 0, 'abc', 10, 899):
            with self.subTest(expires_in=expires_in):
                app, _store, http = make_app()
                http.expires_in = expires_in
                state, nonce = start_login(app)
                response = callback(app, 'alice', state, nonce)
                self.assertEqual(response.status, 403)
                self.assertIn(b'expiring user tokens', response.body)
                self.assertIsNone(set_cookie_value(response, '__Host-obs_board'))
                self.assertEqual(app.sessions.count(), 0)
                self.assertEqual(revokes(http), [user_token('alice')])
                self.assertEqual(http.calls_to('GET', '/user'), [])

    def test_session_ends_before_the_token(self):
        clock = Clock()
        app, _store, http = make_app(clock=clock)
        http.expires_in = 3600
        state, nonce = start_login(app)
        response = callback(app, 'alice', state, nonce)
        self.assertEqual(response.status, 302)
        cookie = [c for c in response.header_all('Set-Cookie') if c.startswith('__Host-obs_board=')][0]
        self.assertIn('Max-Age=%d' % (3600 - sessmod.TOKEN_MARGIN_SECONDS), cookie)
        raw = set_cookie_value(response, '__Host-obs_board')
        self.assertEqual(app.sessions.get(raw).expires_at, clock.now + 3600 - sessmod.TOKEN_MARGIN_SECONDS)

    def test_create_refuses_without_expiry(self):
        store = sessmod.SessionStore(clock=Clock())
        with self.assertRaises(ValueError):
            store.create(1001, 'alice', None, None, 'token-placeholder', None)
        self.assertEqual(store.count(), 0)

    def test_sweep_removes_ended_sessions_without_a_request(self):
        clock = Clock()
        store = sessmod.SessionStore(clock=clock)
        store.create(1001, 'alice', None, None, 'token-a-placeholder', 3600)
        store.create(1002, 'bob', None, None, 'token-b-placeholder', 28800)
        store.new_state()
        self.assertEqual(store.sweep(), 0)
        clock.now += 3600
        self.assertEqual(store.sweep(), 1)
        self.assertEqual(store.count(), 1)
        self.assertEqual(len(store._states), 0)
        clock.now += 28800
        self.assertEqual(store.sweep(), 1)
        self.assertEqual(store.count(), 0)

    def test_sweep_forever_runs_on_its_own(self):
        clock = Clock()
        store = sessmod.SessionStore(clock=clock)
        store.create(1001, 'alice', None, None, 'token-placeholder', 3600)
        clock.now += 3600
        stop = threading.Event()
        rounds = []

        def fake_sleep(_seconds):
            rounds.append(1)
            if len(rounds) >= 2:
                stop.set()

        store.sweep_forever(interval=60, stop=stop, sleep=fake_sleep)
        self.assertEqual(store.count(), 0)

    def test_server_main_starts_the_sweeper(self):
        import inspect

        from ui import server
        self.assertIn('sweep_forever', inspect.getsource(server.main))


if __name__ == '__main__':
    unittest.main()
