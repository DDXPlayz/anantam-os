"""Live data for the A.R.T.H.U.R. command center (ADR-0009): the real picture behind the kit's page.

The kit's page (/api/v1/ui, app/api/command_center.py) reads these instead of its built-in sample data.
Same sign-in cookie and CSRF token as the classic dashboard; every action goes through the existing paths
(approval desk, hand-off buttons, the dispatcher via Talk), so the gate, router and permission checks are unchanged.

  GET  /api/v1/live/state             one JSON picture for the signed-in person (app.dashboard.command)
  GET  /api/v1/live/events            server-sent events: "changed" whenever the picture may have moved
  POST /api/v1/live/approvals/{id}/{verb}  approve | reject
  POST /api/v1/live/jobs/{id}/{verb}  claim | done | cant (with a note)
  POST /api/v1/live/away              {"on": true, "until": "2026-12-12" | null} or {"on": false}
Talking (text and recordings) uses the existing /dashboard/talk endpoints.
"""
from __future__ import annotations

import asyncio
import hmac
import json
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.dashboard.auth import COOKIE, csrf_token
from app.dashboard.command import attach_pulse, fingerprint, picture

POLL_SECONDS = 1.0
KEEPALIVE_SECONDS = 15.0
MAX_STREAM_SECONDS = 30 * 60          # the page reconnects; a session that expired stops getting updates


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

    return router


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
