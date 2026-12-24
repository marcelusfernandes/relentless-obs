"""Request handling of the board UI service (docs/board-ui/api-contract.md, cut 1).

`App.handle(method, path, headers, body)` returns a `Response` and never touches a
socket, so every rule is unit-tested with a fake store and a fake GitHub. The
HTTP server in `ui/server.py` only moves bytes.

Order of checks for `api/*` and `auth/logout`:
1. no valid session -> 401 (nothing else is evaluated, A1);
2. `POST`: `Origin` must equal UI_PUBLIC_ORIGIN, then `X-CSRF-Token` must match -> else 403;
3. `api/*`: the access check (below) -> 401 when GitHub no longer confirms access;
4. the route.

Steps 1 and 2 also run in `preauthorize`, which the server calls before it reads a
request body, so an anonymous or cross-site POST is refused unread.

Who may sign in: GitHub's numeric account id must be in UI_DECIDER_IDS (a login can
be renamed and then taken by someone else; the id cannot). The login is only shown.
The user's own token must also read the target repo (`GET /repos/{repo}`), at
sign-in and again when the last confirmation is UI_ACCESS_RECHECK_SECONDS old, on
api/* and on open event streams; nothing is read for a session until GitHub answers
that check, and no request waits more than ACCESS_WAIT_SECONDS for it in total
(503 github_unavailable after that, for the request that started the check too).
A revoked token (401) or lost access ends the session at once; a confirmed failure
to reach GitHub is tolerated for ACCESS_GRACE_SECONDS after the last confirmation,
measured when the failure is known.
"""
import json
import mimetypes
import os
import re
import threading
import time
import urllib.parse

from ui import board as boardmod
from ui.dashboard import build_dashboard
from ui.github import GitHubError, NotFound, account_id, comment_item, person, timeline_item
from ui.sessions import session_life

SESSION_COOKIE = '__Host-obs_board'
STATE_COOKIE = '__Host-obs_oauth'
MAX_COMMENT_CHARS = 65536
MAX_BODY_BYTES = 512 * 1024
KEEPALIVE_SECONDS = 20
ISSUE_PATH = re.compile(r'^/api/issues/([1-9][0-9]{0,9})$')
DECIDE_PATH = re.compile(r'^/api/issues/([1-9][0-9]{0,9})/decide$')
COMMENT_PATH = re.compile(r'^/api/issues/([1-9][0-9]{0,9})/comments$')
MAX_ISSUE_NUMBER = 2 ** 31 - 1
ACCESS_RECHECK_SECONDS = 60
ACCESS_GRACE_SECONDS = 300
ACCESS_RETRY_SECONDS = 10
# Total time a request whose session is due for a check waits for the shared result,
# counted from when the request reached the check, for every request including the
# one that started it (the GitHub call runs on its own thread and is not cut short).
# Longer than one GitHub call (ui/github.py TIMEOUT, 15 s per socket operation);
# then 503 github_unavailable.
ACCESS_WAIT_SECONDS = 20
ACCESS_ENDED = 'GitHub no longer confirms your access. Sign in again.'
_CHECK = object()
DECIDER_ID = re.compile(r'^[1-9][0-9]{0,19}$')

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: https://avatars.githubusercontent.com; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
SECURITY_HEADERS = (
    ('X-Content-Type-Options', 'nosniff'),
    ('Referrer-Policy', 'no-referrer'),
    ('X-Frame-Options', 'DENY'),
    ('Content-Security-Policy', CSP),
    ('Strict-Transport-Security', 'max-age=31536000'),
)
CONTENT_TYPES = {
    '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8', '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png',
    '.ico': 'image/x-icon', '.woff2': 'font/woff2', '.woff': 'font/woff', '.txt': 'text/plain; charset=utf-8',
    '.webp': 'image/webp', '.map': 'application/json',
}


class StoreUnavailable(Exception):
    """The database could not answer."""


class Response:
    def __init__(self, status, body=b'', headers=None, stream=None):
        self.status = status
        self.body = body
        self.headers = list(headers or [])
        self.stream = stream  # iterator of bytes for server-sent events

    def header(self, name):
        for key, value in self.headers:
            if key.lower() == name.lower():
                return value
        return None

    def header_all(self, name):
        return [value for key, value in self.headers if key.lower() == name.lower()]

    def json(self):
        return json.loads(self.body.decode('utf-8')) if self.body else None


def json_response(status, payload, headers=None, cache='no-store'):
    body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    head = [('Content-Type', 'application/json; charset=utf-8'), ('Cache-Control', cache)]
    return Response(status, body, head + list(headers or []))


def error(status, code, message=None, headers=None):
    payload = {'error': code}
    if message:
        payload['message'] = message
    return json_response(status, payload, headers)


def _unconfirmed():
    return error(503, 'github_unavailable', 'GitHub did not confirm your access. Try again in a minute.')


def html_page(status, title, text, headers=None):
    # Fixed text only: nothing from the request or from GitHub is echoed here.
    body = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="robots" content="noindex">'
            '<title>%s</title></head><body><h1>%s</h1><p>%s</p><p><a href="/">Back to the board</a></p></body></html>'
            % (title, title, text)).encode('utf-8')
    head = [('Content-Type', 'text/html; charset=utf-8'), ('Cache-Control', 'no-store')]
    return Response(status, body, head + list(headers or []))


def get_header(headers, name):
    wanted = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == wanted:
            return value if isinstance(value, str) else str(value)
    return ''


def parse_cookies(header):
    cookies = {}
    for part in (header or '').split(';'):
        name, sep, value = part.strip().partition('=')
        if sep and name and name not in cookies:
            cookies[name] = value.strip()
    return cookies


def cookie(name, value, max_age):
    return '%s=%s; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=%d' % (name, value, max_age)


def clear_cookie(name):
    return cookie(name, '', 0)


def parse_decider_ids(values):
    """Numeric GitHub account ids, or an empty set when any entry is not one (fail closed)."""
    ids = set()
    for value in values or ():
        text = str(value).strip()
        if not text:
            continue
        if isinstance(value, bool) or not DECIDER_ID.match(text):
            return frozenset()
        ids.add(int(text))
    return frozenset(ids)


class Config:
    def __init__(self, repo='', read_token='', client_id='', client_secret='', deciders=(), public_origin='',
                 done_window_days=30, web_dir='', max_streams=50, access_recheck_seconds=ACCESS_RECHECK_SECONDS,
                 access_grace_seconds=ACCESS_GRACE_SECONDS):
        self.repo = repo
        self.read_token = read_token
        self.client_id = client_id
        self.client_secret = client_secret
        self.deciders = parse_decider_ids(deciders)
        self.public_origin = public_origin.rstrip('/')
        self.done_window_days = done_window_days
        self.web_dir = web_dir
        self.max_streams = max_streams
        self.access_recheck_seconds = access_recheck_seconds
        self.access_grace_seconds = access_grace_seconds

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        deciders = re.split(r'[\s,]+', env.get('UI_DECIDER_IDS', '') or '')
        web_dir = env.get('UI_WEB_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web', 'dist')
        try:
            days = int(env.get('UI_DONE_WINDOW_DAYS', '30'))
        except ValueError:
            days = 30
        try:
            streams = int(env.get('UI_MAX_STREAMS', '50'))
        except ValueError:
            streams = 50
        try:
            recheck = int(env.get('UI_ACCESS_RECHECK_SECONDS', str(ACCESS_RECHECK_SECONDS)))
        except ValueError:
            recheck = ACCESS_RECHECK_SECONDS
        return cls(repo=env.get('GITHUB_REPO', ''), read_token=env.get('GH_TOKEN', ''),
                   client_id=env.get('GITHUB_OAUTH_CLIENT_ID', ''), client_secret=env.get('GITHUB_OAUTH_CLIENT_SECRET', ''),
                   deciders=deciders, public_origin=env.get('UI_PUBLIC_ORIGIN', ''),
                   done_window_days=max(1, min(days, 365)), web_dir=web_dir, max_streams=max(1, streams),
                   access_recheck_seconds=max(15, min(recheck, 240)))

    def missing(self):
        """Names of the settings still missing. Values are never reported."""
        names = []
        if not re.match(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$', self.repo or ''):
            names.append('GITHUB_REPO')
        for name, value in (('GH_TOKEN', self.read_token), ('GITHUB_OAUTH_CLIENT_ID', self.client_id),
                            ('GITHUB_OAUTH_CLIENT_SECRET', self.client_secret)):
            if not value:
                names.append(name)
        if not self.deciders:
            names.append('UI_DECIDER_IDS')
        if not re.match(r'^https://[A-Za-z0-9.-]+(:[0-9]+)?$', self.public_origin or ''):
            names.append('UI_PUBLIC_ORIGIN')
        return names


class Broadcaster:
    """Latest board version plus a sequence number that SSE streams wait on."""

    def __init__(self):
        self._cond = threading.Condition()
        self.seq = 0
        self.version = None

    def publish(self, version):
        with self._cond:
            if version == self.version:
                return False
            self.version = version
            self.seq += 1
            self._cond.notify_all()
            return True

    def wait(self, seq, timeout):
        """(seq, version) once the sequence moves past `seq`, else None after `timeout`."""
        with self._cond:
            if self.seq == seq:
                self._cond.wait(timeout)
            if self.seq != seq:
                return self.seq, self.version
            return None


class BoardWatcher:
    """Turns the ingest's change signal into a published board version.

    `store.signal(repo)` returns the fingerprint the ingest stored in
    board_signal (or None). `store.wait_for_signal(timeout)` blocks on
    LISTEN obs_board and returns when a NOTIFY arrived or the timeout passed.
    """

    def __init__(self, app, store, recheck_seconds=30, sleep=time.sleep):
        self.app = app
        self.store = store
        self.recheck_seconds = recheck_seconds
        self.sleep = sleep
        self.last = object()

    def check_once(self):
        fingerprint = self.store.signal(self.app.config.repo)
        if fingerprint == self.last:
            return False
        # Marked as handled only once its version is published: if reading the board
        # fails, the next round tries the same signal again.
        published = self.app.broadcaster.publish(self.app.current_version())
        self.last = fingerprint
        return published

    def run(self, stop=None):  # pragma: no cover - exercised on the host
        backoff = 1
        while not (stop and stop.is_set()):
            try:
                self.check_once()
                self.store.wait_for_signal(self.recheck_seconds)
                backoff = 1
            except Exception as err:  # noqa: BLE001 - keep the watcher alive, log the class only
                print('ui: board watcher error (%s); retrying' % type(err).__name__, flush=True)
                self.store.reset_listener()
                self.sleep(backoff)
                backoff = min(backoff * 2, 30)


class App:
    def __init__(self, config, store, github, sessions, broadcaster=None, keepalive_seconds=KEEPALIVE_SECONDS):
        self.config = config
        self.store = store
        self.github = github
        self.sessions = sessions
        self.broadcaster = broadcaster or Broadcaster()
        self.keepalive_seconds = keepalive_seconds
        self._deciding = set()
        self._decision_lock = threading.Lock()
        self._streams = threading.BoundedSemaphore(config.max_streams)
        self.missing = config.missing()

    # ---- entry point
    def handle(self, method, path, headers=None, body=b''):
        headers = headers or {}
        parsed = urllib.parse.urlsplit(path)
        route = parsed.path or '/'
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        try:
            response = self._route(method, route, query, headers, body)
        except StoreUnavailable:
            response = error(503, 'unavailable', 'The board database is not reachable.')
        response.headers.extend(SECURITY_HEADERS)
        return response

    def _route(self, method, route, query, headers, body):
        if route == '/healthz':
            return json_response(200, {'ok': True, 'configured': not self.missing})
        is_api = route == '/api' or route.startswith('/api/')
        is_auth = route.startswith('/auth/')
        if (is_api or is_auth) and self.missing:
            return error(503, 'unavailable', 'The board service is not configured yet.')
        if is_api:
            return self._api(method, route, headers, body)
        if is_auth:
            return self._auth(method, route, query, headers)
        if method in ('GET', 'HEAD'):
            return self._static(route, head=(method == 'HEAD'))
        return Response(405, b'', [('Allow', 'GET, HEAD')])

    # ---- session helpers
    def _session(self, headers):
        raw = parse_cookies(get_header(headers, 'Cookie')).get(SESSION_COOKIE, '')
        return raw, self.sessions.get(raw)

    def _write_allowed(self, session, headers):
        origin = get_header(headers, 'Origin')
        if not origin or origin.rstrip('/') != self.config.public_origin:
            return False
        return session.csrf_ok(get_header(headers, 'X-CSRF-Token'))

    # ---- auth/*
    def _auth(self, method, route, query, headers):
        if route == '/auth/login' and method == 'GET':
            state, nonce = self.sessions.new_state()
            location = self.github.authorize_url(self._redirect_uri(), state)
            return Response(302, b'', [('Location', location), ('Cache-Control', 'no-store'),
                                       ('Set-Cookie', cookie(STATE_COOKIE, nonce, 600))])
        if route == '/auth/callback' and method == 'GET':
            return self._callback(query, headers)
        if route == '/auth/logout' and method == 'POST':
            raw, session = self._session(headers)
            if session is None:
                return error(401, 'unauthorized')
            if not self._write_allowed(session, headers):
                return error(403, 'forbidden', 'Missing or wrong CSRF token.')
            dropped = self.sessions.drop(raw)
            if dropped is not None:
                self.github.revoke(dropped.token)
            return Response(204, b'', [('Cache-Control', 'no-store'), ('Set-Cookie', clear_cookie(SESSION_COOKIE))])
        return error(404, 'not_found')

    def _redirect_uri(self):
        return self.config.public_origin + '/auth/callback'

    def _callback(self, query, headers):
        clear_state = ('Set-Cookie', clear_cookie(STATE_COOKIE))
        refused = html_page(403, 'Sign-in refused', 'This board is open to the listed deciders only.', [clear_state])
        unavailable = html_page(502, 'GitHub did not answer', 'Sign-in could not finish. Try again in a minute.',
                                [clear_state])
        state = (query.get('state') or [''])[0]
        code = (query.get('code') or [''])[0]
        nonce = parse_cookies(get_header(headers, 'Cookie')).get(STATE_COOKIE, '')
        if not self.sessions.take_state(state, nonce) or not code or query.get('error'):
            return refused
        try:
            token, expires_in = self.github.exchange_code(code, self._redirect_uri())
        except GitHubError:
            return unavailable
        if session_life(expires_in, self.sessions.max_seconds) is None:
            # Missing, invalid or too short: the GitHub App must issue expiring user tokens.
            print('ui: sign-in refused; the token has no usable expiry', flush=True)
            self.github.revoke(token)
            return html_page(403, 'Sign-in refused',
                             'The sign-in app must issue expiring user tokens. Ask the board operator.', [clear_state])
        try:
            user = self.github.current_user(token)
        except GitHubError:
            self.github.revoke(token)
            return unavailable
        user_id = account_id(user)
        if person(user)['isBot'] or user_id not in self.config.deciders:
            print('ui: sign-in refused for an account outside the decider list', flush=True)
            self.github.revoke(token)
            return refused
        try:
            access = self.github.repo_access(token)
        except GitHubError:
            self.github.revoke(token)
            return unavailable
        if access != 'ok':
            print('ui: sign-in refused; the account cannot read the board repository', flush=True)
            self.github.revoke(token)
            return html_page(403, 'Sign-in refused', 'Your GitHub account cannot read the board repository.',
                             [clear_state])
        raw = self.sessions.create(user_id, str(user.get('login') or ''), user.get('name') or None,
                                   user.get('avatar_url') or None, token, expires_in)
        session = self.sessions.get(raw)
        max_age = max(60, int(session.expires_at - self.sessions.clock()))
        return Response(302, b'', [('Location', self.config.public_origin + '/'), ('Cache-Control', 'no-store'),
                                   ('Set-Cookie', cookie(SESSION_COOKIE, raw, max_age)), clear_state])

    # ---- api/*
    def preauthorize(self, method, path, headers=None):
        """The checks that need no body, for the server to run before it reads one.

        Returns the refusal (401, 403 or 503) for a POST to api/* or auth/logout
        without a valid session, Origin and CSRF token, else None. `handle` runs the
        same checks again, so a caller that skips this loses nothing but the early answer.
        """
        if method != 'POST':
            return None
        route = urllib.parse.urlsplit(path).path or '/'
        if not (route == '/api' or route.startswith('/api/') or route == '/auth/logout'):
            return None
        if self.missing:
            response = error(503, 'unavailable', 'The board service is not configured yet.')
        else:
            _raw, session = self._session(headers or {})
            if session is None:
                response = error(401, 'unauthorized')
            elif not self._write_allowed(session, headers or {}):
                response = error(403, 'forbidden', 'Missing or wrong CSRF token.')
            else:
                return None
        response.headers.extend(SECURITY_HEADERS)
        return response

    @staticmethod
    def accepts_body(method, path):
        """Only a comment POST has a body worth reading; every other answer ignores it."""
        return method == 'POST' and bool(COMMENT_PATH.match(urllib.parse.urlsplit(path).path or ''))

    def _access(self, raw, session):
        """None while GitHub confirms the session's access, else the answer to send.

        Access confirmed less than `access_recheck_seconds` ago: served. Older: the
        request does not read anything until GitHub answers again. One check runs per
        session, on its own thread; every request of that session, the one that
        started it included, waits for its result at most ACCESS_WAIT_SECONDS in
        total, then gets 503. The clock and the session are read again once the
        result is in: 'revoked' or 'denied' ends the session (401). Only a confirmed
        failure to reach GitHub is tolerated, until `access_grace_seconds` after the
        last confirmation (measured when the failure is known), with a new attempt at
        most every ACCESS_RETRY_SECONDS after that failure; then 503 until GitHub
        answers.
        """
        began = time.monotonic()
        now = self.sessions.clock()
        if now - session.last_ok < self.config.access_recheck_seconds:
            return None
        decided = self._while_github_down(session, now)
        if decided is not _CHECK:
            return decided
        if not session.check_lock.acquire(timeout=ACCESS_WAIT_SECONDS):
            print('ui: access check still running; request not served', flush=True)
            return _unconfirmed()
        try:
            if self.sessions.get(raw) is not session:
                return error(401, 'unauthorized', ACCESS_ENDED)
            check = session.check
            if check is None:
                now = self.sessions.clock()
                if now - session.last_ok < self.config.access_recheck_seconds:
                    return None  # a check that ended meanwhile confirmed access
                decided = self._while_github_down(session, now)
                if decided is not _CHECK:
                    return decided
                check = session.check = threading.Event()
                threading.Thread(target=self._check_access, args=(raw, session, check, now),
                                 name='ui-access-check', daemon=True).start()
        finally:
            session.check_lock.release()
        if not check.wait(max(0.0, ACCESS_WAIT_SECONDS - (time.monotonic() - began))):
            print('ui: access check still running; request not served', flush=True)
            return _unconfirmed()
        if self.sessions.get(raw) is not session:
            return error(401, 'unauthorized', ACCESS_ENDED)
        now = self.sessions.clock()
        if now - session.last_ok < self.config.access_recheck_seconds:
            return None
        if session.github_down:
            return self._within_grace(session, now)
        return _unconfirmed()

    def _check_access(self, raw, session, check, started):
        """One access check (its own thread). `started` is the clock when it began."""
        verdict = None
        try:
            try:
                verdict = self.github.repo_access(session.token)
            except GitHubError:
                print('ui: access check could not reach GitHub', flush=True)
            except Exception as err:  # noqa: BLE001 - counted as not reaching GitHub; log the class only
                print('ui: access check failed (%s)' % type(err).__name__, flush=True)
            with session.check_lock:
                session.checked_at = self.sessions.clock()  # the next attempt counts from here
                session.github_down = verdict is None
                if verdict == 'ok':
                    session.last_ok = started
            if verdict not in (None, 'ok'):
                self.sessions.drop(raw)
                if verdict == 'denied':
                    try:
                        self.github.revoke(session.token)
                    except Exception as err:  # noqa: BLE001 - the session is gone either way
                        print('ui: token revoke failed (%s)' % type(err).__name__, flush=True)
                print('ui: session ended; GitHub no longer confirms access (%s)' % verdict, flush=True)
        finally:
            with session.check_lock:
                session.check = None
            check.set()

    def _while_github_down(self, session, now):
        """After a confirmed failure to reach GitHub, attempts are spaced ACCESS_RETRY_SECONDS apart."""
        if session.github_down and now - session.checked_at < ACCESS_RETRY_SECONDS:
            return self._within_grace(session, now)
        return _CHECK

    def _within_grace(self, session, now):
        return None if now - session.last_ok <= self.config.access_grace_seconds else _unconfirmed()

    def _api(self, method, route, headers, body):
        raw, session = self._session(headers)
        if session is None:
            return error(401, 'unauthorized')
        if method == 'POST' and not self._write_allowed(session, headers):
            return error(403, 'forbidden', 'Missing or wrong CSRF token.')
        refused = self._access(raw, session)
        if refused is not None:
            return refused
        if method == 'GET':
            if route == '/api/me':
                return json_response(200, {'login': session.login, 'name': session.name, 'avatarUrl': session.avatar_url,
                                           'repo': self.config.repo, 'csrfToken': session.csrf})
            if route == '/api/board':
                return self._board(headers)
            if route == '/api/events':
                return self._events(raw)
            if route == '/api/dashboard':
                return json_response(200, build_dashboard(self.store.dashboard(self.config.repo)))
            match = ISSUE_PATH.match(route)
            if match and int(match.group(1)) <= MAX_ISSUE_NUMBER:
                return self._issue(int(match.group(1)))
        if method == 'POST':
            match = DECIDE_PATH.fullmatch(route)
            if match and int(match.group(1)) <= MAX_ISSUE_NUMBER:
                return self._decide(raw, session, int(match.group(1)))
            match = COMMENT_PATH.match(route)
            if match and int(match.group(1)) <= MAX_ISSUE_NUMBER:
                return self._comment(raw, session, int(match.group(1)), body)
        return error(404, 'not_found')

    def board_payload(self):
        data = self.store.board_data(self.config.repo, self.config.done_window_days)
        return boardmod.build_board(self.config.repo, data, self.config.done_window_days)

    def current_version(self):
        return self.board_payload()['version']

    def _board(self, headers):
        payload = self.board_payload()
        tag = boardmod.etag(payload['version'])
        cache = 'private, no-cache'
        if boardmod.etag_matches(get_header(headers, 'If-None-Match'), payload['version']):
            return Response(304, b'', [('ETag', tag), ('Cache-Control', cache)])
        return json_response(200, payload, [('ETag', tag)], cache=cache)

    def _events(self, raw):
        if not self._streams.acquire(blocking=False):
            return error(503, 'unavailable', 'Too many open event streams.')
        try:
            seq = self.broadcaster.seq
            version = self.current_version()
        except BaseException:
            self._streams.release()
            raise
        head = [('Content-Type', 'text/event-stream; charset=utf-8'), ('Cache-Control', 'no-store'),
                ('X-Accel-Buffering', 'no')]
        return Response(200, b'', head, stream=EventStream(self._event_stream(raw, seq, version), self._streams.release))

    def _event_stream(self, raw, seq, version):
        yield b'retry: 5000\n\n'
        yield sse_event(version)
        while True:
            result = self.broadcaster.wait(seq, self.keepalive_seconds)
            session = self.sessions.get(raw)
            if session is None or self._access(raw, session) is not None:
                return
            if result is None:
                yield b': keep-alive\n\n'
            else:
                seq, version = result
                yield sse_event(version)

    def _issue(self, number):
        try:
            issue = self.github.issue(number)
            events, truncated = self.github.timeline(number)
        except NotFound:
            return error(404, 'not_found')
        except GitHubError:
            return error(502, 'github_unavailable', 'GitHub did not answer. Try again.')
        pr_row = self.store.latest_pr(self.config.repo, number)
        labels = [label.get('name') for label in issue.get('labels') or [] if isinstance(label, dict) and label.get('name')]
        state = 'closed' if issue.get('state') == 'closed' else 'open'
        column, anomaly = boardmod.derive_column(labels, state)
        items = [item for item in (timeline_item(e) for e in events if isinstance(e, dict)) if item is not None]
        items.sort(key=lambda item: item.get('createdAt') or '')
        milestone = issue.get('milestone') or None
        payload = {
            'number': number,
            'title': issue.get('title') or '',
            'url': issue.get('html_url') or 'https://github.com/%s/issues/%d' % (self.config.repo, number),
            'state': state,
            'column': column,
            'anomaly': anomaly,
            'labels': labels,
            'isEpic': boardmod.EPIC_LABEL in labels,
            'milestone': milestone.get('number') if isinstance(milestone, dict) else None,
            'pr': boardmod.pr_view(pr_row),
            'author': person(issue.get('user')),
            'createdAt': boardmod.iso(issue.get('created_at')),
            'updatedAt': boardmod.iso(issue.get('updated_at')),
            'body': issue.get('body') or '',
            'timeline': items,
            'timelineTruncated': truncated,
        }
        return json_response(200, payload)

    def _decide(self, raw, session, number):
        # One live transition per issue. Never use the cached card as authorization.
        with self._decision_lock:
            if number in self._deciding:
                return error(409, 'decision_in_progress')
            self._deciding.add(number)
        try:
            try:
                issue = self.github.issue(number)
            except NotFound:
                return error(404, 'not_found')
            except GitHubError:
                return error(502, 'github_unavailable')
            labels = [x['name'] for x in issue.get('labels') or []
                      if isinstance(x, dict) and isinstance(x.get('name'), str)]
            if (issue.get('number') != number or issue.get('state') != 'open'
                    or boardmod.derive_column(labels)[0] != 'blocked'
                    or 'human:pending' not in labels or 'human:decided' in labels):
                return error(409, 'not_pending')
            try:
                self.github.mark_decided(number, session.token)
            except GitHubError as err:
                if err.status == 401:
                    self.sessions.drop(raw)
                    return error(401, 'unauthorized')
                return error(502, 'decision_unconfirmed')
            return json_response(200, {'number': number, 'decided': True})
        finally:
            with self._decision_lock:
                self._deciding.discard(number)

    def _comment(self, raw, session, number, body):
        if len(body or b'') > MAX_BODY_BYTES:
            return error(422, 'invalid', 'The comment is too long.')
        try:
            data = json.loads((body or b'').decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return error(422, 'invalid', 'The body must be JSON.')
        text = data.get('body') if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_COMMENT_CHARS:
            return error(422, 'invalid', 'A comment has 1 to 65536 characters.')
        try:
            self.github.issue(number)  # read-only token: the number must be an issue of this repo, not a PR
        except NotFound:
            return error(404, 'not_found')
        except GitHubError:
            # The service's read token, not the person's: a 401 here says nothing about
            # the session, which stays.
            return error(502, 'github_unavailable', 'GitHub did not answer. Try again.')
        try:
            created = self.github.create_comment(number, text, session.token)
        except NotFound:
            return error(404, 'not_found')
        except GitHubError as err:
            if err.status == 401:
                self.sessions.drop(raw)
                return error(401, 'unauthorized', 'Your GitHub sign-in expired. Sign in again.')
            return error(502, 'github_unavailable', 'GitHub did not accept the comment. Try again.')
        return json_response(201, {'item': comment_item(created)})

    # ---- static shell (ui/web/dist)
    def _static(self, route, head=False):
        root = os.path.realpath(self.config.web_dir) if self.config.web_dir else ''
        if not root or not os.path.isfile(os.path.join(root, 'index.html')):
            return Response(503, b'The board front is not built on this host.\n',
                            [('Content-Type', 'text/plain; charset=utf-8'), ('Cache-Control', 'no-store')])
        rel = urllib.parse.unquote(route).lstrip('/') or 'index.html'
        parts = rel.split('/')
        if '\x00' in rel or '\\' in rel or any(p in ('', '.', '..') or p.startswith('.') for p in parts):
            return Response(404, b'Not found\n', [('Content-Type', 'text/plain; charset=utf-8')])
        full = os.path.realpath(os.path.join(root, *parts))
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return Response(404, b'Not found\n', [('Content-Type', 'text/plain; charset=utf-8')])
        with open(full, 'rb') as fh:
            data = fh.read()
        ext = os.path.splitext(full)[1].lower()
        ctype = CONTENT_TYPES.get(ext) or mimetypes.guess_type(full)[0] or 'application/octet-stream'
        cache = 'public, max-age=31536000, immutable' if parts[0] == 'assets' else 'no-cache'
        headers = [('Content-Type', ctype), ('Cache-Control', cache), ('Content-Length', str(len(data)))]
        return Response(200, b'' if head else data, headers)


class EventStream:
    """Iterator of SSE chunks. `close()` frees the stream slot once, started or not."""

    def __init__(self, gen, release):
        self._gen = gen
        self._release = release
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self._gen)
        except StopIteration:
            self.close()
            raise

    def close(self):
        if not self._closed:
            self._closed = True
            self._gen.close()
            self._release()


def sse_event(version):
    return ('event: board\ndata: %s\n\n' % json.dumps({'version': version}, separators=(',', ':'))).encode('utf-8')
