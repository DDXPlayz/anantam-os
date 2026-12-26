"""The daily token check (app/departments/tokens.py): Instagram, the Facebook Page, WhatsApp and YouTube.

Tokens come from the environment. A refreshed Instagram-login token is saved in the app's database (journal record
"tokens") and preferred over the environment's, but only while the environment still holds the token it was
refreshed from: a new token put in the secret file always wins.
"""
from __future__ import annotations

import os
from datetime import datetime, time
from types import SimpleNamespace

from app.departments.tokens import (DAY, REFRESH_WITHIN_DAYS, WARN_WITHIN_DAYS, TokenCheckError, TokenState,
                                    debug_token, fingerprint, instagram_login_valid, now_ts, refresh_instagram_login)
from app.workflows.scheduler import Job

FIX = {
    "Instagram": "make a new long-lived Instagram token in the Meta app and put it in IG_ACCESS_TOKEN",
    "the Facebook Page": "make a new Page access token in the Meta app and put it in FB_PAGE_TOKEN",
    "WhatsApp": "make a new token (a System User token does not expire) and put it in WHATSAPP_TOKEN",
}


def attach_tokens(org, env: dict[str, str], clock=now_ts) -> None:
    saved: dict[str, dict] = {}
    if org.journal is not None:
        for d in org.journal.records("tokens"):
            saved.update(d.get("items", {}))
    org.token_states = saved
    org.savers.append(lambda journal: journal.put_record("tokens", "state", {"items": saved}))
    keeper = SimpleNamespace(errors=[])    # checks that could not be made (network): surfaced by the ops check
    org.tokens = keeper

    ig = getattr(getattr(org, "publisher", None), "instagram", None)
    env_ig = env.get("IG_ACCESS_TOKEN") or ""
    rec = saved.get("instagram")
    if ig is not None and rec and rec.get("token") and rec.get("from") == fingerprint(env_ig):
        ig.token = rec["token"]            # refreshed earlier, from the same token the secret file still holds

    version = env.get("IG_GRAPH_VERSION") or os.environ.get("IG_GRAPH_VERSION", "v23.0")
    app_id = env.get("META_APP_ID") or ""
    app_secret = env.get("META_APP_SECRET") or env.get("WHATSAPP_APP_SECRET") or ""
    app_token = f"{app_id}|{app_secret}" if app_id and app_secret else None

    def check_facebook_issued(name: str, http, token: str) -> TokenState:
        st = debug_token(http, version, token, app_token)
        st.name = name
        return st

    def check_instagram_login(ig, now: float) -> TokenState:
        rec = saved.setdefault("instagram", {"from": fingerprint(env_ig)})
        if rec.get("from") != fingerprint(env_ig):                     # a new token in the secret file
            rec.clear()
            rec["from"] = fingerprint(env_ig)
        expires = rec.get("expires_at")
        left = (expires - now) / DAY if expires else None
        if left is None or left < REFRESH_WITHIN_DAYS:
            try:
                new, until = refresh_instagram_login(ig.http, ig.token, now)
            except TokenCheckError as exc:
                rec["last_refresh_error"] = str(exc)[:120]
            else:
                ig.token = new
                rec.update(token=new, expires_at=until, refreshed_at=int(now))
                rec.pop("last_refresh_error", None)
                return TokenState("Instagram", True, until, refreshed=True)
        st = instagram_login_valid(ig.http, version, ig.token)
        st.name, st.expires_at = "Instagram", rec.get("expires_at")
        return st

    def check(now_dt: datetime | None = None) -> list[str]:
        """Returns the alerts sent (plain words, no tokens)."""
        now = clock()
        states: list[TokenState] = []
        todo = []
        ig = getattr(getattr(org, "publisher", None), "instagram", None)
        if ig is not None and ig.configured:
            todo.append(("Instagram", lambda: check_instagram_login(ig, now) if ig.login != "facebook"
                         else check_facebook_issued("Instagram", ig.http, ig.token)))
        fb = getattr(getattr(org, "publisher", None), "facebook", None)
        if fb is not None and fb.configured:
            todo.append(("the Facebook Page", lambda: check_facebook_issued("the Facebook Page", fb.http, fb.token)))
        wa = org.senders.get("whatsapp")
        if wa is not None and getattr(wa, "token", None):
            todo.append(("WhatsApp", lambda: check_facebook_issued("WhatsApp", wa.http, wa.token)))
        for name, run in todo:
            try:
                states.append(run())
            except TokenCheckError as exc:
                keeper.errors.append(f"Couldn't check the {name} token today ({exc}); I'll try again tomorrow.")
        alerts = [a for a in (alert_for(st, now, ig) for st in states) if a]
        yt = getattr(getattr(org, "publisher", None), "youtube", None)
        if yt is not None and yt.configured:
            from app.departments.platforms import PlatformError
            try:
                yt.check_token()
            except PlatformError as exc:
                if exc.token_rejected:
                    alerts.append(str(exc).removeprefix("youtube: ") + " Until then, reels don't go to YouTube.")
                else:
                    keeper.errors.append(f"Couldn't check the YouTube token today ({exc}).")
        if any(st.refreshed for st in states):
            org.save_state()                                            # the new token survives a restart
        for a in alerts:
            org.tell_founders("System note: " + a)
        if alerts:
            org.deliver()
        return alerts

    def alert_for(st: TokenState, now: float, ig) -> str | None:
        fix = FIX.get(st.name, "renew it")
        if not st.valid:
            why = f" ({st.why})" if st.why else ""
            return (f"The {st.name} access token has expired or is no longer valid{why}, so automatic posting and "
                    f"messages there stop. To fix it: {fix}.")
        left = st.days_left(now)
        if left is not None and left < WARN_WITHIN_DAYS:
            days = max(0, int(left))
            renew = " I tried to renew it and couldn't." if st.name == "Instagram" and ig is not None \
                and ig.login != "facebook" else ""
            return (f"The {st.name} access token runs out in {days} day{'s' if days != 1 else ''}.{renew} "
                    f"To keep posting: {fix}.")
        return None

    org.check_tokens = check
    org.scheduler.add(Job("token_check", time(9, 7), lambda now: check(now)))
