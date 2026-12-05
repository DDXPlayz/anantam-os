"""Dashboard sign-in without passwords.

A team member sends "dashboard" to the PA. The PA replies with a one-time link, valid for
10 minutes, which sets a signed session cookie for 12 hours. Only people on the team list can
get a link, so the dashboard has the same access as the chat. Needs DASHBOARD_SECRET (random,
typed into the server's secret file); without it the dashboard stays closed.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from collections.abc import Callable
from typing import Any

LINK_TTL = timedelta(minutes=10)
SESSION_TTL = timedelta(hours=12)
COOKIE = "aos_session"


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class DashboardAuth:
    secret: str | None
    clock: Callable[[], datetime] = _now
    _links: dict[str, tuple[str, datetime]] = field(default_factory=dict)
    # app.identity.service.Identity once the app is built: sessions then live server-side (revocable,
    # listed, audited) and the cookie carries only a signed random session id ("v2|<sid>|<sig>").
    identity: Any = None

    @property
    def enabled(self) -> bool:
        return bool(self.secret)

    def issue_link_token(self, person: str) -> str | None:
        if not self.enabled:
            return None
        t = secrets.token_urlsafe(24)
        self._links[t] = (person, self.clock() + LINK_TTL)
        return t

    def redeem(self, token: str) -> str | None:
        """One-time: the token is removed whether or not it is still valid."""
        item = self._links.pop(token, None)
        if item is None or self.clock() > item[1]:
            return None
        return self.make_session(item[0])

    def _sign(self, msg: str) -> str:
        return hmac.new((self.secret or "").encode(), msg.encode(), hashlib.sha256).hexdigest()

    def make_session(self, person: str, method: str = "link", ip: str = "", agent: str = "") -> str:
        if self.identity is not None:
            self.identity.ensure_account(person)
            return self.cookie_for(self.identity.new_session(person, method, ip=ip, agent=agent))
        exp = int((self.clock() + SESSION_TTL).timestamp())
        msg = f"{person}|{exp}"
        return f"{msg}|{self._sign(msg)}"

    def cookie_for(self, sid: str) -> str:
        return f"v2|{sid}|{self._sign('v2|' + sid)}"

    def sid_from(self, cookie: str | None) -> str | None:
        if not self.enabled or not cookie or not cookie.startswith("v2|") or cookie.count("|") != 2:
            return None
        _, sid, sig = cookie.split("|")
        return sid if hmac.compare_digest(sig, self._sign("v2|" + sid)) else None

    def person_from_session(self, cookie: str | None) -> str | None:
        if not self.enabled or not cookie or cookie.count("|") != 2:
            return None
        if self.identity is not None or cookie.startswith("v2|"):
            sid = self.sid_from(cookie)
            s = self.identity.session(sid) if sid and self.identity is not None else None
            return s["account_id"] if s else None
        person, exp, sig = cookie.split("|")
        if not hmac.compare_digest(sig, self._sign(f"{person}|{exp}")):
            return None
        try:
            if self.clock().timestamp() > int(exp):
                return None
        except ValueError:
            return None
        return person


def csrf_token(auth: DashboardAuth, cookie: str | None) -> str:
    """A per-session token every dashboard form must send back (blocks cross-site form posts)."""
    if not auth.enabled or not cookie:
        return ""
    return hmac.new((auth.secret or "").encode(), f"csrf|{cookie}".encode(), hashlib.sha256).hexdigest()[:32]


# The command center kit's names for the two checks above (app/api/command_center.py).
def verify_session(cookie: str | None, secret: str | None) -> str | None:
    return DashboardAuth(secret).person_from_session(cookie)


def csrf_for(cookie: str | None, secret: str | None) -> str:
    return csrf_token(DashboardAuth(secret), cookie)
