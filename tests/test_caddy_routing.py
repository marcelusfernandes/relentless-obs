"""Caddy routing: only POST /hooks/github reaches the hook; every other request,
including Metabase POSTs, goes to Metabase. Needs the caddy binary (CI installs it
and sets CADDY_BIN); outside CI the test is skipped when caddy is missing."""
import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CADDYFILE = pathlib.Path(__file__).resolve().parent.parent / 'ingest' / 'infra' / 'Caddyfile'


def caddy_bin():
    path = os.environ.get('CADDY_BIN') or shutil.which('caddy')
    if path and os.path.exists(path):
        return path
    if os.environ.get('CI'):
        raise AssertionError('caddy binary is required in CI (set CADDY_BIN)')
    raise unittest.SkipTest('caddy binary not available')


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def adapt(host):
    env = dict(os.environ, HOST=host)
    out = subprocess.run(
        [caddy_bin(), 'adapt', '--config', str(CADDYFILE), '--adapter', 'caddyfile'],
        env=env, check=True, capture_output=True, text=True,
    )
    return json.loads(out.stdout)


def walk(node, found):
    if isinstance(node, dict):
        if node.get('handler') == 'reverse_proxy':
            found.append(node)
        for value in node.values():
            walk(value, found)
    elif isinstance(node, list):
        for value in node:
            walk(value, found)
    return found


class Recorder:
    def __init__(self, name):
        self.name = name
        self.hits = []
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _any(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length) if length else b''
                recorder.hits.append((self.command, self.path, body))
                payload = json.dumps({'upstream': recorder.name}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = _any

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class CaddyAdaptTests(unittest.TestCase):
    def test_hook_route_requires_method_and_path(self):
        cfg = adapt('placeholder.example')
        routes = cfg['apps']['http']['servers']['srv0']['routes'][0]['handle'][0]['routes']
        hook_routes = [r for r in routes if any(
            u.get('dial') == 'hook:8080' for p in walk(r, []) for u in p.get('upstreams', []))]
        self.assertEqual(len(hook_routes), 1)
        match = hook_routes[0]['match']
        self.assertEqual(match, [{'method': ['POST'], 'path': ['/hooks/github']}])


class CaddyHttpRoutingTests(unittest.TestCase):
    def setUp(self):
        self.hook = Recorder('hook')
        self.metabase = Recorder('metabase')
        self.port = free_port()
        cfg = adapt('http://127.0.0.1:%d' % self.port)
        cfg['admin'] = {'disabled': True}
        for proxy in walk(cfg, []):
            for upstream in proxy.get('upstreams', []):
                if upstream['dial'] == 'hook:8080':
                    upstream['dial'] = '127.0.0.1:%d' % self.hook.port
                elif upstream['dial'] == 'metabase:3000':
                    upstream['dial'] = '127.0.0.1:%d' % self.metabase.port
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, 'caddy.json')
        with open(path, 'w') as fh:
            json.dump(cfg, fh)
        env = dict(os.environ, XDG_DATA_HOME=self.tmp.name, XDG_CONFIG_HOME=self.tmp.name)
        self.proc = subprocess.Popen(
            [caddy_bin(), 'run', '--config', path], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail('caddy did not start')

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)
        self.hook.stop()
        self.metabase.stop()
        self.tmp.cleanup()

    def request(self, method, path, body=None):
        req = urllib.request.Request(
            'http://127.0.0.1:%d%s' % (self.port, path), data=body, method=method,
            headers={'Content-Type': 'application/json'},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())['upstream']

    def test_metabase_posts_never_reach_the_hook(self):
        login = json.dumps({'username': 'user@example.invalid', 'password': 'placeholder'}).encode()
        self.assertEqual(self.request('POST', '/api/session', login), 'metabase')
        self.assertEqual(self.request('POST', '/api/dataset', b'{"type":"native"}'), 'metabase')
        self.assertEqual(self.request('POST', '/api/card/1/query', b'{}'), 'metabase')
        self.assertEqual(self.request('GET', '/hooks/github'), 'metabase')
        self.assertEqual(self.request('GET', '/'), 'metabase')
        self.assertEqual(self.request('POST', '/hooks/github', b'{}'), 'hook')
        self.assertEqual([(m, p) for m, p, _ in self.hook.hits], [('POST', '/hooks/github')])
        self.assertEqual(len(self.metabase.hits), 5)


if __name__ == '__main__':
    unittest.main()
