"""Sessions for the web interface.

Two roles: ``admin`` may change settings and start tests, ``viewer`` may only
look. Passwords come from secret files (``DABGW_ADMIN_PASSWORD_FILE``,
``DABGW_VIEWER_PASSWORD_FILE``). Without an admin password nobody can change
anything; without any password and without ``ui.anonymous_read`` nobody gets
in at all.

Sessions live in memory (a restart logs everybody out), the cookie is
HttpOnly and SameSite=Strict, and every state changing request additionally
needs the ``X-Requested-With`` header, which a foreign site cannot send.
"""

from __future__ import annotations

import hmac
import secrets
import time
from dataclasses import dataclass

from ..config import Settings

COOKIE = "dabgw_session"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "dabgw"
MAX_FAILURES = 5
LOCK_SECONDS = 60.0


@dataclass
class Session:
    token: str
    role: str
    created: float
    last_seen: float


class Auth:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._sessions: dict[str, Session] = {}
        self._failures: dict[str, tuple[int, float]] = {}

    def roles_available(self) -> dict[str, bool]:
        return {"admin": bool(Settings.admin_password()), "viewer": bool(Settings.viewer_password())}

    def locked(self, remote: str) -> float:
        count, since = self._failures.get(remote, (0, 0.0))
        if count >= MAX_FAILURES:
            remaining = LOCK_SECONDS - (time.monotonic() - since)
            if remaining > 0:
                return remaining
            self._failures.pop(remote, None)
        return 0.0

    def login(self, role: str, password: str, remote: str) -> Session | None:
        if self.locked(remote) > 0 or role not in ("admin", "viewer"):
            return None
        expected = Settings.admin_password() if role == "admin" else Settings.viewer_password()
        ok = bool(expected) and hmac.compare_digest(str(expected).encode(), password.encode())
        if not ok:
            count, _ = self._failures.get(remote, (0, 0.0))
            self._failures[remote] = (count + 1, time.monotonic())
            if len(self._failures) > 1000:
                self._failures.clear()
            return None
        self._failures.pop(remote, None)
        now = time.monotonic()
        session = Session(secrets.token_urlsafe(32), role, now, now)
        self._sessions[session.token] = session
        if len(self._sessions) > 200:
            oldest = sorted(self._sessions.values(), key=lambda s: s.last_seen)[:50]
            for old in oldest:
                self._sessions.pop(old.token, None)
        return session

    def logout(self, token: str | None) -> None:
        if token:
            self._sessions.pop(token, None)

    def session(self, token: str | None) -> Session | None:
        if not token:
            return None
        session = self._sessions.get(token)
        if session is None:
            return None
        now = time.monotonic()
        if now - session.created > float(self.settings.get("ui.session_hours")) * 3600:
            self._sessions.pop(token, None)
            return None
        session.last_seen = now
        return session

    def role(self, token: str | None) -> str | None:
        """Effective role of a request: admin, viewer or None."""
        session = self.session(token)
        if session is not None:
            return session.role
        if self.settings.section("ui").get("anonymous_read"):
            return "viewer"
        return None
