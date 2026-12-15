"""GitHub webhook receiver.

Listens on the bind address in HOOK_BIND (default 127.0.0.1). Compose sets
HOOK_BIND=0.0.0.0 inside the container and does not publish the port, so the
only client is Caddy on the Docker network.

The HMAC is checked against the raw body before JSON is parsed. A bad or
missing signature returns 401 and does not touch the database.
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from signature import verify_signature
    from store import connect, ensure_schema, insert_pending
except ImportError:
    from ingest.signature import verify_signature
    from ingest.store import connect, ensure_schema, insert_pending

MAX_BODY = 1000 * 1000
ACCEPTED_EVENTS = frozenset({'issues', 'pull_request', 'label', 'issue_comment'})


def _header(headers, name):
    if headers is None:
        return ''
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return value if isinstance(value, str) else str(value)
    return ''


def handle_delivery(raw_body, headers, secret, repo, store, loads=json.loads):
    """Return (status_code, body_dict). `store.insert_pending` is not called on 401."""
    if not isinstance(raw_body, (bytes, bytearray)):
        raise TypeError('raw_body must be bytes')
    if not verify_signature(bytes(raw_body), _header(headers, 'X-Hub-Signature-256'), secret):
        return 401, {'error': 'unauthorized'}
    try:
        payload = loads(bytes(raw_body).decode('utf-8') if raw_body else '{}')
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
        return 400, {'error': 'invalid json'}
    if not isinstance(payload, dict):
        return 400, {'error': 'invalid json'}
    event = _header(headers, 'X-GitHub-Event')
    delivery = _header(headers, 'X-GitHub-Delivery')
    full_name = ((payload.get('repository') or {}).get('full_name') or '')
    if event == 'ping':
        if full_name and full_name != repo:
            return 202, {'ok': True, 'ignored': True}
        return 202, {'ok': True, 'ping': True}
    if event not in ACCEPTED_EVENTS or full_name != repo:
        return 202, {'ok': True, 'ignored': True}
    if not delivery:
        return 400, {'error': 'missing delivery'}
    inserted = store.insert_pending(delivery, event, full_name)
    if not inserted:
        return 202, {'ok': True, 'duplicate': True}
    return 202, {'ok': True}


class PgStore:
    """One connection per delivery. 401s never construct a write."""

    def insert_pending(self, delivery_id, event, repo):
        conn = connect('obs-hook')
        try:
            inserted = insert_pending(conn, delivery_id, event, repo)
            conn.commit()
            return inserted
        finally:
            conn.close()

    def ensure(self):
        conn = connect('obs-hook')
        try:
            ensure_schema(conn)
            conn.commit()
        finally:
            conn.close()


def _handler_class(secret, repo, store):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            sys.stderr.write('[hook] %s %s\n' % (self.command, self.path.split('?', 1)[0]))

        def _send(self, status, payload, close=False):
            body = json.dumps(payload).encode('utf-8') if not isinstance(payload, (bytes, bytearray)) else payload
            if isinstance(payload, (bytes, bytearray)):
                content_type = 'text/plain'
            else:
                content_type = 'application/json'
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            if close:
                # An unread request body must never be parsed as the next request on a
                # reused upstream connection (Caddy keeps connections alive).
                self.send_header('Connection', 'close')
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def _content_length(self):
            try:
                return int(self.headers.get('Content-Length') or '0')
            except ValueError:
                return None

        def _drain(self, length):
            """Read and discard up to MAX_BODY bytes of an unwanted request body."""
            remaining = min(max(length or 0, 0), MAX_BODY)
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 64 * 1024))
                if not chunk:
                    break
                remaining -= len(chunk)

        def _reject(self, status, payload, length):
            # Drain what the client sent, then close: an unread body must never be
            # parsed as the next request on a reused upstream connection.
            self._drain(length)
            self._send(status, payload, close=True)

        def do_GET(self):
            if self.path.split('?', 1)[0] == '/healthz':
                self._send(200, b'ok')
                return
            self._reject(404, {'error': 'not found'}, self._content_length())

        def do_POST(self):
            length = self._content_length()
            if length is None or length < 0:
                self._send(400, {'error': 'bad content length'}, close=True)
                return
            if self.path.split('?', 1)[0] != '/hooks/github':
                self._reject(404, {'error': 'not found'}, length)
                return
            if length > MAX_BODY:
                self._reject(413, {'error': 'body too large'}, length)
                return
            raw = self.rfile.read(length) if length else b''
            try:
                status, body = handle_delivery(raw, self.headers, secret, repo, store)
            except Exception:
                sys.stderr.write('[hook] failed to record delivery\n')
                self._send(500, {'error': 'unavailable'})
                return
            self._send(status, body)

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(secret, repo, store, bind, port):
    httpd = _Server((bind, port), _handler_class(secret, repo, store))
    httpd.serve_forever()


def main():
    secret = os.environ.get('GITHUB_WEBHOOK_SECRET', '')
    repo = os.environ.get('GITHUB_REPO', '')
    if not secret or not repo:
        raise SystemExit('GITHUB_WEBHOOK_SECRET and GITHUB_REPO are required')
    bind = os.environ.get('HOOK_BIND', '127.0.0.1')
    port = int(os.environ.get('HOOK_PORT', '8080'))
    store = PgStore()
    ready = False
    for _ in range(30):
        try:
            store.ensure()
            ready = True
            break
        except Exception:
            sys.stderr.write('[hook] waiting for postgres\n')
            time.sleep(2)
    if not ready:
        raise SystemExit('postgres not ready')
    sys.stderr.write('[hook] listening\n')
    serve(secret, repo, store, bind, port)


if __name__ == '__main__':
    main()
