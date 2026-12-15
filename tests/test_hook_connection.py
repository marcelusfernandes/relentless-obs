"""Connection hygiene of the hook server: unwanted bodies are drained and the
connection is closed, so one client's body can never reach another response."""
import io
import json
import socket
import threading
import unittest

from ingest.hook import MAX_BODY, _Server, _handler_class

SECRET = 'webhook-secret-placeholder'
REPO = 'OWNER/REPO'
SENTINEL = 'sentinel-body-must-not-leak'


class Mem:
    def __init__(self):
        self.rows = []

    def insert_pending(self, delivery, event, repo):
        self.rows.append((delivery, event, repo))
        return True


def recv_all(sock):
    chunks = []
    sock.settimeout(5)
    while True:
        try:
            data = sock.recv(65536)
        except socket.timeout:
            break
        if not data:
            break
        chunks.append(data)
    return b''.join(chunks)


class HookConnectionTests(unittest.TestCase):
    def setUp(self):
        self.store = Mem()
        self.server = _Server(('127.0.0.1', 0), _handler_class(SECRET, REPO, self.store))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _pipeline(self, first_path):
        body = json.dumps({'username': 'user@example.invalid', 'password': SENTINEL}).encode()
        first = (
            'POST %s HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n'
            'Content-Length: %d\r\n\r\n' % (first_path, len(body))
        ).encode() + body
        second = b'POST /hooks/github HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}'
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
            sock.sendall(first + second)
            return recv_all(sock)

    def test_metabase_paths_get_404_close_and_never_echo_the_body(self):
        for path in ('/api/session', '/api/dataset', '/api/card/1/query'):
            with self.subTest(path=path):
                out = self._pipeline(path)
                head = out.split(b'\r\n\r\n', 1)[0]
                self.assertTrue(head.startswith(b'HTTP/1.0 404') or head.startswith(b'HTTP/1.1 404'), head)
                self.assertIn(b'Connection: close', head)
                self.assertNotIn(SENTINEL.encode(), out)
                self.assertNotIn(b'400', out.split(b'\r\n', 1)[0])
        self.assertEqual(self.store.rows, [])

    def test_oversized_body_is_rejected_with_close(self):
        req = (
            'POST /hooks/github HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n' % (MAX_BODY + 1)
        ).encode()
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
            sock.sendall(req + b'a' * 1024)
            sock.shutdown(socket.SHUT_WR)
            out = recv_all(sock)
        self.assertIn(b' 413 ', out.split(b'\r\n', 1)[0])
        self.assertIn(b'Connection: close', out)


class DrainTests(unittest.TestCase):
    def _handler(self, data):
        cls = _handler_class(SECRET, REPO, Mem())
        handler = cls.__new__(cls)
        handler.rfile = io.BytesIO(data)
        return handler

    def test_drain_consumes_exactly_the_declared_body(self):
        body = SENTINEL.encode() * 10
        handler = self._handler(body + b'NEXT')
        handler._drain(len(body))
        self.assertEqual(handler.rfile.read(), b'NEXT')

    def test_drain_is_capped_at_max_body(self):
        handler = self._handler(b'a' * (MAX_BODY + 5))
        handler._drain(MAX_BODY + 5)
        self.assertEqual(handler.rfile.read(), b'a' * 5)


if __name__ == '__main__':
    unittest.main()
