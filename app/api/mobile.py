"""A.R.T.H.U.R. Mobile: the phone design, served by the app as an installable web app (ADR-0011).

The page (app/dashboard/arthur-mobile.html) is the uploaded phone design kept as designed, with its sample data
replaced by the same live feed as the command center (/api/v1/live, ADR-0009) and its talk box wired to
/dashboard/talk. Its scripts and fonts come from /api/v1/ui/vendor/, so nothing loads from outside sites.

  GET /mobile                              short address, redirects to the app
  GET /api/v1/mobile/                      the app for a signed-in person; a sign-in page otherwise
  GET /api/v1/mobile/manifest.webmanifest  what a phone needs to install it (public: holds no data)
  GET /api/v1/mobile/sw.js                 service worker: an offline notice only, it never stores data
  GET /api/v1/mobile/offline.html, icon-*.png
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app.api.command_center import PAGE_CSP
from app.dashboard.auth import COOKIE

HERE = Path(__file__).resolve().parent.parent / "dashboard"
PAGE = HERE / "arthur-mobile.html"
ASSETS = HERE / "mobile"
ICONS = {"icon-192.png", "icon-512.png", "icon-maskable-512.png"}
BASE = "/api/v1/mobile/"
PAGE_HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Content-Security-Policy": PAGE_CSP}

MANIFEST = {
    "name": "A.R.T.H.U.R. Mobile",
    "short_name": "ARTHUR",
    "description": "Talk to Arthur, approve posts and follow the work from your phone.",
    "id": BASE,
    "start_url": BASE,
    "scope": BASE,
    "display": "standalone",
    "orientation": "portrait",
    "background_color": "#030306",
    "theme_color": "#030306",
    "icons": [
        {"src": BASE + "icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": BASE + "icon-512.png", "sizes": "512x512", "type": "image/png"},
        {"src": BASE + "icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}

# Network first, always. Only the offline notice and the icons are kept on the phone: approvals, drafts and anything
# about participants are never cached, so nothing stays on the device after signing out.
SERVICE_WORKER = """'use strict';
const KEEP = 'arthur-mobile-v1';
const OFFLINE = '/api/v1/mobile/offline.html';
self.addEventListener('install', e => {
  e.waitUntil(caches.open(KEEP).then(c => c.addAll([OFFLINE, '/api/v1/mobile/icon-192.png']))
    .then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== KEEP).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate') return;
  e.respondWith(fetch(e.request).catch(() => caches.match(OFFLINE)));
});
"""

SHELL = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
<title>A.R.T.H.U.R. Mobile</title>
<link rel="manifest" href="/api/v1/mobile/manifest.webmanifest" /><meta name="theme-color" content="#030306" />
<link rel="icon" href="/api/v1/mobile/icon-192.png" /><link rel="apple-touch-icon" href="/api/v1/mobile/icon-192.png" />
<style>
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#030306;color:#F2F4F8;
    font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;padding:24px;box-sizing:border-box}
  main{max-width:380px;width:100%;border:1px solid rgba(255,42,71,.3);border-radius:18px;padding:22px;
    background:linear-gradient(180deg,rgba(14,15,22,.9),rgba(7,8,13,.95))}
  h1{font-size:15px;letter-spacing:.22em;margin:0 0 6px}
  p{font-size:14px;line-height:1.5;color:#C8CEE0}
  input{width:100%;box-sizing:border-box;height:44px;border-radius:12px;border:1px solid rgba(255,255,255,.15);
    background:#000;color:#fff;padding:0 12px;font-size:14px}
  button{margin-top:10px;width:100%;height:44px;border:0;border-radius:12px;background:#E11D38;color:#fff;
    font-weight:700;letter-spacing:.14em}
  .dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#FF2A47;
    box-shadow:0 0 10px #FF2A47;margin-right:8px}
</style></head>
<body><main>
<h1><span class="dot"></span>A.R.T.H.U.R.</h1>
__BODY__
</main>
__SCRIPT__
</body></html>"""

SIGN_IN_BODY = """<p>Send <b>dashboard</b> to Arthur on Telegram or WhatsApp. Open the link on this phone, or paste it
here (an installed app on an iPhone needs the paste).</p>
<form id="f"><input id="link" type="url" placeholder="Paste your sign-in link" autocomplete="off" required />
<button type="submit">SIGN IN</button></form><p id="err" style="color:#FF6B81"></p>"""

SIGN_IN_SCRIPT = """<script>
document.getElementById('f').addEventListener('submit', function (e) {
  e.preventDefault();
  var t = '';
  try {
    t = new URL(document.getElementById('link').value.trim(), location.href).searchParams.get('t') || '';
  } catch (_) {}
  if (!t) {
    document.getElementById('err').textContent = 'That is not a sign-in link. Ask Arthur for a new one.';
    return;
  }
  location.href = '/dashboard/login?next=mobile&t=' + encodeURIComponent(t);
});
</script>"""

OFFLINE_BODY = """<p>No connection to Arthur right now. Nothing is kept on this phone, so the app needs the server.</p>
<button type="button" onclick="location.href='/api/v1/mobile/'">TRY AGAIN</button>"""


def _shell(body: str, script: str = "") -> str:
    return SHELL.replace("__BODY__", body).replace("__SCRIPT__", script)


def build_mobile_router(state) -> APIRouter:
    router = APIRouter(tags=["mobile"])

    @router.get("/mobile", include_in_schema=False)
    @router.get("/api/v1/mobile", include_in_schema=False)
    def short() -> RedirectResponse:
        return RedirectResponse(BASE, status_code=307)

    @router.get(BASE, response_class=HTMLResponse)
    def page(request: Request) -> HTMLResponse:
        if state.auth.person_from_session(request.cookies.get(COOKIE)) is None:
            return HTMLResponse(_shell(SIGN_IN_BODY, SIGN_IN_SCRIPT), status_code=401, headers=PAGE_HEADERS)
        return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers=PAGE_HEADERS)

    @router.get(BASE + "offline.html", response_class=HTMLResponse)
    def offline() -> HTMLResponse:
        return HTMLResponse(_shell(OFFLINE_BODY), headers={"Content-Security-Policy": PAGE_CSP})

    @router.get(BASE + "manifest.webmanifest")
    def manifest() -> JSONResponse:
        return JSONResponse(MANIFEST, media_type="application/manifest+json",
                            headers={"Cache-Control": "public, max-age=3600"})

    @router.get(BASE + "sw.js")
    def service_worker() -> Response:
        return Response(SERVICE_WORKER, media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": BASE})

    @router.get(BASE + "{name}")
    def icon(name: str) -> FileResponse:
        if name not in ICONS:
            raise HTTPException(status_code=404)
        return FileResponse(ASSETS / name, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    return router
