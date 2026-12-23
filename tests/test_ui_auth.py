"""Board UI: session, allowlist, CSRF and Origin (contract sections 1 and 3). No network."""
import json
import unittest

from ui_fakes import (CLIENT_ID, ORIGIN, READ_TOKEN, Clock, callback, make_app, set_cookie_value, sign_in,
                      start_login, user_token, write_headers)

API_ROUTES = (
    ('GET', '/api/me'), ('GET', '/api/board'), ('GET', '/api/events'), ('GET', '/api/issues/142'),
    ('POST', '/api/issues/142/comments'), ('GET', '/api/unknown'), ('GET', '/api'), ('POST', '/api/board'),
    ('GET', '/api/issues/142/comments'), ('POST', '/api/issues'), ('GET', '/api/dashboard'),
)


class AnonymousTests(unittest.TestCase):
    """A1: every api/* answer without a valid session is 401 and touches neither GitHub nor Postgres."""

    def test_every_api_route_is_401_without_session(self):
        app, store, http = make_app()
        for cookie in ({}, {'Cookie': '__Host-obs_board=forged-value'}, {'Cookie': 'other=1'}):
            for method, path in API_ROUTES:
                with self.subTest(method=method, path=path, cookie=cookie):
                    headers = dict(cookie, Origin=ORIGIN, **{'X-CSRF-Token': 'x'})
                    response = app.handle(method, path, headers, b'{"body":"hi"}')
                    self.assertEqual(response.status, 401)
                    self.assertEqual(response.json()['error'], 'unauthorized')
                    self.assertEqual(response.header('Cache-Control'), 'no-store')
        self.assertEqual(http.calls, [])
        self.assertEqual(store.calls, [])

    def test_logout_without_session_is_401(self):
        app, _store, _http = make_app()
        self.assertEqual(app.handle('POST', '/auth/logout', {'Origin': ORIGIN}).status, 401)

    def test_expired_session_is_401(self):
        clock = Clock()
        app, _store, _http = make_app(clock=clock)
        cookies, _csrf = sign_in(app)
        self.assertEqual(app.handle('GET', '/api/me', cookies).status, 200)
        clock.now += 8 * 3600
        self.assertEqual(app.handle('GET', '/api/me', cookies).status, 401)

    def test_not_configured_answers_503_but_healthz_works(self):
        app, _store, _http = make_app(client_secret='')
        self.assertEqual(app.missing, ['GITHUB_OAUTH_CLIENT_SECRET'])
        self.assertEqual(app.handle('GET', '/api/board').status, 503)
        self.assertEqual(app.handle('GET', '/auth/login').status, 503)
        health = app.handle('GET', '/healthz')
        self.assertEqual(health.status, 200)
        self.assertEqual(health.json(), {'ok': True, 'configured': False})


class LoginTests(unittest.TestCase):
    def test_login_redirects_to_github_with_one_time_state(self):
        app, _store, _http = make_app()
        response = app.handle('GET', '/auth/login')
        self.assertEqual(response.status, 302)
        location = response.header('Location')
        self.assertTrue(location.startswith('https://github.com/login/oauth/authorize?'))
        self.assertIn('client_id=' + CLIENT_ID, location)
        self.assertIn('redirect_uri=https%3A%2F%2Fboard.placeholder.example%2Fauth%2Fcallback', location)
        self.assertIn('state=', location)
        state_cookie = response.header('Set-Cookie')
        for attr in ('HttpOnly', 'Secure', 'SameSite=Lax', 'Path=/', 'Max-Age=600'):
            self.assertIn(attr, state_cookie)

    def test_decider_gets_session_cookie(self):
        app, _store, http = make_app()
        state, nonce = start_login(app)
        response = callback(app, 'alice', state, nonce)  # allowlist has "Alice": case-insensitive
        self.assertEqual(response.status, 302)
        self.assertEqual(response.header('Location'), ORIGIN + '/')
        session_cookie = [c for c in response.header_all('Set-Cookie') if c.startswith('__Host-obs_board=')][0]
        for attr in ('HttpOnly', 'Secure', 'SameSite=Lax', 'Path=/'):
            self.assertIn(attr, session_cookie)
        self.assertEqual(app.sessions.count(), 1)
        me = app.handle('GET', '/api/me', {'Cookie': '__Host-obs_board=' + set_cookie_value(response, '__Host-obs_board')})
        body = me.json()
        self.assertEqual(body['login'], 'alice')
        self.assertEqual(body['repo'], 'OWNER/REPO')
        self.assertTrue(body['csrfToken'])
        self.assertEqual(set(body), {'login', 'name', 'avatarUrl', 'repo', 'csrfToken'})
        exchange = http.calls_to('POST', '/login/oauth/access_token')[0]
        self.assertEqual(exchange['headers']['Accept'], 'application/json')

    def test_non_decider_gets_403_and_no_session(self):
        """A2: a login outside the list gets no session, and its token is revoked."""
        app, _store, http = make_app()
        state, nonce = start_login(app)
        response = callback(app, 'mallory', state, nonce)
        self.assertEqual(response.status, 403)
        self.assertIn('text/html', response.header('Content-Type'))
        self.assertIsNone(set_cookie_value(response, '__Host-obs_board'))
        self.assertEqual(app.sessions.count(), 0)
        revoke = http.calls_to('DELETE', '/applications/%s/token' % CLIENT_ID)
        self.assertEqual(len(revoke), 1)
        self.assertEqual(json.loads(revoke[0]['body']), {'access_token': user_token('mallory')})
        self.assertNotIn(b'mallory', response.body)

    def test_bot_gets_no_session_even_when_listed(self):
        app, _store, _http = make_app()
        state, nonce = start_login(app)
        response = callback(app, 'relentless-cloud[bot]', state, nonce)
        self.assertEqual(response.status, 403)
        self.assertEqual(app.sessions.count(), 0)

    def test_state_is_single_use_and_bound_to_the_browser(self):
        clock = Clock()
        app, _store, http = make_app(clock=clock)
        state, nonce = start_login(app)
        self.assertEqual(callback(app, 'alice', state, 'other-browser').status, 403)  # wrong cookie spends the state
        self.assertEqual(callback(app, 'alice', state, nonce).status, 403)
        state, nonce = start_login(app)
        self.assertEqual(callback(app, 'alice', state, None).status, 403)  # no cookie
        state, nonce = start_login(app)
        self.assertEqual(callback(app, 'alice', 'forged-state', nonce).status, 403)
        state, nonce = start_login(app)
        clock.now += 601
        self.assertEqual(callback(app, 'alice', state, nonce).status, 403)  # expired
        self.assertEqual(http.calls_to('POST', 'access_token'), [])
        self.assertEqual(app.sessions.count(), 0)

    def test_github_error_parameter_gets_no_session(self):
        app, _store, http = make_app()
        state, nonce = start_login(app)
        response = app.handle('GET', '/auth/callback?error=access_denied&state=%s' % state,
                              {'Cookie': '__Host-obs_oauth=' + nonce})
        self.assertEqual(response.status, 403)
        self.assertEqual(http.calls_to('POST', 'access_token'), [])

    def test_bad_code_is_502_and_no_session(self):
        app, _store, _http = make_app()
        state, nonce = start_login(app)
        response = app.handle('GET', '/auth/callback?code=bad&state=%s' % state, {'Cookie': '__Host-obs_oauth=' + nonce})
        self.assertEqual(response.status, 502)
        self.assertEqual(app.sessions.count(), 0)

    def test_tokens_never_reach_the_browser(self):
        app, _store, _http = make_app()
        state, nonce = start_login(app)
        responses = [callback(app, 'alice', state, nonce)]
        cookies = {'Cookie': '__Host-obs_board=' + set_cookie_value(responses[0], '__Host-obs_board')}
        for path in ('/api/me', '/api/board', '/api/issues/142'):
            responses.append(app.handle('GET', path, cookies))
        secrets = (user_token('alice'), READ_TOKEN, 'client-secret-placeholder')
        for response in responses:
            blob = response.body + repr(response.headers).encode()
            for secret in secrets:
                self.assertNotIn(secret.encode(), blob)
        self.assertNotIn(user_token('alice'), repr(app.sessions.get(cookies['Cookie'].split('=', 1)[1])))


class CsrfTests(unittest.TestCase):
    def setUp(self):
        self.app, self.store, self.http = make_app()
        self.cookies, self.csrf = sign_in(self.app)
        self.body = json.dumps({'body': 'hello'}).encode()

    def post(self, headers, path='/api/issues/142/comments'):
        return self.app.handle('POST', path, headers, self.body)

    def assert_refused(self, response):
        self.assertEqual(response.status, 403)
        self.assertEqual(response.json()['error'], 'forbidden')

    def test_missing_csrf_header_is_403(self):
        self.assert_refused(self.post(write_headers(self.cookies, None)))

    def test_wrong_csrf_token_is_403(self):
        self.assert_refused(self.post(write_headers(self.cookies, self.csrf + 'x')))

    def test_csrf_token_of_another_session_is_403(self):
        _other_cookies, other_csrf = sign_in(self.app, 'bob')
        self.assert_refused(self.post(write_headers(self.cookies, other_csrf)))

    def test_foreign_or_missing_origin_is_403(self):
        for origin in ('https://evil.example', 'http://board.placeholder.example', 'null', None,
                       'https://board.placeholder.example.evil.example'):
            with self.subTest(origin=origin):
                self.assert_refused(self.post(write_headers(self.cookies, self.csrf, origin=origin)))

    def test_refused_writes_never_reach_github(self):
        self.post(write_headers(self.cookies, None))
        self.post(write_headers(self.cookies, self.csrf, origin='https://evil.example'))
        self.assertEqual(self.http.calls_to('POST', '/comments'), [])

    def test_valid_csrf_and_origin_pass(self):
        self.assertEqual(self.post(write_headers(self.cookies, self.csrf)).status, 201)

    def test_logout_needs_csrf_then_clears_the_session(self):
        self.assert_refused(self.app.handle('POST', '/auth/logout', write_headers(self.cookies, None)))
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 200)
        response = self.app.handle('POST', '/auth/logout', write_headers(self.cookies, self.csrf))
        self.assertEqual(response.status, 204)
        self.assertIn('Max-Age=0', response.header('Set-Cookie'))
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 401)
        self.assertEqual(len(self.http.calls_to('DELETE', '/applications/')), 1)


if __name__ == '__main__':
    unittest.main()
