"""The web server: health check and the Telegram and WhatsApp webhooks.

Secrets come from the environment (the server's secret file), never from code:
  TELEGRAM_WEBHOOK_SECRET   the secret_token registered with setWebhook
  WHATSAPP_VERIFY_TOKEN     the token typed into Meta's webhook settings
  WHATSAPP_APP_SECRET       the Meta app secret, used to check X-Hub-Signature-256
  TEAM_IDS                  comma list of channel:id=person, e.g. "telegram:123=founder"
  DASHBOARD_SECRET          random string that signs dashboard sessions (dashboard closed without it)
  PUBLIC_BASE_URL           e.g. https://os.<domain>; used in dashboard sign-in links
  LANE_TOKEN                random string shared with the founder's Claude lane connector
  IDENTITY_KEY              optional: 32 random bytes, base64; encrypts face templates (else derived from
                            DASHBOARD_SECRET). Accounts live in IDENTITY_DB_PATH (default: identity.sqlite next
                            to AOS_DB_PATH). Sign-in page: /login (ADR-0012).
  FACE_MODEL_DIR            where `python -m app.identity.face_models` put the face models (default models/face)

Run locally:  .venv/Scripts/python -m uvicorn app.api.main:app --port 8000
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import Future
from urllib.parse import parse_qs
from datetime import datetime, timezone
from dataclasses import dataclass, field

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from app.api.health import Beat
from app.api.health import check as health_check
from app.channels import telegram, whatsapp
from app.channels.model import Outbox
from app.config import settings
from app.core.floor import Floor
from app.dashboard import views
from app.dashboard.auth import COOKIE, SESSION_TTL, DashboardAuth, csrf_token
from app.dashboard.talk import MAX_AUDIO, PAGES_PER_MINUTE, TEXT_PER_MINUTE, VOICE_PER_MINUTE, Talk
from app.identity.assurance import NeedsConfirm, need_strong
from app.media.pages import MAX_BYTES as MAX_PAGE_FILE
from app.pa.dispatcher import Dispatcher
from app.pa.screen_chat import recorded
from app.voice.stt import hear as hear_recording

log = logging.getLogger(__name__)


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
    recent: deque = field(default_factory=lambda: deque(maxlen=1000))      # messages already handled
    org: object | None = None                  # app.wiring.Org when built from the environment
    identity: object | None = None             # app.identity.service.Identity (accounts and sign-in, ADR-0012)
    face_engine: object | None = None          # tests and previews swap the face engine; None = OpenCV
    # Every change to the organisation runs here, one at a time: messages, scheduled jobs, dashboard actions and lane
    # results never change the records together. While one waits for an AI, the next goes on (app/core/floor.py).
    worker: Floor = field(default_factory=Floor)
    beat: Beat = field(default_factory=Beat)    # when the scheduler loop last came round, for /health

    async def run(self, fn, *args):
        """From async code: run it when it has the floor, without blocking the event loop."""
        return await asyncio.wrap_future(self.worker.submit(fn, *args))

    async def run_for(self, who: str, fn, *args):
        """The same, after anything this person asked before: one person's messages keep their order."""
        return await asyncio.wrap_future(self.worker.submit_for(who, fn, *args))

    def run_sync(self, fn, *args):
        """From a plain thread (sync endpoints): run it when it has the floor, and wait."""
        return self.worker.submit(fn, *args).result()

    def take(self, msg) -> Future:
        """One inbound chat message, after the ones the same person sent before it."""
        chat = self.dispatcher.key(msg)
        return self.worker.submit_for(self.dispatcher.team.get(chat, chat), self.process, msg)

    # -- the names the command center kit's router uses (app/api/command_center.py) --------------------------
    @property
    def dashboard_secret(self) -> str | None:
        return self.auth.secret

    @property
    def executor(self) -> Floor:
        return self.worker

    @property
    def access(self):
        if self.org is not None:
            return self.org.access
        return self.dispatcher.desk.access if self.dispatcher.desk is not None else None

    @property
    def approvals(self):
        return self.dispatcher.desk

    @property
    def paused(self) -> bool:
        gate = getattr(self.org, "gate", None) if self.org is not None else None
        return bool(gate.kill_switches if gate is not None else self.kill_switches)

    def deliver(self) -> None:
        if self.org is not None:
            self.org.deliver()

    def answer(self, msg) -> str | None:
        """The dispatcher's reply. A fault in our own code is recorded and said plainly: silence would look like
        the message never arrived, and an error page would make Telegram and WhatsApp send it again and again."""
        try:
            return self.dispatcher.handle(msg)
        except NeedsConfirm:                      # nothing was done: the page asks for a passkey and sends it again
            raise
        except Exception as exc:
            if self.org is None:
                raise
            self.org.scheduler.errors.append(f"message: {type(exc).__name__}: {exc}"[:300])
            if self.dispatcher.team.get(self.dispatcher.key(msg)) is None:
                return None
            return ("Something went wrong on my side while handling that, so treat it as not done. It's in my own "
                    "error list ('health'). Please try once more, or say it another way.")

    @contextlib.contextmanager
    def in_turn(self, channel: str, to: str):
        """While an answer is worked out, what it writes to that chat waits, so the answer comes first."""
        self.outbox.talking[channel, to] = threading.get_ident()
        try:
            yield
        finally:
            self.outbox.talking.pop((channel, to), None)

    def process(self, msg) -> None:
        """One inbound chat message: PA reply, then send everything waiting."""
        if msg.message_id:                    # Telegram and WhatsApp send a message again when an answer was slow
            seen = (msg.channel, msg.sender, msg.message_id, msg.edited, msg.button_reply)
            if seen in self.recent:
                return
            self.recent.append(seen)
        sender = getattr(self.org, "senders", {}).get(msg.channel) if self.org is not None else None
        if msg.button_reply and hasattr(sender, "ack_button"):
            sender.ack_button(msg.message_id)
        out, before = self.outbox, {id(m) for m in self.outbox.messages}
        with self.in_turn(msg.channel, msg.sender):
            reply = self.answer(msg)
        if reply:
            # The direct reply goes first, then any cards it caused ("Confirmed...", then the draft).
            first = next((m for m in out.messages if id(m) not in before and m.by == threading.get_ident()), None)
            m = out.send(msg.channel, msg.sender, reply)
            if first is not None:
                out.messages.remove(m)
                out.messages.insert(next(i for i, x in enumerate(out.messages) if x is first), m)
        self.deliver()

    def __post_init__(self) -> None:
        if self.dispatcher.dashboard_link is None:
            self.dispatcher.dashboard_link = self.dashboard_link

    def dashboard_link(self, person: str) -> str | None:
        if not self.base_url:
            return None
        need_strong("a sign-in link")             # a link starts a session of its own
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
                state.beat.start()
                while True:
                    try:
                        await state.run_for("(scheduler)", org.scheduler.tick, datetime.now(timezone.utc))
                    except Exception as exc:  # never let one bad tick stop the scheduler
                        org.scheduler.errors.append(f"tick: {type(exc).__name__}: {exc}")
                    state.beat.tick()       # a tick that never returns leaves this stale, and /health says so
                    await asyncio.sleep(60)
            tasks.append(asyncio.create_task(loop()))
        worker = getattr(org, "lane_worker", None) if org is not None else None
        if worker is not None and worker.enabled:
            async def lane_loop() -> None:
                # Claim and finish on the organisation's thread; the slow AI call runs off it. Several loops run
                # (CLAUDE_LANE_CONCURRENCY); the worker never hands two of them jobs of the same kind.
                while True:
                    try:
                        job = await state.run(worker.claim)
                        if job is None:
                            await asyncio.sleep(worker.idle_seconds)
                            continue
                        t0 = time.monotonic()
                        text, by = await asyncio.to_thread(worker.work, job)
                        await state.run(worker.finish, job, text, by, time.monotonic() - t0)
                    except Exception as exc:  # never let one bad job stop the worker
                        org.scheduler.errors.append(f"lane worker: {type(exc).__name__}: {exc}")
                        await asyncio.sleep(60)
            tasks += [asyncio.create_task(lane_loop()) for _ in range(worker.concurrency)]
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if org is not None and token and os.environ.get("TELEGRAM_MODE") == "polling":
            from app.channels.telegram_poll import TelegramPoller
            poller = TelegramPoller(token, state.take, take_over=os.environ.get("TELEGRAM_TAKE_OVER") == "1")

            async def poll() -> None:
                started = False
                while True:
                    try:
                        if not started:
                            started = await asyncio.to_thread(poller.start)
                        if started:
                            await asyncio.to_thread(poller.poll_once)
                        while poller.handler_errors:
                            org.scheduler.errors.append(poller.handler_errors.pop(0))
                    except Exception as exc:  # never let one bad answer make A.R.T.H.U.R. deaf until a restart
                        poller.errors += 1
                        org.scheduler.errors.append(f"telegram: {type(exc).__name__}: {exc}"[:300])
                    if poller.stopped:          # another copy has the bot: say so loudly, and stop for good
                        log.error("%s", poller.stopped)
                        org.scheduler.errors.append(poller.stopped[:300])
                        return
                    if poller.pause_seconds:
                        await asyncio.sleep(poller.pause_seconds)
            tasks.append(asyncio.create_task(poll()))
        studio = getattr(org, "studio", None) if org is not None else None
        if studio is not None:
            studio.start()                      # its own threads: photos and pictures never hold up the organisation
        yield
        if studio is not None:
            await asyncio.to_thread(studio.stop)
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

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        """First launch: the address alone opens the command center (it sends you to sign in first)."""
        return RedirectResponse("/api/v1/ui", status_code=307)

    @app.get("/health")
    def health() -> JSONResponse:
        """Public and quick: the database opens and the scheduler is ticking, else 503 with the reason."""
        code, body = health_check(state.beat)
        return JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store"})

    @app.post("/webhooks/telegram")
    async def telegram_hook(request: Request) -> dict:
        if not telegram.verify_secret(request.headers.get(telegram.SECRET_HEADER),
                                      state.secrets.telegram_secret):
            raise HTTPException(status_code=403)
        msg = telegram.parse_update(await request.json())
        if msg is not None:
            await asyncio.wrap_future(state.take(msg))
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
        await asyncio.gather(*(asyncio.wrap_future(state.take(msg)) for msg in whatsapp.parse_payload(payload)))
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
    def dashboard_login(t: str = "", next: str = "") -> RedirectResponse:
        session = state.auth.redeem(t)
        if session is None:
            raise HTTPException(status_code=401, detail="Link expired or already used.")
        # Only known pages, never a link from the request: the phone app asks to come back to itself.
        r = RedirectResponse("/api/v1/mobile/" if next == "mobile" else "/dashboard", status_code=303)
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
        if state.dispatcher.desk is None or verb not in ("approve", "facesok", "reject"):
            raise HTTPException(status_code=404)

        def act():
            state.dispatcher.desk.handle_button(person, f"{verb}:{request_id}")
            state.deliver()
        await state.run(act)
        return back()

    # -- talking on the dashboard (app/dashboard/talk.py) -------------------
    talk = Talk()

    from app.api.command_center import build_command_center_router
    from app.api.identity import attach_identity, build_identity_router
    attach_identity(state)
    app.include_router(build_identity_router(state))                   # /login and /api/v1/auth/*
    from app.api.confirm import add_confirmation
    add_confirmation(app, state)                                       # what a face sign-in alone can't do (ADR-0023)
    from app.api.live import build_live_router
    app.include_router(build_live_router(state, talk))                 # real data for the command center
    app.include_router(build_command_center_router(state, talk))       # the command center kit, /api/v1/ui
    from app.api.mobile import build_mobile_router
    from app.api.studio import build_studio_router
    app.include_router(build_studio_router(state))                     # the social studio and photo library (ADR-0018)
    app.include_router(build_mobile_router(state))                     # the phone app, /api/v1/mobile/ (ADR-0011)
    from app.api.desktop import build_desktop_router
    app.include_router(build_desktop_router())                         # the desktop notch pop-up (ADR-0014)

    def talker(request: Request, kind: str, limit: int) -> str:
        person = signed_in(request)
        expected = csrf_token(state.auth, request.cookies.get(COOKIE))
        if not expected or not hmac.compare_digest(request.headers.get("x-csrf", "").encode(), expected.encode()):
            raise HTTPException(status_code=403, detail="This page has expired. Reload the dashboard.")
        if not talk.allow(person, kind, limit):
            raise HTTPException(status_code=429, detail="Too many messages at once. Give me a minute.")
        return person

    async def read_limited(request: Request, limit: int,
                           too_long: str = "That is too long. Keep it under a minute.") -> bytes:
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > limit:
                raise HTTPException(status_code=413, detail=too_long)
        return bytes(data)

    @app.post("/dashboard/talk")
    async def talk_text(request: Request) -> dict:
        person = talker(request, "text", TEXT_PER_MINUTE)
        try:
            body = json.loads(await read_limited(request, 16000))
            text, button = str(body.get("text") or "")[:2000].strip(), str(body.get("button") or "")[:100]
            mid, source = str(body.get("mid") or ""), str(body.get("source") or "text")
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400) from None
        if button:
            return await state.run_for(person, recorded, state, person, "", "text", "", None,
                                       talk.button, state, person, button)
        if not text:
            raise HTTPException(status_code=400, detail="Say something first.")
        return await state.run_for(person, recorded, state, person, text, source, mid, None,
                                   talk.handle, state, person, text)

    @app.post("/dashboard/talk/voice")
    async def talk_voice(request: Request) -> dict:
        person = talker(request, "voice", VOICE_PER_MINUTE)
        audio = await read_limited(request, MAX_AUDIO)
        if state.router is None:
            raise HTTPException(status_code=503, detail="I can't listen to recordings until an AI key is set up.")
        kind = request.headers.get("content-type", "")
        ext = "mp4" if "mp4" in kind else "ogg" if "ogg" in kind else "webm"

        if not audio:
            raise HTTPException(status_code=400, detail="The recording was empty.")
        # Listening can take many seconds: on its own thread, so nobody else's message waits for it.
        said, problem = await asyncio.to_thread(hear_recording, state.router, audio, f"voice.{ext}")
        if not said:
            return {"messages": [problem], "buttons": [], "panel": None, "review": person in talk.reviews}
        said = said[:2000]
        out = await state.run_for(person, recorded, state, person, said, "voice", "", None,
                                  talk.handle, state, person, said)
        return {**out, "heard": said}

    @app.post("/dashboard/talk/page")
    async def talk_page(request: Request, name: str = Query("", max_length=200),
                        mid: str = Query("", max_length=40)) -> dict:
        """A photographed page, a scan or a PDF, as the raw body: read on this computer, never kept unless asked."""
        person = talker(request, "page", PAGES_PER_MINUTE)
        org = state.org
        if org is None or not hasattr(org, "page_taken"):
            raise HTTPException(status_code=503, detail="Reading pages isn't available here.")
        data = await read_limited(request, MAX_PAGE_FILE,
                                  "That file is over 20 MB. Send a smaller photo or fewer pages.")
        if not data:
            raise HTTPException(status_code=400, detail="The file was empty.")
        # Reading takes seconds: on its own thread, so nobody else's message waits for it.
        page = await asyncio.to_thread(org.page_reader, data, name, state.router)

        def taken() -> dict:
            return {"messages": [org.page_taken(person, page, name)], "buttons": [], "panel": None,
                    "review": person in talk.reviews}
        # The page's own words stay on the screen that sent it: a page is never kept unless asked.
        return await state.run_for(person, recorded, state, person, f"Read this page: {name or 'a page'}", "page", mid,
                                   "I read that page on the device you sent it from. I don't keep pages, so the words "
                                   "are only there.", taken)

    @app.get("/dashboard/media/{asset_id}")
    def dashboard_media(asset_id: str, request: Request) -> FileResponse:
        person = signed_in(request)
        org = state.org
        media = getattr(org, "media", None) if org is not None else None
        asset = media.assets.get(asset_id) if media is not None else None
        if asset is None or not asset.review_path or not org.access.can(person, "posts.view"):
            raise HTTPException(status_code=404)                 # the team reviews; the public never sees unchecked
        kind = "video/mp4" if str(asset.review_path).endswith(".mp4") else "image/jpeg"
        return FileResponse(asset.review_path, media_type=kind,
                            headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/m/{asset_id}")
    def public_media(asset_id: str, e: int = 0, s: str = "", f: str = "") -> FileResponse:
        """Short-lived signed links for Instagram to fetch images of approved posts (face-safe copies only).
        f=ig serves the Instagram-shaped copy (centre-cropped from the face-safe file) instead."""
        from app.departments.publisher import check_media_sig
        org = state.org
        media = getattr(org, "media", None) if org is not None else None
        asset = media.assets.get(asset_id) if media is not None else None
        approved = org is not None and any(r.status.value == "approved" and asset_id in r.media
                                           for r in org.desk.requests.values())
        variant = "ig" if f == "ig" else ""
        if (asset is None or not asset.postable_path or not approved
                or not check_media_sig(getattr(org, "media_link_secret", ""), asset_id, e, s, variant)):
            raise HTTPException(status_code=404)
        path = asset.postable_path
        if variant:
            try:
                path = media.instagram_copy(asset) or path
            except OSError:
                raise HTTPException(status_code=404) from None
        kind = "video/mp4" if str(path).endswith(".mp4") else "image/jpeg"
        return FileResponse(path, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.get("/dashboard/export/{what}.csv")
    def export_csv(what: str, request: Request) -> PlainTextResponse:
        """Leads or opportunities as a spreadsheet file, for people with the right role."""
        import csv
        import io
        person = signed_in(request)
        org = state.org
        if org is None:
            raise HTTPException(status_code=404)
        need_strong("downloading people's details")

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
