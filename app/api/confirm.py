"""The web side of "a face alone can't do that" (app/identity/assurance.py, ADR-0023).

Marks each request that would change something, or hand out people's details, when its session began with a face and
has had no passkey or password in the last 15 minutes. When the work then asks for more, nothing has been changed and
the answer is 428: the pages ask for the passkey or password and send the same request again.
"""
from __future__ import annotations

from http.cookies import CookieError, SimpleCookie
from typing import Any

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app.dashboard.auth import COOKIE
from app.identity.assurance import WORDS, NeedsConfirm, weak

READS = {"GET", "HEAD", "OPTIONS"}
PAGE = f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>Confirm</title>
<body style="font:16px/1.5 system-ui;max-width:34rem;margin:4rem auto;padding:0 1rem"><h1>Confirm it's you</h1>
<p>{WORDS} Nothing was changed.</p>
<p><a href="/login?next=/dashboard">Sign in with your passkey or password</a>, then try again.</p>"""


class FaceOnly:
    def __init__(self, app, state: Any) -> None:
        self.app, self.state = app, state

    def by_face_only(self, cookie_header: str) -> bool:
        try:
            jar = SimpleCookie(cookie_header)
        except CookieError:
            return True                                # can't tell: ask
        identity = getattr(self.state, "identity", None)
        sid = self.state.auth.sid_from(jar[COOKIE].value) if COOKIE in jar else None
        s = identity.session(sid) if identity is not None and sid else None
        return s is not None and s["method"] == "face" and not identity.is_strong(s)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or (scope["method"] in READS and not scope["path"].startswith("/dashboard/export/")):
            return await self.app(scope, receive, send)
        cookies = "; ".join(v.decode("latin-1") for k, v in scope["headers"] if k == b"cookie")
        face = COOKIE in cookies and await anyio.to_thread.run_sync(self.by_face_only, cookies)
        token = weak.set(face)
        try:
            await self.app(scope, receive, send)
        finally:
            weak.reset(token)


def add_confirmation(app: FastAPI, state: Any) -> None:
    app.add_middleware(FaceOnly, state=state)

    @app.exception_handler(NeedsConfirm)
    async def ask(request: Request, exc: NeedsConfirm) -> Response:
        if request.url.path.startswith("/dashboard/") and "text/html" in request.headers.get("accept", ""):
            return HTMLResponse(PAGE, status_code=428, headers={"Cache-Control": "no-store"})
        return JSONResponse({"detail": str(exc), "for": exc.what}, status_code=428)
