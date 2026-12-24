"""Fakes for the board UI tests: GitHub over a recorded HTTP callable, Postgres as dicts.

Nothing here opens a socket to GitHub or a database.
"""
import datetime
import json
import re
import urllib.parse

from ui.app import App, Config, StoreUnavailable
from ui.github import GitHub
from ui.sessions import SessionStore

REPO = 'OWNER/REPO'
ORIGIN = 'https://board.placeholder.example'
READ_TOKEN = 'read-only-token-placeholder'
CLIENT_ID = 'client-id-placeholder'
CLIENT_SECRET = 'client-secret-placeholder'
# Deciders are listed by numeric account id; the login is only shown.
USER_IDS = {'alice': 1001, 'bob': 1002, 'mallory': 1003, 'relentless-cloud[bot]': 2001}
DECIDERS = (1001, 1002)


def user_token(login):
    return 'user-token-%s-placeholder' % login


def utc(*args):
    return datetime.datetime(*args, tzinfo=datetime.timezone.utc)


class FakeStore:
    def __init__(self):
        self.issues = [
            {'issue_number': 142, 'title': 'Reject an expired lease', 'state': 'open',
             'labels': 'state:review,review:approved,merge:human,type:fix', 'milestone_number': 3,
             'created_at': utc(2026, 12, 20, 14, 2, 11), 'updated_at': utc(2026, 12, 23, 21, 58, 30), 'closed_at': None},
            {'issue_number': 7, 'title': 'Epic: phase 1', 'state': 'open', 'labels': 'epic', 'milestone_number': None,
             'created_at': utc(2026, 12, 1), 'updated_at': utc(2026, 12, 2), 'closed_at': None},
        ]
        self.prs = [{'issue_number': 142, 'pr_number': 151, 'state': 'open', 'merged': False, 'ci_status': 'passing',
                     'url': 'https://github.com/OWNER/REPO/pull/151'}]
        self.milestones = [{'milestone_number': 3, 'title': 'Phase 1', 'description': 'Exit criterion', 'state': 'open',
                            'due_on': None, 'open_issues': 4, 'closed_issues': 9,
                            'url': 'https://github.com/OWNER/REPO/milestone/3'}]
        self.last_ingest_at = utc(2026, 12, 23, 22, 9, 41)
        self.board_signal = {}
        # ui_dashboard rows by repo, as the view returns them (numeric columns as Decimal).
        self.dashboards = {}
        self.notifications = []
        self.down = False
        self.calls = []

    def _check(self, name):
        self.calls.append(name)
        if self.down:
            raise StoreUnavailable()

    def board_data(self, repo, done_window_days):
        self._check('board_data')
        return {'issues': [dict(r) for r in self.issues], 'prs': [dict(r) for r in self.prs],
                'milestones': [dict(r) for r in self.milestones], 'last_ingest_at': self.last_ingest_at}

    def latest_pr(self, repo, number):
        self._check('latest_pr')
        rows = [r for r in self.prs if r['issue_number'] == number]
        return dict(rows[-1]) if rows else None

    def signal(self, repo):
        self._check('signal')
        return self.board_signal.get(repo)

    def dashboard(self, repo):
        self._check('dashboard')
        self.calls.append(('dashboard', repo))
        return dict(self.dashboards.get(repo, {}))

    def cursor(self):
        return FakeSignalCursor(self)


class FakeSignalCursor:
    """Enough of a psycopg2 cursor for ingest.board_signal.signal_if_changed, backed by FakeStore."""

    def __init__(self, store):
        self.store = store
        self.result = None
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        text = ' '.join(sql.split())
        if text.startswith('SELECT fingerprint FROM board_signal'):
            fp = self.store.board_signal.get(params[0])
            self.result = (fp,) if fp else None
        elif text.startswith('INSERT INTO board_signal'):
            self.store.board_signal[params[0]] = params[1]
        elif text.startswith('SELECT pg_notify'):
            self.store.notifications.append(params)
        else:
            raise AssertionError('unexpected SQL: %s' % text[:80])

    def fetchone(self):
        return self.result


def issue_json(number=142, **extra):
    data = {
        'number': number, 'title': 'Reject an expired lease', 'state': 'open',
        'html_url': 'https://github.com/OWNER/REPO/issues/%d' % number,
        'labels': [{'name': 'state:review'}, {'name': 'review:approved'}],
        'milestone': {'number': 3, 'title': 'Phase 1'},
        'user': {'login': 'octocat', 'avatar_url': 'https://avatars.githubusercontent.com/u/1', 'type': 'User'},
        'created_at': '2026-12-20T14:02:11Z', 'updated_at': '2026-12-23T21:58:30Z', 'body': 'Body <b>source</b>',
    }
    data.update(extra)
    return data


def timeline_json():
    bot = {'login': 'relentless-cloud[bot]', 'avatar_url': 'https://avatars.githubusercontent.com/u/2', 'type': 'Bot'}
    human = {'login': 'octocat', 'avatar_url': 'https://avatars.githubusercontent.com/u/1', 'type': 'User'}
    return [
        {'id': 1, 'event': 'labeled', 'actor': bot, 'created_at': '2026-12-23T21:40:02Z', 'label': {'name': 'state:review'}},
        {'id': 2, 'event': 'cross-referenced', 'actor': human, 'created_at': '2026-12-23T21:41:00Z'},
        {'id': 3, 'event': 'milestoned', 'actor': human, 'created_at': '2026-12-23T21:42:00Z', 'milestone': {'title': 'Phase 1'}},
        {'id': 2231, 'event': 'commented', 'actor': human, 'user': human, 'created_at': '2026-12-23T21:58:30Z',
         'body': 'Looks good', 'html_url': 'https://github.com/OWNER/REPO/issues/142#issuecomment-2231'},
        {'id': 4, 'event': 'unlabeled', 'actor': bot, 'created_at': '2026-12-23T21:59:00Z', 'label': {'name': 'state:in-progress'}},
        {'id': 5, 'event': 'closed', 'actor': human, 'created_at': '2026-12-23T22:00:00Z'},
    ]


class FakeGitHubHTTP:
    """Answers the GitHub endpoints the service uses and records every call."""

    def __init__(self):
        self.calls = []
        self.users = {}
        self.issues = {142: issue_json(142), 9: issue_json(9, pull_request={'url': 'x'})}
        self.timeline_pages = [timeline_json()]
        self.overrides = {}
        self.next_comment_id = 2240
        self.expires_in = 28800          # what the token exchange reports; None leaves the field out
        self.repo_denied = set()         # tokens that GET /repos/OWNER/REPO answers 404 for
        self.repo_revoked = set()        # tokens that GET /repos/OWNER/REPO answers 401 for
        self.repo_down = False           # GET /repos/OWNER/REPO answers 502

    def add_user(self, login, kind='User', user_id=None):
        self.users[user_token(login)] = {'login': login, 'id': user_id or USER_IDS[login], 'name': login.title(),
                                         'type': kind, 'avatar_url': 'https://avatars.githubusercontent.com/u/9'}

    def __call__(self, method, url, headers, body, timeout):
        call = {'method': method, 'url': url, 'headers': dict(headers),
                'body': body.decode('utf-8') if isinstance(body, bytes) else body}
        self.calls.append(call)
        for (o_method, pattern), answer in self.overrides.items():
            if o_method == method and re.search(pattern, url):
                return answer
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path
        auth = headers.get('Authorization', '')
        if method == 'POST' and url == 'https://github.com/login/oauth/access_token':
            form = urllib.parse.parse_qs(call['body'])
            code = form['code'][0]
            if form['client_secret'][0] != CLIENT_SECRET or not code.startswith('code-'):
                return 200, {}, json.dumps({'error': 'bad_verification_code'}).encode()
            answer = {'access_token': user_token(code[5:]), 'token_type': 'bearer'}
            if self.expires_in is not None:
                answer['expires_in'] = self.expires_in
            return 200, {}, json.dumps(answer).encode()
        if method == 'GET' and path == '/user':
            user = self.users.get(auth.replace('Bearer ', ''))
            return (200, {}, json.dumps(user).encode()) if user else (401, {}, b'{}')
        if method == 'GET' and path == '/repos/OWNER/REPO':
            token = auth.replace('Bearer ', '')
            if self.repo_down:
                return 502, {}, b'{}'
            if token in self.repo_revoked or token not in self.users:
                return 401, {}, b'{}'
            if token in self.repo_denied:
                return 404, {}, b'{}'
            return 200, {}, json.dumps({'full_name': 'OWNER/REPO', 'permissions': {'pull': True, 'push': True}}).encode()
        if method == 'DELETE' and path.startswith('/applications/'):
            return 204, {}, b''
        m = re.match(r'^/repos/OWNER/REPO/issues/(\d+)$', path)
        if method == 'GET' and m:
            issue = self.issues.get(int(m.group(1)))
            return (200, {}, json.dumps(issue).encode()) if issue else (404, {}, b'{}')
        m = re.match(r'^/repos/OWNER/REPO/issues/(\d+)/timeline$', path)
        if method == 'GET' and m:
            page = int(urllib.parse.parse_qs(parsed.query)['page'][0])
            rows = self.timeline_pages[page - 1] if page <= len(self.timeline_pages) else []
            headers_out = {}
            if page < len(self.timeline_pages):
                headers_out['Link'] = '<%s&page=%d>; rel="next"' % (url, page + 1)
            return 200, headers_out, json.dumps(rows).encode()
        m = re.match(r'^/repos/OWNER/REPO/issues/(\d+)/comments$', path)
        if method == 'POST' and m:
            user = self.users.get(auth.replace('Bearer ', ''))
            if not user:
                return 401, {}, b'{}'
            self.next_comment_id += 1
            cid = self.next_comment_id
            return 201, {}, json.dumps({
                'id': cid, 'user': user, 'created_at': '2026-12-23T22:11:40Z', 'body': json.loads(call['body'])['body'],
                'html_url': 'https://github.com/OWNER/REPO/issues/%s#issuecomment-%d' % (m.group(1), cid)}).encode()
        return 404, {}, b'{}'

    def calls_to(self, method, fragment):
        return [c for c in self.calls if c['method'] == method and fragment in c['url']]


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def make_app(store=None, http=None, clock=None, keepalive_seconds=20, **config):
    store = store or FakeStore()
    http = http or FakeGitHubHTTP()
    for login in ('alice', 'bob', 'mallory'):
        http.add_user(login)
    http.add_user('relentless-cloud[bot]', kind='Bot')
    settings = dict(repo=REPO, read_token=READ_TOKEN, client_id=CLIENT_ID, client_secret=CLIENT_SECRET,
                    deciders=DECIDERS + (USER_IDS['relentless-cloud[bot]'],), public_origin=ORIGIN, done_window_days=30,
                    web_dir='', max_streams=3)
    settings.update(config)
    cfg = Config(**settings)
    github = GitHub(REPO, READ_TOKEN, CLIENT_ID, CLIENT_SECRET, http=http)
    app = App(cfg, store, github, SessionStore(clock=clock or Clock()), keepalive_seconds=keepalive_seconds)
    return app, store, http


def set_cookie_value(response, name):
    for header in response.header_all('Set-Cookie'):
        key, _, rest = header.partition('=')
        if key == name:
            return rest.split(';', 1)[0]
    return None


def start_login(app):
    response = app.handle('GET', '/auth/login')
    nonce = set_cookie_value(response, '__Host-obs_oauth')
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(response.header('Location')).query)['state'][0]
    return state, nonce


def callback(app, login, state, nonce):
    query = urllib.parse.urlencode({'code': 'code-' + login, 'state': state})
    headers = {'Cookie': '__Host-obs_oauth=%s' % nonce} if nonce else {}
    return app.handle('GET', '/auth/callback?' + query, headers)


def sign_in(app, login='alice'):
    """Return (cookie header dict, csrf token)."""
    state, nonce = start_login(app)
    response = callback(app, login, state, nonce)
    assert response.status == 302, response.status
    raw = set_cookie_value(response, '__Host-obs_board')
    headers = {'Cookie': '__Host-obs_board=%s' % raw}
    me = app.handle('GET', '/api/me', headers).json()
    return headers, me['csrfToken']


def write_headers(cookie_headers, csrf, origin=ORIGIN):
    headers = dict(cookie_headers)
    headers['Content-Type'] = 'application/json'
    if csrf is not None:
        headers['X-CSRF-Token'] = csrf
    if origin is not None:
        headers['Origin'] = origin
    return headers
