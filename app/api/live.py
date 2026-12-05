"""Live data for the A.R.T.H.U.R. command center (ADR-0009): the real picture behind the kit's page.

The kit's page (/api/v1/ui, app/api/command_center.py) reads these instead of its built-in sample data.
Same sign-in cookie and CSRF token as the classic dashboard; every action goes through the existing paths
(approval desk, hand-off buttons, the dispatcher via Talk), so the gate, router and permission checks are unchanged.

  GET  /api/v1/live/state             one JSON picture for the signed-in person (app.dashboard.command)
  GET  /api/v1/live/events            server-sent events: "changed" whenever the picture may have moved
  POST /api/v1/live/approvals/{id}/{verb}  approve | reject
  POST /api/v1/live/jobs/{id}/{verb}  claim | done | cant (with a note)
  POST /api/v1/live/away              {"on": true, "until": "2026-12-12" | null} or {"on": false}
  GET  /api/v1/live/voice/engines     which spoken voices are running (Chatterbox, Kokoro on the founder's PC)
  POST /api/v1/live/voice/speak       {"text", "engine", "exaggeration"} -> audio, through the router ("speak")
  GET/POST /api/v1/live/prefs         the person's dashboard settings (voice engine, wake word, timings)
Talking (text and recordings) uses the existing /dashboard/talk endpoints.
"""
from __future__ import annotations

import asyncio
import hmac
import json
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from app.core.facts import Sensitivity
from app.dashboard.auth import COOKIE, csrf_token
from app.dashboard.command import attach_pulse, fingerprint, picture
from app.dashboard.prefs import PrefStore
from app.router.policy import CallResult, Priority

POLL_SECONDS = 1.0
KEEPALIVE_SECONDS = 15.0
MAX_STREAM_SECONDS = 30 * 60          # the page reconnects; a session that expired stops getting updates
ENGINES = {"chatterbox-turbo": "chatterbox", "kokoro-82m": "kokoro"}    # page name -> router family


def build_live_router(state, talk) -> APIRouter:
    router = APIRouter(prefix="/api/v1/live", tags=["command-center"])
    pulse = attach_pulse(state)

    def signed_in(request: Request) -> str:
        person = state.auth.person_from_session(request.cookies.get(COOKIE))
        if person is None:
            raise HTTPException(status_code=401, detail="Send 'dashboard' to the PA for a sign-in link.")
        return person

    def checked(request: Request) -> str:
        person = signed_in(request)
        expected = csrf_token(state.auth, request.cookies.get(COOKIE))
        if not expected or not hmac.compare_digest(request.headers.get("x-csrf", "").encode(), expected.encode()):
            raise HTTPException(status_code=403, detail="This page has expired. Reload it.")
        return person

    async def fresh(person: str) -> dict:
        pulse.bump()
        return await state.run(picture, state, person)

    # -- reading ----------------------------------------------------------------------
    @router.get("/state")
    async def get_state(request: Request) -> dict:
        person = signed_in(request)
        pic = await state.run(picture, state, person)
        pic["csrf"] = csrf_token(state.auth, request.cookies.get(COOKIE))     # same-origin only: the page's token
        return pic

    @router.get("/events")
    async def events(request: Request) -> StreamingResponse:
        signed_in(request)

        async def stream():
            last = fingerprint(state)
            yield f"event: hello\ndata: {json.dumps({'version': last})}\n\n"
            waited = total = 0.0
            while total < MAX_STREAM_SECONDS:
                if await request.is_disconnected():
                    break
                await asyncio.sleep(POLL_SECONDS)
                waited += POLL_SECONDS
                total += POLL_SECONDS
                now = fingerprint(state)
                if now != last:
                    last, waited = now, 0.0
                    yield f"event: changed\ndata: {json.dumps({'version': now})}\n\n"
                elif waited >= KEEPALIVE_SECONDS:
                    waited = 0.0
                    yield ": keepalive\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # -- acting (the same paths as the classic dashboard) -------------------------------
    @router.post("/approvals/{request_id}/{verb}")
    async def approval(request_id: str, verb: str, request: Request) -> dict:
        person = checked(request)
        desk = state.dispatcher.desk
        if desk is None or verb not in ("approve", "reject") or request_id not in desk.requests:
            raise HTTPException(status_code=404)

        def act():
            desk.handle_button(person, f"{verb}:{request_id}")
            state.deliver()
        await state.run(act)
        return {"messages": [], "state": await fresh(person)}

    @router.post("/jobs/{job_id}/{verb}")
    async def job(job_id: str, verb: str, request: Request) -> dict:
        person = checked(request)
        org = state.org
        if org is None or org.handoffs is None or verb not in ("claim", "done", "cant"):
            raise HTTPException(status_code=404)
        note = ""
        if verb == "cant":
            note = str((await _json(request)).get("note") or "").strip()[:300]
            if not note:
                raise HTTPException(status_code=400, detail="Say in one line what is in the way.")

        def act():
            org.handoffs.handle_button(person, f"h{verb}:{job_id}")
            if verb == "cant":
                org.handoffs.handle_note(person, note)
            state.deliver()
        await state.run(act)
        return {"messages": [], "state": await fresh(person)}

    @router.post("/away")
    async def away(request: Request) -> dict:
        person = checked(request)
        body = await _json(request)
        if body.get("on"):
            until = body.get("until")
            if until:
                try:
                    day = date.fromisoformat(str(until))
                except ValueError:
                    raise HTTPException(status_code=400, detail="Pick the day you're back.") from None
                text = f"I'm away until {day.day}/{day.month}"
            else:
                text = "I'm away"
        else:
            text = "I'm back"
        reply = await state.run(talk.handle, state, person, text)       # the same rules as saying it in chat
        return {"messages": reply.get("messages", []), "state": await fresh(person)}

    # -- voice and settings --------------------------------------------------------------
    prefs = PrefStore.for_state(state)

    def speech_routes() -> list:
        router_ = getattr(state.org, "router", None)
        routes = getattr(router_, "routes", {}) or {}
        return [r for r in (routes.values() if isinstance(routes, dict) else routes) if "speak" in r.capabilities]

    @router.get("/voice/engines")
    async def engines(request: Request) -> dict:
        signed_in(request)
        live = {r.family: r.available for r in speech_routes()}
        return {"engines": {name: bool(live.get(fam)) for name, fam in ENGINES.items()} | {"browser-neural": True}}

    @router.post("/voice/speak")
    async def speak(request: Request) -> Response:
        """A.R.T.H.U.R.'s reply as audio from a local voice server, through the router like any AI call."""
        checked(request)
        body = await _json(request)
        text = str(body.get("text") or "").strip()[:1200]
        if not text:
            raise HTTPException(status_code=400, detail="Nothing to say.")
        router_ = getattr(state.org, "router", None)
        if router_ is None:
            raise HTTPException(status_code=503, detail="No voice server is running.")
        want = ENGINES.get(str(body.get("engine") or ""), "")
        others = {r.family for r in speech_routes()} - {want}
        payload = {"speak": text, "exaggeration": _clamp(body.get("exaggeration"), 0.25, 2.0, 0.5),
                   "cfg_weight": _clamp(body.get("cfg_weight"), 0.0, 1.0, 0.5)}
        if body.get("voice"):
            payload["voice"] = str(body["voice"])[:60]

        def call():
            res = router_.call("speak", Sensitivity.INTERNAL, payload, priority=Priority.INTERACTIVE,
                               avoid_families=(others or None) if want else None)
            if not isinstance(res, CallResult) and want:      # the chosen voice is down: any other local voice
                res = router_.call("speak", Sensitivity.INTERNAL, payload, priority=Priority.INTERACTIVE)
            return res

        res = await asyncio.to_thread(call)
        if not isinstance(res, CallResult) or not isinstance(res.output, (bytes, bytearray)):
            raise HTTPException(status_code=503, detail="No voice server is running.")
        audio = bytes(res.output)
        kind = "audio/mpeg" if audio[:3] == b"ID3" or audio[:2] == b"\xff\xfb" else "audio/wav"
        return Response(audio, media_type=kind, headers={"X-Voice-Route": res.route, "Cache-Control": "no-store"})

    @router.get("/prefs")
    async def get_prefs(request: Request) -> dict:
        return {"prefs": prefs.get(signed_in(request))}

    @router.post("/prefs")
    async def set_prefs(request: Request) -> dict:
        person = checked(request)
        return {"prefs": prefs.update(person, await _json(request))}

    return router


def _clamp(value, low: float, high: float, default: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return default


async def _json(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > 4000:
        raise HTTPException(status_code=413)
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(status_code=400) from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400)
    return body
