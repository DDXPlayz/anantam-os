"""Access tokens for Instagram, the Facebook Page, WhatsApp and YouTube: checked every day, refreshed where the platform
allows it, and the founder told in time when one has expired, is invalid or is about to run out.

- Facebook-issued tokens (Facebook Page, WhatsApp, Instagram with IG_LOGIN=facebook): Graph API debug_token says
  whether the token is valid and when it expires (0 = never). These can't be refreshed without a new login, so the
  founder is told when one is invalid or within 7 days of expiry.
- Instagram-login tokens (IG_LOGIN=instagram, graph.instagram.com): long-lived for 60 days and refreshable once
  at least a day old (GET graph.instagram.com/refresh_access_token). Refreshed when under 15 days remain, or when
  the expiry is unknown; the new token is saved in the app's database and used from then on.
- YouTube: a refresh token Google rejects (invalid_grant) is named as such.

Every call goes through the platform client's own httpx client, so tests fake them the same way. Tokens are never
put into a message or an error.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

DAY = 86400
REFRESH_WITHIN_DAYS = 15
WARN_WITHIN_DAYS = 7


class TokenCheckError(Exception):
    """The check itself could not be made (network, Meta's own fault): nothing is known about the token."""


@dataclass
class TokenState:
    name: str                       # "Instagram", "the Facebook Page", "WhatsApp", "YouTube"
    valid: bool
    expires_at: int | None = None   # unix seconds; 0 = never; None = unknown
    refreshed: bool = False
    why: str = ""                   # Meta's or Google's reason when it is not valid (never the token)

    def days_left(self, now: float) -> float | None:
        if not self.expires_at:
            return None
        return (self.expires_at - now) / DAY


def fingerprint(token: str | None) -> str:
    """Which token a saved one came from, without keeping the token itself in the clear twice."""
    return hashlib.sha256((token or "").encode()).hexdigest()[:16]


def _meta_error(r: httpx.Response) -> str:
    try:
        err = r.json().get("error") or {}
    except ValueError:
        return f"HTTP {r.status_code}"
    if isinstance(err, str):                       # Google's form: {"error": "invalid_grant"}
        return err
    code = err.get("code")
    kind = err.get("type") or ""
    return f"{kind} {code}".strip() or f"HTTP {r.status_code}"


def debug_token(http: httpx.Client, version: str, token: str, app_token: str | None = None) -> TokenState:
    """Graph API debug_token for a Facebook-issued token. With no app token, the token inspects itself."""
    try:
        r = http.get(f"https://graph.facebook.com/{version}/debug_token",
                     params={"input_token": token, "access_token": app_token or token})
    except httpx.HTTPError as exc:
        raise TokenCheckError(type(exc).__name__) from exc
    if r.status_code >= 500:
        raise TokenCheckError(f"HTTP {r.status_code}")
    if r.status_code != 200:                       # an expired or revoked token can't even ask about itself
        return TokenState("", False, why=_meta_error(r))
    try:
        data = r.json().get("data") or {}
    except ValueError as exc:
        raise TokenCheckError("unreadable answer") from exc
    if not data.get("is_valid"):
        err = data.get("error") or {}
        return TokenState("", False, data.get("expires_at"), why=str(err.get("code") or "not valid"))
    return TokenState("", True, int(data.get("expires_at") or 0))


def instagram_login_valid(http: httpx.Client, version: str, token: str) -> TokenState:
    """An Instagram-login token: valid if Instagram answers who it belongs to. The expiry isn't told here."""
    try:
        r = http.get(f"https://graph.instagram.com/{version}/me", params={"fields": "user_id", "access_token": token})
    except httpx.HTTPError as exc:
        raise TokenCheckError(type(exc).__name__) from exc
    if r.status_code >= 500:
        raise TokenCheckError(f"HTTP {r.status_code}")
    if r.status_code != 200:
        return TokenState("", False, why=_meta_error(r))
    return TokenState("", True)


def refresh_instagram_login(http: httpx.Client, token: str, now: float) -> tuple[str, int]:
    """A new long-lived Instagram-login token and its expiry (unix seconds). Raises TokenCheckError if refused."""
    try:
        r = http.get("https://graph.instagram.com/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": token})
    except httpx.HTTPError as exc:
        raise TokenCheckError(type(exc).__name__) from exc
    if r.status_code != 200:
        raise TokenCheckError(f"refresh refused: {_meta_error(r)}")
    try:
        body = r.json()
        return str(body["access_token"]), int(now + int(body.get("expires_in") or 60 * DAY))
    except (ValueError, KeyError, TypeError) as exc:
        raise TokenCheckError("refresh: unreadable answer") from exc


def now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()
