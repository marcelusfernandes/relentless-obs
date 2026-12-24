"""In-memory sessions and one-time OAuth states.

The user's GitHub token lives only in this process's memory: it is never written
to disk, to the database or to a log. A restart of the `ui` container ends every
session, and deciders sign in again. Cookies carry 32 random bytes; the server
keys its maps by the sha256 of the cookie, so a memory dump of the maps alone
does not give a usable cookie.

A session never outlives its GitHub token: the token must come with an expiry
(`expires_in`), and the session ends TOKEN_MARGIN_SECONDS before it. A token
without a usable expiry is refused (`session_life` returns None). `sweep()`
removes ended sessions and states; the server runs it every minute, so an idle
session does not stay in memory until the next sign-in.
"""
import hashlib
import hmac
import secrets
import threading
import time

SESSION_MAX_SECONDS = 8 * 3600
STATE_SECONDS = 600
MAX_SESSIONS = 200
MAX_STATES = 500
TOKEN_MARGIN_SECONDS = 300   # a session ends this long before its GitHub token
MIN_SESSION_SECONDS = 600    # a token that leaves less than this is refused
SWEEP_SECONDS = 60


def _key(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def session_life(expires_in, max_seconds=SESSION_MAX_SECONDS):
    """Seconds a session may last for a token that expires in `expires_in`, or None to refuse.

    Missing, non-integer, zero, negative or too short (under MIN_SESSION_SECONDS
    once the margin is taken) is refused: the old rule turned those into an
    8-hour or a 60-second session.
    """
    if isinstance(expires_in, bool) or not isinstance(expires_in, int):
        return None
    life = expires_in - TOKEN_MARGIN_SECONDS
    if life < MIN_SESSION_SECONDS:
        return None
    return min(max_seconds, life)


class Session:
    """`user_id` (GitHub's numeric account id) is what authorizes; `login` is shown only.

    `checked_at` is when the last access check ended, `last_ok` when the last check
    that GitHub confirmed started, `github_down` whether that last check could not
    reach GitHub. `check` is the access check running now (shared by every request
    of the session); `check_lock` guards it and the fields above.
    """
    __slots__ = ('user_id', 'login', 'name', 'avatar_url', 'token', 'csrf', 'expires_at', 'checked_at', 'last_ok',
                 'github_down', 'check_lock', 'check')

    def __init__(self, user_id, login, name, avatar_url, token, csrf, expires_at, checked_at):
        self.user_id = user_id
        self.login = login
        self.name = name
        self.avatar_url = avatar_url
        self.token = token
        self.csrf = csrf
        self.expires_at = expires_at
        self.checked_at = checked_at
        self.last_ok = checked_at
        self.github_down = False
        self.check_lock = threading.Lock()
        self.check = None

    def __repr__(self):
        # Never print the token.
        return 'Session(user_id=%r)' % self.user_id

    def csrf_ok(self, presented):
        return bool(presented) and hmac.compare_digest(self.csrf.encode('utf-8'), presented.encode('utf-8'))


class SessionStore:
    def __init__(self, clock=time.time, max_seconds=SESSION_MAX_SECONDS):
        self.clock = clock
        self.max_seconds = max_seconds
        self._lock = threading.Lock()
        self._sessions = {}
        self._states = {}

    # ---- OAuth state: one use, 10 minutes, bound to a browser cookie
    def new_state(self):
        """Return (state for GitHub, nonce for the browser cookie)."""
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._purge(now)
            if len(self._states) >= MAX_STATES:
                oldest = min(self._states, key=lambda k: self._states[k][0])
                del self._states[oldest]
            self._states[_key(state)] = (now + STATE_SECONDS, _key(nonce))
        return state, nonce

    def take_state(self, state, nonce):
        """True once for a live state whose cookie nonce matches. The state is spent either way."""
        if not state or not nonce:
            return False
        with self._lock:
            entry = self._states.pop(_key(state), None)
        if entry is None:
            return False
        expires_at, nonce_key = entry
        if self.clock() > expires_at:
            return False
        return hmac.compare_digest(nonce_key, _key(nonce))

    # ---- sessions
    def create(self, user_id, login, name, avatar_url, token, expires_in):
        """Return the raw cookie value. Raises ValueError for a token expiry `session_life` refuses.

        The caller has just confirmed the account and its access to the repo, so
        that counts as the first access check.
        """
        life = session_life(expires_in, self.max_seconds)
        if life is None:
            raise ValueError('token expiry refused')
        now = self.clock()
        raw = secrets.token_urlsafe(32)
        session = Session(user_id, login, name, avatar_url, token, secrets.token_urlsafe(32), now + life, now)
        with self._lock:
            self._purge(now)
            if len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions, key=lambda k: self._sessions[k].expires_at)
                del self._sessions[oldest]
            self._sessions[_key(raw)] = session
        return raw

    def get(self, raw):
        if not raw:
            return None
        key = _key(raw)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if self.clock() >= session.expires_at:
                del self._sessions[key]
                return None
            return session

    def drop(self, raw):
        """Remove and return the session, or None."""
        if not raw:
            return None
        with self._lock:
            return self._sessions.pop(_key(raw), None)

    def count(self):
        with self._lock:
            return len(self._sessions)

    def sweep(self):
        """Remove ended sessions and states now. Returns how many sessions went."""
        now = self.clock()
        with self._lock:
            before = len(self._sessions)
            self._purge(now)
            return before - len(self._sessions)

    def sweep_forever(self, interval=SWEEP_SECONDS, stop=None, sleep=time.sleep):  # pragma: no cover - thread loop
        while not (stop and stop.is_set()):
            sleep(interval)
            try:
                self.sweep()
            except Exception as err:  # noqa: BLE001 - keep sweeping; log the class only
                print('ui: session sweep error (%s)' % type(err).__name__, flush=True)

    def _purge(self, now):
        for key in [k for k, s in self._sessions.items() if now >= s.expires_at]:
            del self._sessions[key]
        for key in [k for k, v in self._states.items() if now > v[0]]:
            del self._states[key]
