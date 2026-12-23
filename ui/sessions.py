"""In-memory sessions and one-time OAuth states.

The user's GitHub token lives only in this process's memory: it is never written
to disk, to the database or to a log. A restart of the `ui` container ends every
session, and deciders sign in again. Cookies carry 32 random bytes; the server
keys its maps by the sha256 of the cookie, so a memory dump of the maps alone
does not give a usable cookie.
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


def _key(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


class Session:
    __slots__ = ('login', 'name', 'avatar_url', 'token', 'csrf', 'expires_at')

    def __init__(self, login, name, avatar_url, token, csrf, expires_at):
        self.login = login
        self.name = name
        self.avatar_url = avatar_url
        self.token = token
        self.csrf = csrf
        self.expires_at = expires_at

    def __repr__(self):
        # Never print the token.
        return 'Session(login=%r)' % self.login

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
    def create(self, login, name, avatar_url, token, expires_in=None):
        """Return the raw cookie value."""
        now = self.clock()
        life = self.max_seconds
        if expires_in:
            life = max(60, min(life, int(expires_in) - 60))
        raw = secrets.token_urlsafe(32)
        session = Session(login, name, avatar_url, token, secrets.token_urlsafe(32), now + life)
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

    def _purge(self, now):
        for key in [k for k, s in self._sessions.items() if now >= s.expires_at]:
            del self._sessions[key]
        for key in [k for k, v in self._states.items() if now > v[0]]:
            del self._states[key]
