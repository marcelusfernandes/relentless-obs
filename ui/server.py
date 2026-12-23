"""HTTP server of the board UI (same pattern as ingest/hook.py: stdlib only).

Listens on UI_BIND:UI_PORT (default 127.0.0.1:8090). Compose sets
UI_BIND=0.0.0.0 inside the container and does not publish the port, so the only
client is Caddy on the Docker network, at https://board.<HOST>.

Database reads run in read-only transactions (default_transaction_read_only),
so a bug in this service cannot change the ingest's tables.
"""
import os
import select
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
import psycopg2.extras

from ui.app import MAX_BODY_BYTES, App, BoardWatcher, Config, StoreUnavailable, error
from ui.github import GitHub
from ui.sessions import SessionStore

CHANNEL = 'obs_board'

BOARD_ISSUES_SQL = """
SELECT issue_number, title, state, labels, milestone_number, created_at, updated_at, closed_at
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

        def log_message(self, fmt, *args):
            # Path only: no query string (OAuth code and state), no headers, no cookies.
            sys.stderr.write('ui %s %s -> %s\n' % (self.command, self.path.split('?', 1)[0][:200], args[1] if len(args) > 1 else '-'))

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

        def _body(self):
            raw = self.headers.get('Content-Length')
            if raw is None:
                return b''
            try:
                length = int(raw)
            except ValueError:
                return None
            if length < 0 or length > MAX_BODY_BYTES:
                return None
            return self.rfile.read(length)

        def _dispatch(self, method):
            body = b''
            if method == 'POST':
                body = self._body()
                if body is None:
                    self._write(error(422, 'invalid', 'The request body is too large.'))
                    return
            response = app.handle(method, self.path, dict(self.headers.items()), body)
            self._write(response, head=(method == 'HEAD'))

        def do_GET(self):
            self._dispatch('GET')

        def do_HEAD(self):
            self._dispatch('HEAD')

        def do_POST(self):
            self._dispatch('POST')

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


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
    bind = os.environ.get('UI_BIND', '127.0.0.1')
    port = int(os.environ.get('UI_PORT', '8090'))
    server = _Server((bind, port), _handler_class(app))
    print('ui: listening on %s:%d' % (bind, port), flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
