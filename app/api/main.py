"""The web server: health check and the Telegram and WhatsApp webhooks.

Secrets come from the environment (the server's secret file), never from code:
  TELEGRAM_WEBHOOK_SECRET   the secret_token registered with setWebhook
  WHATSAPP_VERIFY_TOKEN     the token typed into Meta's webhook settings
  WHATSAPP_APP_SECRET       the Meta app secret, used to check X-Hub-Signature-256
  TEAM_IDS                  comma list of channel:id=person, e.g. "telegram:123=founder"
  DASHBOARD_SECRET          random string that signs dashboard sessions (dashboard closed without it)
  PUBLIC_BASE_URL           e.g. https://os.<domain>; used in dashboard sign-in links
  LANE_TOKEN                random string shared with the founder's Claude lane connector

Run locally:  .venv/Scripts/python -m uvicorn app.api.main:app --port 8000
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs
from datetime import datetime, timezone
from dataclasses import dataclass, field

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse

from app.channels import telegram, whatsapp
from app.channels.model import Outbox
from app.config import settings
from app.dashboard import views
from app.dashboard.auth import COOKIE, SESSION_TTL, DashboardAuth, csrf_token
from app.pa.dispatcher import Dispatcher


def parse_team(raw: str | None) -> dict[str, str]:
    team: dict[str, str] = {}
    for item in (raw or "").split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            team[k.strip()] = v.strip()
    return team


@dataclass
class Secrets:
    telegram_secret: str | None = None
    whatsapp_verify_token: str | None = None
    whatsapp_app_secret: str | None = None

    @classmethod
    def from_env(cls) -> Secrets:
        return cls(os.environ.get("TELEGRAM_WEBHOOK_SECRET"),
                   os.environ.get("WHATSAPP_VERIFY_TOKEN"),
                   os.environ.get("WHATSAPP_APP_SECRET"))


@dataclass
class AppState:
    secrets: Secrets
    dispatcher: Dispatcher
    outbox: Outbox = field(default_factory=Outbox)
    auth: DashboardAuth = field(default_factory=lambda: DashboardAuth(os.environ.get("DASHBOARD_SECRET")))
    base_url: str | None = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL"))
    router: object | None = None
    kill_switches: set[str] = field(default_factory=set)
    org: object | None = None                  # app.wiring.Org when built from the environment
    # Every change to the organisation runs on this one worker thread, in order: messages, scheduled jobs,
    # dashboard actions and lane results never interleave, and long jobs never freeze the web server.
    worker: ThreadPoolExecutor = field(default_factory=lambda: ThreadPoolExecutor(max_workers=1,
                                                                                  thread_name_prefix="aos"))

    async def run(self, fn, *args):
        """From async code: run on the worker thread without blocking the event loop."""
        return await asyncio.wrap_future(self.worker.submit(fn, *args))

    def run_sync(self, fn, *args):
        """From a plain thread (sync endpoints, the Telegram poller): run on the worker thread and wait."""
        return self.worker.submit(fn, *args).result()

    def deliver(self) -> None:
        if self.org is not None:
            self.org.deliver()

    def process(self, msg) -> None:
        """One inbound chat message: PA reply, then send everything waiting."""
        before = len(self.outbox.messages)
        reply = self.dispatcher.handle(msg)
        if reply:
            m = self.outbox.send(msg.channel, msg.sender, reply)
            # The direct reply goes first, then any cards it caused ("Confirmed...", then the draft).
            self.outbox.messages.remove(m)
            self.outbox.messages.insert(before, m)
        self.deliver()

    def __post_init__(self) -> None:
        if self.dispatcher.dashboard_link is None:
            self.dispatcher.dashboard_link = self.dashboard_link

    def dashboard_link(self, person: str) -> str | None:
        if not self.base_url:
            return None
        t = self.auth.issue_link_token(person)
        return f"{self.base_url.rstrip('/')}/dashboard/login?t={t}" if t else None


def create_app(state: AppState | None = None) -> FastAPI:
    if state is None:
        from app.wiring import build_org
        org = build_org(settings)
        state = AppState(Secrets.from_env(), org.dispatcher, outbox=org.outbox, router=org.router,
                         kill_switches=settings.kill_switches, org=org)
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = []
        org = state.org
        if org is not None and os.environ.get("AOS_SCHEDULER", "1") == "1":
            async def loop() -> None:
                while True:
                    try:
                        await state.run(org.scheduler.tick, datetime.now(timezone.utc))
                    except Exception as exc:  # never let one bad tick stop the scheduler
                        org.scheduler.errors.append(f"tick: {type(exc).__name__}: {exc}")
                    await asyncio.sleep(60)
            tasks.append(asyncio.create_task(loop()))
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if org is not None and token and os.environ.get("TELEGRAM_MODE") == "polling":
            from app.channels.telegram_poll import TelegramPoller
            poller = TelegramPoller(token, lambda m: state.run_sync(state.process, m))

            async def poll() -> None:
                await asyncio.to_thread(poller.start)
                while True:
                    n = await asyncio.to_thread(poller.poll_once)
                    if n == 0 and poller.errors:
                        await asyncio.sleep(5)
            tasks.append(asyncio.create_task(poll()))
        yield
        for t in tasks:
            t.cancel()
        if org is not None:                     # finish in-flight work, then save everything
            try:
                await state.run(org.save_state)
            except Exception as exc:  # shutting down: record, don't raise
                org.scheduler.errors.append(f"shutdown save: {type(exc).__name__}")
        state.worker.shutdown(wait=True)

    app = FastAPI(title=f"{settings.org_name} OS", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.aos = state

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/webhooks/telegram")
    async def telegram_hook(request: Request) -> dict:
        if not telegram.verify_secret(request.headers.get(telegram.SECRET_HEADER),
                                      state.secrets.telegram_secret):
            raise HTTPException(status_code=403)
        msg = telegram.parse_update(await request.json())
        if msg is not None:
            await state.run(state.process, msg)
        return {"ok": True}

    @app.get("/webhooks/whatsapp")
    def whatsapp_verify(mode: str | None = Query(None, alias="hub.mode"),
                        token: str | None = Query(None, alias="hub.verify_token"),
                        challenge: str = Query("", alias="hub.challenge")) -> PlainTextResponse:
        if not whatsapp.verify_subscription(mode, token, state.secrets.whatsapp_verify_token):
            raise HTTPException(status_code=403)
        return PlainTextResponse(challenge)

    @app.post("/webhooks/whatsapp")
    async def whatsapp_hook(request: Request) -> dict:
        raw = await request.body()       # signature is over the exact bytes received
        if not whatsapp.verify_signature(raw, request.headers.get(whatsapp.SIGNATURE_HEADER),
                                         state.secrets.whatsapp_app_secret):
            raise HTTPException(status_code=403)
        try:
            payload = json.loads(raw)
        except ValueError:
            raise HTTPException(status_code=400) from None
        for msg in whatsapp.parse_payload(payload):
            await state.run(state.process, msg)
        return {"ok": True}      # Meta retries on non-200, so always ack once verified

    # -- Claude lane (pulled by the founder's Claude Code via tools/claude_lane_mcp.py) --------
    def lane_auth(request: Request):
        expected = os.environ.get("LANE_TOKEN")
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if state.org is None or not expected or not given or not hmac.compare_digest(given, expected):
            raise HTTPException(status_code=403)
        return state.org

    @app.post("/lane/next")
    async def lane_next(request: Request) -> dict:
        org = lane_auth(request)

        def claim():
            job = org.lane.claim_next()
            org.save_state()
            return job
        job = await state.run(claim)
        if job is None:
            return {"job": None}
        return {"job": {"id": job.id, "kind": job.kind, "instructions": job.instructions,
                        "context": job.context}}

    @app.post("/lane/{job_id}/result")
    async def lane_result(job_id: str, request: Request) -> dict:
        org = lane_auth(request)
        body = await request.json()
        result = str(body.get("result", ""))[:20000]
        if not result.strip():
            raise HTTPException(status_code=400, detail="empty result")

        def complete():
            org.lane.complete(job_id, result)
            org.deliver()
        try:
            await state.run(complete)
        except Exception as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return {"ok": True}

    # -- dashboard ----------------------------------------------------------
    def signed_in(request: Request) -> str:
        person = state.auth.person_from_session(request.cookies.get(COOKIE))
        if person is None:
            raise HTTPException(status_code=401, detail="Send 'dashboard' to the PA for a sign-in link.")
        return person

    @app.get("/dashboard/login")
    def dashboard_login(t: str = "") -> RedirectResponse:
        session = state.auth.redeem(t)
        if session is None:
            raise HTTPException(status_code=401, detail="Link expired or already used.")
        r = RedirectResponse("/dashboard", status_code=303)
        r.set_cookie(COOKIE, session, max_age=int(SESSION_TTL.total_seconds()), httponly=True,
                     secure=bool(state.base_url and state.base_url.startswith("https")), samesite="lax")
        return r

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        snap = state.run_sync(views.snapshot, state, signed_in(request))      # a consistent picture
        csrf = csrf_token(state.auth, request.cookies.get(COOKIE))
        return HTMLResponse(views.render(snap, settings.org_name, settings.pa_name, csrf),
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                     "Content-Security-Policy": "default-src 'self'; img-src 'self'; "
                                                                "style-src 'unsafe-inline'; "
                                                                "script-src 'unsafe-inline'; frame-ancestors 'none'"})

    async def form_action(request: Request) -> tuple[str, dict[str, str]]:
        person = signed_in(request)
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace")).items()}
        expected = csrf_token(state.auth, request.cookies.get(COOKIE))
        if not expected or not hmac.compare_digest(form.get("csrf", ""), expected):
            raise HTTPException(status_code=403, detail="Form expired. Reload the dashboard.")
        return person, form

    def back() -> RedirectResponse:
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/dashboard/jobs/{job_id}/{verb}")
    async def job_action(job_id: str, verb: str, request: Request) -> RedirectResponse:
        person, form = await form_action(request)
        org = state.org
        if org is None or org.handoffs is None or verb not in ("claim", "done", "cant"):
            raise HTTPException(status_code=404)

        def act():
            org.handoffs.handle_button(person, f"h{verb}:{job_id}")
            if verb == "cant":
                org.handoffs.handle_note(person, (form.get("note") or "no reason given")[:300])
            state.deliver()
        await state.run(act)
        return back()

    @app.post("/dashboard/approvals/{request_id}/{verb}")
    async def approval_action(request_id: str, verb: str, request: Request) -> RedirectResponse:
        person, _ = await form_action(request)
        if state.dispatcher.desk is None or verb not in ("approve", "reject"):
            raise HTTPException(status_code=404)

        def act():
            state.dispatcher.desk.handle_button(person, f"{verb}:{request_id}")
            state.deliver()
        await state.run(act)
        return back()

    @app.get("/dashboard/media/{asset_id}")
    def dashboard_media(asset_id: str, request: Request) -> FileResponse:
        person = signed_in(request)
        org = state.org
        media = getattr(org, "media", None) if org is not None else None
        asset = media.assets.get(asset_id) if media is not None else None
        if asset is None or not asset.postable_path or not org.access.can(person, "posts.view"):
            raise HTTPException(status_code=404)
        return FileResponse(asset.postable_path, media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/m/{asset_id}")
    def public_media(asset_id: str, e: int = 0, s: str = "") -> FileResponse:
        """Short-lived signed links for Instagram to fetch images of approved posts (face-safe copies only)."""
        from app.departments.publisher import check_media_sig
        org = state.org
        media = getattr(org, "media", None) if org is not None else None
        asset = media.assets.get(asset_id) if media is not None else None
        approved = org is not None and any(r.status.value == "approved" and asset_id in r.media
                                           for r in org.desk.requests.values())
        if (asset is None or not asset.postable_path or not approved
                or not check_media_sig(getattr(org, "media_link_secret", ""), asset_id, e, s)):
            raise HTTPException(status_code=404)
        kind = "video/mp4" if str(asset.postable_path).endswith(".mp4") else "image/jpeg"
        return FileResponse(asset.postable_path, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.get("/dashboard/export/{what}.csv")
    def export_csv(what: str, request: Request) -> PlainTextResponse:
        """Leads or opportunities as a spreadsheet file, for people with the right role."""
        import csv
        import io
        person = signed_in(request)
        org = state.org
        if org is None:
            raise HTTPException(status_code=404)

        def build() -> str:
            buf = io.StringIO()
            w = csv.writer(buf)
            if what == "leads" and org.access.can(person, "leads.view"):
                w.writerow(["organisation", "contact", "email", "kind", "stage", "why they fit", "next action",
                            "owner", "source"])
                for ld in org.outreach.leads.values():
                    w.writerow([ld.org, ld.contact_name, ld.email, ld.kind, ld.stage.value, ld.why_fit,
                                ld.next_on or "", ld.owner or "", ld.source])
            elif what == "opportunities" and org.access.can(person, "opportunities.view"):
                w.writerow(["name", "kind", "deadline", "status", "eligibility", "why", "link"])
                for o in org.opportunities.items.values():
                    w.writerow([o.name, o.kind, o.deadline or "", o.status.value, o.eligibility, o.why, o.url])
            else:
                return ""
            return buf.getvalue()
        text = state.run_sync(build)
        if not text:
            raise HTTPException(status_code=404)
        return PlainTextResponse(text, media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="anantam-{what}.csv"', "Cache-Control": "no-store"})

    @app.get("/dashboard/summary.json")
    def dashboard_json(request: Request) -> dict:
        return state.run_sync(views.snapshot, state, signed_in(request)).__dict__

    return app


app = create_app()
