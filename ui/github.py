"""GitHub calls of the board UI.

Every call goes through one `http(method, url, headers, body, timeout)` callable
that returns `(status, headers_dict, body_bytes)`. Production uses urllib; tests
pass a fake, so no test reaches GitHub.

Two kinds of token:
- the host's read-only token (GH_TOKEN) for reads of the issue and its timeline;
- the signed-in user's token for comments and decisions, for `GET /user`, and
  for the access check (`GET /repos/{repo}`) at sign-in and every few minutes.
The user's token is never logged and never returned to the browser.
"""
import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request

API = 'https://api.github.com'
WEB = 'https://github.com'
API_VERSION = '2022-11-28'
USER_AGENT = 'relentless-obs-board-ui'
TIMEOUT = 15
TIMELINE_PAGE_SIZE = 100
TIMELINE_MAX_PAGES = 10
TIMELINE_KINDS = frozenset({'labeled', 'unlabeled', 'commented', 'closed', 'reopened', 'milestoned', 'demilestoned'})
LINK_NEXT = re.compile(r'<[^>]+>;\s*rel="next"')


class GitHubError(Exception):
    """GitHub refused, failed, or timed out. `status` is the HTTP status or 0."""

    def __init__(self, status, what):
        super().__init__('%s -> %s' % (what, status))
        self.status = status


class NotFound(GitHubError):
    pass


def urllib_http(method, url, headers, body, timeout):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https hosts)
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()) if err.headers else {}, err.read() or b''


def _header(headers, name):
    wanted = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == wanted:
            return value
    return ''


def is_bot(user):
    if not user:
        return False
    login = str(user.get('login') or '')
    return user.get('type') == 'Bot' or login.endswith('[bot]')


def account_id(user):
    """GitHub's numeric account id (stable across login renames), or None."""
    value = (user or {}).get('id')
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def parse_expires_in(value):
    """`expires_in` of a token answer as an int, or None when missing or not a whole number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def person(user):
    user = user or {}
    return {
        'login': user.get('login') or 'ghost',
        'avatarUrl': user.get('avatar_url') or None,
        'isBot': is_bot(user),
    }


class GitHub:
    def __init__(self, repo, read_token, client_id='', client_secret='', http=urllib_http):
        self.repo = repo
        self.read_token = read_token
        self.client_id = client_id
        self.client_secret = client_secret
        self.http = http

    # ---- transport
    def _call(self, method, url, token=None, payload=None, what='', extra_headers=None, basic=None):
        headers = {
            'Accept': 'application/vnd.github+json',
            'User-Agent': USER_AGENT,
            'X-GitHub-Api-Version': API_VERSION,
        }
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if basic:
            raw = ('%s:%s' % basic).encode('utf-8')
            headers['Authorization'] = 'Basic ' + base64.b64encode(raw).decode('ascii')
        if extra_headers:
            headers.update(extra_headers)
        body = None
        if payload is not None:
            body = json.dumps(payload).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            status, resp_headers, raw = self.http(method, url, headers, body, TIMEOUT)
        except (OSError, ValueError) as err:
            raise GitHubError(0, what or method) from err
        return status, resp_headers, raw

    def _json(self, raw, what):
        try:
            return json.loads(raw.decode('utf-8')) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise GitHubError(0, what) from err

    def _repo_url(self, suffix):
        return '%s/repos/%s%s' % (API, self.repo, suffix)

    # ---- OAuth (GitHub App user-to-server tokens)
    def authorize_url(self, redirect_uri, state):
        query = urllib.parse.urlencode({
            'client_id': self.client_id,
            'redirect_uri': redirect_uri,
            'state': state,
            'allow_signup': 'false',
        })
        return '%s/login/oauth/authorize?%s' % (WEB, query)

    def exchange_code(self, code, redirect_uri):
        """Return (access_token, expires_in or None). Raises GitHubError."""
        form = urllib.parse.urlencode({
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'code': code,
            'redirect_uri': redirect_uri,
        }).encode('ascii')
        headers = {
            'Accept': 'application/json',
            'User-Agent': USER_AGENT,
            'Content-Type': 'application/x-www-form-urlencoded',
        }
        try:
            status, _h, raw = self.http('POST', WEB + '/login/oauth/access_token', headers, form, TIMEOUT)
        except (OSError, ValueError) as err:
            raise GitHubError(0, 'token exchange') from err
        data = self._json(raw, 'token exchange') if status == 200 else None
        # GitHub answers 200 with {"error": ...} for a bad or reused code.
        if not isinstance(data, dict) or not data.get('access_token'):
            raise GitHubError(status, 'token exchange')
        return str(data['access_token']), parse_expires_in(data.get('expires_in'))

    def current_user(self, token):
        """`GET /user` with the user's token. The numeric `id` is required: it is what authorizes."""
        status, _h, raw = self._call('GET', API + '/user', token=token, what='GET /user')
        if status != 200:
            raise GitHubError(status, 'GET /user')
        data = self._json(raw, 'GET /user')
        if not isinstance(data, dict) or not data.get('login') or account_id(data) is None:
            raise GitHubError(status, 'GET /user')
        return data

    def repo_access(self, token):
        """Ask GitHub, with the user's own token, whether it can still read the target repo.

        Returns 'ok', 'revoked' (401: the token was revoked or expired) or 'denied'
        (404, a plain 403, or another repo answered: no access, the app is not
        installed there, or the repo moved). Raises GitHubError when GitHub could not
        answer (network, 5xx, rate limit), which the caller treats as transient.
        """
        status, headers, raw = self._call('GET', self._repo_url(''), token=token, what='GET repo')
        if status == 401:
            return 'revoked'
        if status == 403 and (_header(headers, 'Retry-After') or _header(headers, 'X-RateLimit-Remaining') == '0'):
            raise GitHubError(status, 'GET repo')
        if status in (403, 404, 410):
            return 'denied'
        if status != 200:
            raise GitHubError(status, 'GET repo')
        data = self._json(raw, 'GET repo')
        if not isinstance(data, dict) or str(data.get('full_name') or '').lower() != self.repo.lower():
            return 'denied'
        permissions = data.get('permissions')
        if isinstance(permissions, dict) and permissions.get('pull') is False:
            return 'denied'
        return 'ok'

    def revoke(self, token):
        """Best effort. Never raises."""
        if not token or not self.client_id or not self.client_secret:
            return False
        try:
            status, _h, _raw = self._call(
                'DELETE', '%s/applications/%s/token' % (API, urllib.parse.quote(self.client_id, safe='')),
                payload={'access_token': token}, what='revoke', basic=(self.client_id, self.client_secret))
        except GitHubError:
            return False
        return status == 204

    # ---- reads with the host's read-only token
    def issue(self, number):
        status, _h, raw = self._call('GET', self._repo_url('/issues/%d' % number), token=self.read_token,
                                     what='GET issue')
        if status in (404, 410):
            raise NotFound(status, 'GET issue')
        if status != 200:
            raise GitHubError(status, 'GET issue')
        data = self._json(raw, 'GET issue')
        if not isinstance(data, dict) or data.get('pull_request'):
            # A pull request is not a card.
            raise NotFound(404, 'GET issue')
        return data

    def timeline(self, number, max_pages=None):
        """Return (items, truncated). Items keep GitHub's order (ascending)."""
        items = []
        for page in range(1, (max_pages or TIMELINE_MAX_PAGES) + 1):
            url = self._repo_url('/issues/%d/timeline?per_page=%d&page=%d' % (number, TIMELINE_PAGE_SIZE, page))
            status, headers, raw = self._call('GET', url, token=self.read_token, what='GET timeline')
            if status in (404, 410):
                raise NotFound(status, 'GET timeline')
            if status != 200:
                raise GitHubError(status, 'GET timeline')
            data = self._json(raw, 'GET timeline')
            if not isinstance(data, list):
                raise GitHubError(status, 'GET timeline')
            items.extend(data)
            if not LINK_NEXT.search(_header(headers, 'Link') or ''):
                return items, False
        return items, True

    # ---- writes with the signed-in user's token
    def mark_decided(self, number, user_token):
        # Never replace all labels from a snapshot. Add the wake-up label before
        # removing pending, so a refused write leaves the request visible.
        url = self._repo_url('/issues/%d/labels' % number)
        status, _, raw = self._call('POST', url, token=user_token,
                                    payload={'labels': ['human:decided']}, what='mark decided')
        if status != 200:
            raise GitHubError(status, 'mark decided')
        added = self._json(raw, 'mark decided')
        if not isinstance(added, list) or not any(isinstance(x, dict) and x.get('name') == 'human:decided'
                                                 for x in added):
            raise GitHubError(0, 'mark decided')
        if not any(isinstance(x, dict) and x.get('name') == 'human:pending' for x in added):
            return
        status, _, raw = self._call('DELETE', url + '/human%3Apending', token=user_token, what='clear pending')
        if status == 200:
            remaining = self._json(raw, 'clear pending')
        elif status == 404:  # The resumed worker may already have cleared pending.
            remaining = self.issue(number).get('labels')
        else:
            raise GitHubError(status, 'clear pending')
        if not isinstance(remaining, list):
            raise GitHubError(0, 'clear pending')
        names = [x.get('name') for x in remaining if isinstance(x, dict)]
        if 'human:pending' in names or 'human:decided' not in names:
            raise GitHubError(0, 'decision unconfirmed')

    def create_comment(self, number, body, user_token):
        status, _h, raw = self._call('POST', self._repo_url('/issues/%d/comments' % number), token=user_token,
                                     payload={'body': body}, what='POST comment')
        if status == 201:
            data = self._json(raw, 'POST comment')
            if isinstance(data, dict):
                return data
        if status in (404, 410):
            raise NotFound(status, 'POST comment')
        raise GitHubError(status, 'POST comment')


def timeline_item(event):
    """Contract timeline item, or None for kinds the board leaves out."""
    kind = event.get('event')
    if kind not in TIMELINE_KINDS:
        return None
    if kind == 'commented':
        return comment_item(event)
    item = {
        'id': 'event-%s' % event.get('id'),
        'kind': kind,
        'actor': person(event.get('actor')),
        'createdAt': iso_z(event.get('created_at')),
    }
    if kind in ('labeled', 'unlabeled'):
        item['label'] = (event.get('label') or {}).get('name') or ''
    if kind in ('milestoned', 'demilestoned'):
        item['milestoneTitle'] = (event.get('milestone') or {}).get('title') or ''
    return item


def comment_item(comment):
    return {
        'id': 'comment-%s' % comment.get('id'),
        'kind': 'commented',
        'actor': person(comment.get('user') or comment.get('actor')),
        'createdAt': iso_z(comment.get('created_at')),
        'body': comment.get('body') or '',
        'url': comment.get('html_url') or '',
    }


def iso_z(value):
    if not value:
        return None
    text = str(value)
    if text.endswith('+00:00'):
        text = text[:-6] + 'Z'
    return text
