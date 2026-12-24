"""HTTP server of the board UI (same pattern as ingest/hook.py: stdlib only).

Listens on UI_BIND:UI_PORT (default 127.0.0.1:8090). Compose sets
UI_BIND=0.0.0.0 inside the container and does not publish the port, so the only
client is Caddy on the Docker network, at https://board.<HOST>.

Database: the service signs in as its own role (`obs_ui`, see ingest/schema.py),
which can only SELECT the tables and the dashboard view it reads, cannot reach the Metabase database,
and starts every transaction read-only. Its reads also ask for read-only
transactions here, so even a wrong grant would not let a bug change the data.

Requests: a POST is checked for session, Origin and CSRF token before its body is
read (`App.preauthorize`), and only a comment POST body is read at all, within
BODY_READ_SECONDS in total. Every socket read or write waits at most
SOCKET_TIMEOUT_SECONDS. At most UI_MAX_CONNECTIONS connections are served at once;
the next ones get an immediate 503.

Logs: method, path without its query string, and status. Never headers, cookies,
bodies, tokens or the OAuth code.
"""
import os
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
import psycopg2.extras

from ui.app import MAX_BODY_BYTES, App, BoardWatcher, Config, StoreUnavailable, error
from ui.github import GitHub
from ui.sessions import SessionStore

CHANNEL = 'obs_board'
SOCKET_TIMEOUT_SECONDS = 15
BODY_READ_SECONDS = 15
DRAIN_SECONDS = 2
DRAIN_MAX_BYTES = 2 * 1024 * 1024
MAX_CONNECTIONS = 128
BUSY_BODY = b'{"error":"unavailable","message":"The board is busy. Try again."}'
BUSY_RESPONSE = (b'HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json; charset=utf-8\r\n'
                 b'Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nRetry-After: 5\r\n'
                 b'Connection: close\r\nContent-Length: ' + str(len(BUSY_BODY)).encode('ascii') + b'\r\n\r\n' + BUSY_BODY)

BOARD_ISSUES_SQL = """
SELECT issue_number, title, state, labels, labels_json, milestone_number, created_at, updated_at, closed_at
FROM issues
WHERE repo = %s AND (lower(state) = 'open' OR closed_at >= now() - make_interval(days => %s))
"""
LATEST_PRS_SQL = """
SELECT DISTINCT ON (issue_number) issue_number, pr_number, state, merged, ci_status, url
FROM prs
WHERE repo = %s AND issue_number IS NOT NULL
ORDER BY issue_number, created_at DESC NULLS LAST, pr_number DESC
"""
MILESTONES_SQL = """
SELECT milestone_number, title, description, state, due_on, open_issues, closed_issues, url
FROM milestones WHERE repo = %s
"""


DASHBOARD_SQL = """
SELECT runs, prs, issues, scores, resolution_rate, total_cost, cost_per_resolution, ci_rework, tool_errors, turns, turn_cap
FROM ui_dashboard WHERE repo = %s
"""


class PgBoardStore:
    def __init__(self, connect=None):
        self._connect = connect or _connect
        self._listen = None

    def _query(self, fn):
        try:
            conn = self._connect()
        except psycopg2.Error as err:
            raise StoreUnavailable() from err
        try:
            with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                return fn(cur)
        except psycopg2.Error as err:
            raise StoreUnavailable() from err
        finally:
            conn.close()

    def board_data(self, repo, done_window_days):
        def run(cur):
            cur.execute(BOARD_ISSUES_SQL, (repo, done_window_days))
            issues = [dict(r) for r in cur.fetchall()]
            cur.execute(LATEST_PRS_SQL, (repo,))
            prs = [dict(r) for r in cur.fetchall()]
            cur.execute(MILESTONES_SQL, (repo,))
            milestones = [dict(r) for r in cur.fetchall()]
            cur.execute('SELECT max(ran_at) AS ran_at FROM ingest_log')
            last = cur.fetchone()
            return {'issues': issues, 'prs': prs, 'milestones': milestones,
                    'last_ingest_at': last['ran_at'] if last else None}
        return self._query(run)

    def latest_pr(self, repo, number):
        def run(cur):
            cur.execute('SELECT issue_number, pr_number, state, merged, ci_status, url FROM prs '
                        'WHERE repo = %s AND issue_number = %s ORDER BY created_at DESC NULLS LAST, pr_number DESC LIMIT 1',
                        (repo, number))
            row = cur.fetchone()
            return dict(row) if row else None
        return self._query(run)

    def signal(self, repo):
        def run(cur):
            cur.execute("SELECT to_regclass('board_signal') AS t")
            if cur.fetchone()['t'] is None:
                return None
            cur.execute('SELECT fingerprint FROM board_signal WHERE repo = %s', (repo,))
            row = cur.fetchone()
            return row['fingerprint'] if row else None
        return self._query(run)

    def dashboard(self, repo):
        """The overview row of `repo`, {} when it has no data yet. Unavailable until
        the ingest has created the view."""
        def run(cur):
            cur.execute("SELECT to_regclass('ui_dashboard') AS t")
            if cur.fetchone()['t'] is None:
                raise StoreUnavailable()
            cur.execute(DASHBOARD_SQL, (repo,))
            row = cur.fetchone()
            if not row:
                return {}
            # Keep the overview available during the first ingest after an upgrade.
            cur.execute("SELECT to_regclass('ui_delivery') AS t")
            if cur.fetchone()['t'] is not None:
                cur.execute('SELECT reports FROM ui_delivery WHERE repo = %s', (repo,))
                details = cur.fetchone()
                if details:
                    row['reports'] = details['reports']
            return dict(row)
        return self._query(run)

    def wait_for_signal(self, timeout):
        """Block until a NOTIFY on obs_board or `timeout`. Raises on a broken connection."""
        if self._listen is None:
            conn = self._connect(read_only=False)
            conn.set_isolation_level(psycopg2.extensions.ISOLATION_LEVEL_AUTOCOMMIT)
            with conn.cursor() as cur:
                cur.execute('LISTEN ' + CHANNEL)
            self._listen = conn
        conn = self._listen
        if select.select([conn], [], [], timeout) != ([], [], []):
            conn.poll()
            got = bool(conn.notifies)
            del conn.notifies[:]
            return got
        return False

    def reset_listener(self):
        if self._listen is not None:
            try:
                self._listen.close()
            except psycopg2.Error:
                pass
            self._listen = None


def _connect(read_only=True):
    options = '-c default_transaction_read_only=on -c statement_timeout=10000' if read_only else ''
    return psycopg2.connect(
        host=os.environ['PG_HOST'], user=os.environ['PG_USER'], password=os.environ['PG_PASSWORD'],
        dbname=os.environ['PG_DB'], connect_timeout=5, application_name='obs-ui', options=options)


def _handler_class(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'obs-ui'
        sys_version = ''
        protocol_version = 'HTTP/1.1'
        timeout = SOCKET_TIMEOUT_SECONDS  # per socket read or write; slow clients are dropped

        def log_message(self, fmt, *args):
            # Path only: no query string (OAuth code and state), no headers, no cookies, no body.
            path = (getattr(self, 'path', '') or '').split('?', 1)[0][:200]
            status = args[1] if len(args) > 1 and isinstance(args[1], (int, str)) and str(args[1]).isdigit() else '-'
            sys.stderr.write('ui %s %s -> %s\n' % (getattr(self, 'command', None) or '-', path or '-', status))

        def _write(self, response, head=False):
            self.send_response(response.status)
            for key, value in response.headers:
                self.send_header(key, value)
            if response.stream is None:
                if not response.header('Content-Length'):
                    self.send_header('Content-Length', str(len(response.body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                if response.body and not head:
                    self.wfile.write(response.body)
                self.close_connection = True
                return
            self.close_connection = True
            try:
                self.send_header('Connection', 'close')
                self.end_headers()
                for chunk in response.stream:
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass  # the browser went away; EventSource reconnects on its own
            finally:
                response.stream.close()

        def _length(self):
            raw = self.headers.get('Content-Length')
            if raw is None:
                return 0
            try:
                return int(raw)
            except ValueError:
                return -1

        def _body(self, length):
            """The body, read within BODY_READ_SECONDS in total. Raises OSError on timeout or EOF."""
            deadline = time.monotonic() + BODY_READ_SECONDS
            chunks, left = [], length
            try:
                while left > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('body read')
                    self.connection.settimeout(remaining)
                    chunk = self.rfile.read1(min(left, 65536))
                    if not chunk:
                        raise ConnectionError('body ended early')
                    chunks.append(chunk)
                    left -= len(chunk)
            finally:
                self.connection.settimeout(self.timeout)
            return b''.join(chunks)

        def _drain(self, length):
            """Discard an unread body (bounded in bytes and time) so closing does not reset the answer."""
            if length <= 0:
                return
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                deadline = time.monotonic() + DRAIN_SECONDS
                left = min(length, DRAIN_MAX_BYTES)
                while left > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    self.connection.settimeout(remaining)
                    chunk = self.rfile.read1(min(left, 65536))
                    if not chunk:
                        return
                    left -= len(chunk)
            except OSError:
                return

        def _dispatch(self, method):
            headers = dict(self.headers.items())
            length = self._length() if method == 'POST' else 0
            early = app.preauthorize(method, self.path, headers)
            if early is not None:
                # Refused on session, Origin or CSRF before a single body byte is read.
                self._write(early)
                self._drain(length)
                return
            body = b''
            if app.accepts_body(method, self.path):
                if length < 0 or length > MAX_BODY_BYTES:
                    self._write(error(422, 'invalid', 'The request body is too large.'))
                    self._drain(length)
                    return
                try:
                    body = self._body(length)
                except OSError:
                    self.close_connection = True
                    try:
                        self._write(error(408, 'timeout', 'The request body did not arrive in time.'))
                    except OSError:
                        pass
                    return
                length = 0
            response = app.handle(method, self.path, headers, body)
            self._write(response, head=(method == 'HEAD'))
            self._drain(length)

        def do_GET(self):
            self._dispatch('GET')

        def do_HEAD(self):
            self._dispatch('HEAD')

        def do_POST(self):
            self._dispatch('POST')

    return Handler


class _Server(ThreadingHTTPServer):
    """One thread per connection, at most `max_connections` at once; the rest get BUSY_RESPONSE."""
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, server_address, handler, bind_and_activate=True, max_connections=MAX_CONNECTIONS):
        self._slots = threading.BoundedSemaphore(max(1, max_connections))
        super().__init__(server_address, handler, bind_and_activate)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.settimeout(1)
                request.sendall(BUSY_RESPONSE)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def _int_env(env, name, default, low, high):
    try:
        value = int(env.get(name, str(default)))
    except ValueError:
        value = default
    return max(low, min(value, high))


def build_app(env=None):
    config = Config.from_env(env)
    github = GitHub(config.repo, config.read_token, config.client_id, config.client_secret)
    return App(config, PgBoardStore(), github, SessionStore())


def main():
    app = build_app()
    if app.missing:
        # Names only, never values. The service still serves /healthz and answers 503 on api/* and auth/*.
        print('ui: not configured; missing: %s' % ', '.join(app.missing), flush=True)
    else:
        watcher = BoardWatcher(app, PgBoardStore())
        threading.Thread(target=watcher.run, name='board-watcher', daemon=True).start()
    threading.Thread(target=app.sessions.sweep_forever, name='session-sweeper', daemon=True).start()
    bind = os.environ.get('UI_BIND', '127.0.0.1')
    port = int(os.environ.get('UI_PORT', '8090'))
    max_connections = _int_env(os.environ, 'UI_MAX_CONNECTIONS', MAX_CONNECTIONS, 8, 1024)
    server = _Server((bind, port), _handler_class(app), max_connections=max_connections)
    print('ui: listening on %s:%d' % (bind, port), flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
