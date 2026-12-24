"""Board UI: static shell from ui/web/dist and the HTTP layer over a real local socket. No GitHub, no Postgres."""
import http.client
import os
import tempfile
import threading
import unittest

from ui import app as appmod
from ui.server import _handler_class, _Server
from ui_fakes import ORIGIN, make_app, sign_in


def build_dist(root):
    os.makedirs(os.path.join(root, 'assets'))
    with open(os.path.join(root, 'index.html'), 'w') as fh:
        fh.write('<!doctype html><title>board</title><script type="module" src="./assets/app-abc.js"></script>')
    with open(os.path.join(root, 'assets', 'app-abc.js'), 'w') as fh:
        fh.write('console.log(1)')
    with open(os.path.join(root, '.env'), 'w') as fh:
        fh.write('SECRET=placeholder')
    with open(os.path.join(os.path.dirname(root), 'outside.txt'), 'w') as fh:
        fh.write('outside')


class StaticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dist = os.path.join(self.tmp.name, 'dist')
        build_dist(self.dist)
        self.app, _store, _http = make_app(web_dir=self.dist)

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_without_session(self):
        response = self.app.handle('GET', '/')
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header('Content-Type'), 'text/html; charset=utf-8')
        self.assertEqual(response.header('Cache-Control'), 'no-cache')
        self.assertIn("frame-ancestors 'none'", response.header('Content-Security-Policy'))
        self.assertEqual(response.header('X-Content-Type-Options'), 'nosniff')

    def test_hashed_assets_are_immutable(self):
        response = self.app.handle('GET', '/assets/app-abc.js')
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header('Content-Type'), 'text/javascript; charset=utf-8')
        self.assertIn('immutable', response.header('Cache-Control'))

    def test_head_has_no_body(self):
        response = self.app.handle('HEAD', '/index.html')
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, b'')
        self.assertNotEqual(response.header('Content-Length'), '0')

    def test_traversal_dotfiles_and_unknown_paths_are_404(self):
        for path in ('/../outside.txt', '/%2e%2e/outside.txt', '/assets/../../outside.txt', '/.env', '/assets//app-abc.js',
                     '/nope.js', '/assets', '/%00', '/assets%2f..%2f..%2foutside.txt', '/..%5coutside.txt'):
            with self.subTest(path=path):
                self.assertEqual(self.app.handle('GET', path).status, 404)

    def test_missing_build_is_503(self):
        app, _store, _http = make_app(web_dir=os.path.join(self.tmp.name, 'missing'))
        self.assertEqual(app.handle('GET', '/').status, 503)

    def test_other_methods_on_static_are_405(self):
        self.assertEqual(self.app.handle('POST', '/').status, 405)

    def test_default_web_dir_is_ui_web_dist(self):
        config = appmod.Config.from_env({})
        self.assertTrue(config.web_dir.endswith(os.path.join('ui', 'web', 'dist')))
        self.assertIn('UI_DECIDER_IDS', config.missing())

    def test_env_parsing(self):
        config = appmod.Config.from_env({
            'GITHUB_REPO': 'OWNER/REPO', 'GH_TOKEN': 't', 'GITHUB_OAUTH_CLIENT_ID': 'c', 'GITHUB_OAUTH_CLIENT_SECRET': 's',
            'UI_DECIDER_IDS': '1001, 1002\n583231', 'UI_PUBLIC_ORIGIN': 'https://board.placeholder.example/'})
        self.assertEqual(config.missing(), [])
        self.assertEqual(config.deciders, frozenset({1001, 1002, 583231}))
        # A login where an id belongs, or any other bad entry, empties the list (fail closed).
        for bad_ids in ('1001,alice', '1001,-5', '0', '1001,1.5', 'alice'):
            cfg = appmod.Config.from_env({'UI_DECIDER_IDS': bad_ids})
            self.assertEqual(cfg.deciders, frozenset(), bad_ids)
            self.assertIn('UI_DECIDER_IDS', cfg.missing())
        # The old setting is not read any more.
        self.assertIn('UI_DECIDER_IDS', appmod.Config.from_env({'UI_DECIDER_LOGINS': 'alice'}).missing())
        self.assertEqual(config.public_origin, 'https://board.placeholder.example')
        bad = appmod.Config.from_env({'UI_PUBLIC_ORIGIN': 'http://board.placeholder.example'})
        self.assertIn('UI_PUBLIC_ORIGIN', bad.missing())


class SocketTests(unittest.TestCase):
    """The stdlib server moves the same answers over HTTP/1.1 and streams SSE without buffering."""

    def setUp(self):
        self.app, self.store, self.http = make_app(keepalive_seconds=0.05)
        self.server = _Server(('127.0.0.1', 0), _handler_class(self.app))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response, data

    def test_healthz_and_anonymous_api(self):
        response, data = self.request('GET', '/healthz')
        self.assertEqual(response.status, 200)
        response, data = self.request('GET', '/api/board')
        self.assertEqual(response.status, 401)
        self.assertEqual(data, b'{"error":"unauthorized"}')

    def test_oversized_post_is_refused_before_reading(self):
        cookies, csrf = sign_in(self.app)
        headers = dict(cookies, Origin=ORIGIN, **{'X-CSRF-Token': csrf, 'Content-Type': 'application/json',
                                                  'Content-Length': str(10 * 1024 * 1024)})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.putrequest('POST', '/api/issues/142/comments')
        for key, value in headers.items():
            conn.putheader(key, value)
        conn.endheaders()
        response = conn.getresponse()
        self.assertEqual(response.status, 422)
        conn.close()

    def test_sse_over_socket(self):
        cookies, _csrf = sign_in(self.app)
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/api/events', headers=cookies)
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader('Content-Type'), 'text/event-stream; charset=utf-8')
        self.assertEqual(response.fp.readline(), b'retry: 5000\n')
        response.fp.readline()
        self.assertEqual(response.fp.readline(), b'event: board\n')
        self.assertTrue(response.fp.readline().startswith(b'data: {"version":"'))
        response.fp.readline()
        self.assertEqual(response.fp.readline(), b': keep-alive\n')
        conn.close()


if __name__ == '__main__':
    unittest.main()
