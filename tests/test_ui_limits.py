"""Board UI over a real local socket after QA A1/A10 and the 23/12 security review:
session, Origin and CSRF are checked before a POST body is read, body reads have a
deadline, connections are capped, and logs carry no code, token or query string.
No GitHub, no Postgres.
"""
import contextlib
import http.client
import io
import socket
import threading
import time
import unittest

from ui import server as servermod
from ui.server import _handler_class, _Server
from ui_fakes import ORIGIN, make_app, sign_in, start_login, user_token

QA_LENGTH = 524289  # QA-board.md A1/A10: one byte over the 512 KiB comment limit
COMMENT_PATH = '/api/issues/142/comments'


class _Running:
    def __init__(self, app, **kwargs):
        self.server = _Server(('127.0.0.1', 0), _handler_class(app), **kwargs)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def raw_request(port, head, body=b'', timeout=5):
    """Send `head` (and maybe part of a body) and return (status, raw answer, seconds to the answer)."""
    sock = socket.create_connection(('127.0.0.1', port), timeout=timeout)
    try:
        started = time.monotonic()
        sock.sendall(head + body)
        data = b''
        while b'\r\n\r\n' not in data:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
        elapsed = time.monotonic() - started
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
    finally:
        sock.close()
    status = int(data.split(b' ', 2)[1]) if data.startswith(b'HTTP/1.') else None
    return status, data, elapsed


def post_head(length, headers):
    lines = ['POST %s HTTP/1.1' % COMMENT_PATH, 'Host: 127.0.0.1', 'Content-Type: application/json',
             'Content-Length: %d' % length]
    lines += ['%s: %s' % kv for kv in headers.items()]
    return ('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1')


class EarlyRefusalTests(unittest.TestCase):
    def setUp(self):
        self.app, self.store, self.http = make_app(keepalive_seconds=0.05)
        self.running = _Running(self.app)
        self.port = self.running.port
        self.cookies, self.csrf = sign_in(self.app)

    def tearDown(self):
        self.running.close()

    def test_qa_repro_without_session_is_401_not_422(self):
        for send_body in (False, True):
            with self.subTest(send_body=send_body):
                body = b'x' * QA_LENGTH if send_body else b''
                status, data, elapsed = raw_request(self.port, post_head(QA_LENGTH, {'Origin': ORIGIN}), body)
                self.assertEqual(status, 401, data[:200])
                self.assertIn(b'"error":"unauthorized"', data)
                self.assertLess(elapsed, 3)

    def test_qa_repro_wrong_csrf_or_origin_is_403_not_422(self):
        cases = {
            'wrong csrf': dict(self.cookies, Origin=ORIGIN, **{'X-CSRF-Token': 'wrong'}),
            'no csrf': dict(self.cookies, Origin=ORIGIN),
            'wrong origin': dict(self.cookies, Origin='https://evil.example', **{'X-CSRF-Token': self.csrf}),
            'no origin': dict(self.cookies, **{'X-CSRF-Token': self.csrf}),
        }
        for name, headers in cases.items():
            for send_body in (False, True):
                with self.subTest(case=name, send_body=send_body):
                    body = b'x' * QA_LENGTH if send_body else b''
                    status, data, _elapsed = raw_request(self.port, post_head(QA_LENGTH, headers), body)
                    self.assertEqual(status, 403, data[:200])
                    self.assertIn(b'"error":"forbidden"', data)
        self.assertEqual(self.http.calls_to('POST', '/comments'), [])

    def test_anonymous_post_is_answered_before_any_body_byte(self):
        """The server answers on the headers alone; it does not wait for the 512 KiB."""
        status, _data, elapsed = raw_request(self.port, post_head(QA_LENGTH, {'Origin': ORIGIN}), b'', timeout=3)
        self.assertEqual(status, 401)
        self.assertLess(elapsed, 2)

    def test_authorized_oversized_body_is_still_422(self):
        headers = dict(self.cookies, Origin=ORIGIN, **{'X-CSRF-Token': self.csrf})
        status, data, _elapsed = raw_request(self.port, post_head(QA_LENGTH, headers))
        self.assertEqual(status, 422, data[:200])

    def test_authorized_comment_still_posts(self):
        headers = dict(self.cookies, Origin=ORIGIN, **{'X-CSRF-Token': self.csrf})
        body = b'{"body":"Looks good"}'
        status, data, _elapsed = raw_request(self.port, post_head(len(body), headers), body)
        self.assertEqual(status, 201, data[:300])
        self.assertEqual(len(self.http.calls_to('POST', '/comments')), 1)

    def test_logout_and_other_posts_are_checked_first_too(self):
        for path in ('/auth/logout', '/api/board'):
            head = ('POST %s HTTP/1.1\r\nHost: x\r\nContent-Length: 100000\r\n\r\n' % path).encode()
            status, _data, elapsed = raw_request(self.port, head)
            self.assertEqual(status, 401, path)
            self.assertLess(elapsed, 2)


class SlowBodyTests(unittest.TestCase):
    def setUp(self):
        self.app, _store, self.http = make_app()
        self.cookies, self.csrf = sign_in(self.app)
        self.saved = servermod.BODY_READ_SECONDS
        servermod.BODY_READ_SECONDS = 0.5
        self.running = _Running(self.app)

    def tearDown(self):
        servermod.BODY_READ_SECONDS = self.saved
        self.running.close()

    def test_slow_body_gets_408_within_the_deadline(self):
        headers = dict(self.cookies, Origin=ORIGIN, **{'X-CSRF-Token': self.csrf})
        sock = socket.create_connection(('127.0.0.1', self.running.port), timeout=5)
        try:
            started = time.monotonic()
            sock.sendall(post_head(200, headers) + b'{"body":"')
            # Trickle one byte at a time, never finishing: the total deadline still holds.
            data = b''
            sock.settimeout(0.1)
            while time.monotonic() - started < 4 and b'\r\n\r\n' not in data:
                try:
                    sock.sendall(b'a')
                except OSError:
                    pass
                try:
                    data += sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
            elapsed = time.monotonic() - started
        finally:
            sock.close()
        self.assertTrue(data.startswith(b'HTTP/1.1 408'), data[:100])
        self.assertLess(elapsed, 3)
        self.assertEqual(self.http.calls_to('POST', '/comments'), [])


class ConnectionCapTests(unittest.TestCase):
    def test_connections_over_the_cap_get_503_at_once(self):
        app, _store, _http = make_app()
        running = _Running(app, max_connections=1)
        idle = socket.create_connection(('127.0.0.1', running.port), timeout=5)
        try:
            time.sleep(0.3)  # the idle connection holds the only slot
            status, data, elapsed = raw_request(running.port, b'GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n')
            self.assertEqual(status, 503)
            self.assertIn(b'Retry-After: 5', data)
            self.assertLess(elapsed, 2)
        finally:
            idle.close()
        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            status, _data, _elapsed = raw_request(running.port, b'GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n')
            if status == 200:
                break
            time.sleep(0.1)
        running.close()
        self.assertEqual(status, 200)

    def test_cap_setting_is_clamped(self):
        self.assertEqual(servermod._int_env({}, 'UI_MAX_CONNECTIONS', 128, 8, 1024), 128)
        self.assertEqual(servermod._int_env({'UI_MAX_CONNECTIONS': '2'}, 'UI_MAX_CONNECTIONS', 128, 8, 1024), 8)
        self.assertEqual(servermod._int_env({'UI_MAX_CONNECTIONS': 'x'}, 'UI_MAX_CONNECTIONS', 128, 8, 1024), 128)
        self.assertEqual(servermod._int_env({'UI_MAX_CONNECTIONS': '99999'}, 'UI_MAX_CONNECTIONS', 128, 8, 1024), 1024)

    def test_socket_reads_have_a_timeout(self):
        app, _store, _http = make_app()
        self.assertEqual(_handler_class(app).timeout, servermod.SOCKET_TIMEOUT_SECONDS)
        self.assertLessEqual(servermod.SOCKET_TIMEOUT_SECONDS, 30)


class LogTests(unittest.TestCase):
    def test_logs_carry_no_code_state_token_or_cookie(self):
        app, _store, http = make_app()
        running = _Running(app)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                state, nonce = start_login(app)
                conn = http_client(running.port)
                conn.request('GET', '/auth/callback?code=code-alice&state=%s' % state,
                             headers={'Cookie': '__Host-obs_oauth=%s' % nonce})
                response = conn.getresponse()
                response.read()
                conn.close()
                self.assertEqual(response.status, 302)
                session_cookie = [v for k, v in response.getheaders() if k.lower() == 'set-cookie'
                                  and v.startswith('__Host-obs_board=')][0].split(';', 1)[0]
                # A refused sign-in also prints a line; it names no account.
                state2, nonce2 = start_login(app)
                conn = http_client(running.port)
                conn.request('GET', '/auth/callback?code=code-mallory&state=%s' % state2,
                             headers={'Cookie': '__Host-obs_oauth=%s' % nonce2})
                conn.getresponse().read()
                conn.close()
                conn = http_client(running.port)
                conn.request('GET', '/api/me?x=secret-query-placeholder', headers={'Cookie': session_cookie})
                conn.getresponse().read()
                conn.close()
                time.sleep(0.1)
        finally:
            running.close()
        logs = out.getvalue() + err.getvalue()
        self.assertIn('ui GET /auth/callback -> 302', logs)
        self.assertIn('ui GET /api/me -> 200', logs)
        for secret in ('code-alice', 'code-mallory', state, nonce, user_token('alice'), user_token('mallory'),
                       session_cookie.split('=', 1)[1], 'secret-query-placeholder', 'mallory', 'client-secret-placeholder'):
            self.assertNotIn(secret, logs)
        self.assertTrue(http.calls)


def http_client(port):
    return http.client.HTTPConnection('127.0.0.1', port, timeout=5)


if __name__ == '__main__':
    unittest.main()
