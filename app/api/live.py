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
  GET  /api/v1/live/voice/status      which ears (speech to text) and voices can run now, and the fallbacks
  GET  /api/v1/live/wake/settings     the wake confidence thresholds in force (ADR-0013)
  POST /api/v1/live/wake/decide       a wake hit's scores -> {"action": act|confirm|ignore, "say", "command"}
  POST /api/v1/live/wake/listen       16 kHz mono WAV -> transcribed (local Whisper first), checked, decided
  POST /api/v1/live/wake/answer       {"text"}: the answer to "Did you call me?"
  GET  /api/v1/live/wake/log          recent wake scores; /wake/tuning: what they say about the thresholds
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
from app.router import probe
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
        if desk is None or verb not in ("approve", "facesok", "reject") or request_id not in desk.requests:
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

    @router.post("/notices/{notice_id}/read")
    async def notice_read(notice_id: str, request: Request) -> dict:
        """One of the person's own messages is read; `all` clears the list. Never anyone else's."""
        person = checked(request)

        def act() -> None:
            state.org.notices.mark_read(person, None if notice_id == "all" else notice_id)
            state.org.save_state()
        if state.org is not None:
            await state.run(act)
        return {"state": await fresh(person)}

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
        reply = await state.run_for(person, talk.handle, state, person, text)   # the same rules as in chat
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
        running = {v["family"]: v for v in await asyncio.to_thread(probe.voices, getattr(state.org, "router", None))}
        return {"engines": {name: running.get(fam, {}).get("state") == "ready" for name, fam in ENGINES.items()}
                | {"browser-neural": True},
                "states": {name: running.get(fam, {}).get("words", "not set up") for name, fam in ENGINES.items()}
                | {"browser-neural": "built into this browser"}}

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

    # -- wake word confidence (ADR-0013) --------------------------------------------------------------------
    from pathlib import Path as _Path

    from app.voice import wake_engine as wk
    from app.voice.stt import RouterTranscriber, Transcript, wav_to_pcm

    gates: dict[str, wk.WakeGate] = {}
    db_path = getattr(prefs, "path", None)

    def gate_for(person: str) -> wk.WakeGate:
        settings = wk.WakeSettings.from_prefs(prefs.get(person))
        gate = gates.get(person)
        if gate is None:
            safe = "".join(c if c.isalnum() else "_" for c in person)[:40] or "person"
            log = wk.WakeLog(_Path(db_path).with_name(f"wake-log-{safe}.jsonl") if db_path else None)
            gate = gates[person] = wk.WakeGate(settings, log=log)
        gate.settings = settings                  # a changed setting applies to the next decision
        return gate

    def thresholds(gate: wk.WakeGate) -> dict:
        act, confirm = gate.thresholds()
        return {"sensitivity": gate.settings.sensitivity, "act_at": act, "confirm_at": confirm,
                "raised": gate.raised(), "presets": wk.SENSITIVITY, "verify_prompt": wk.VERIFY_PROMPT,
                "confirm_window_s": gate.settings.confirm_window_s, "answer_window_s": gate.settings.answer_window_s}

    def decided(gate: wk.WakeGate, action: str) -> dict:
        d = gate.last
        return {"action": action, "reason": d.reason, "confidence": d.confidence, "command": d.command,
                "say": d.say, "act_at": d.act_at, "confirm_at": d.confirm_at}

    def _num(v) -> float | None:
        try:
            return None if v is None else max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            return None

    @router.get("/voice/status")
    async def voice_status(request: Request) -> dict:
        signed_in(request)
        router_ = getattr(state.org, "router", None)
        ears, voices = await asyncio.gather(asyncio.to_thread(probe.ears, router_),
                                            asyncio.to_thread(probe.voices, router_))
        for r in ears + voices:
            r.pop("family", None)
        return {"ears": ears, "ears_scored": any(r["route"] == "whisper-local" and r["on"] for r in ears),
                "voices": voices + [{"route": "browser", "on": True, "quality": 0.3}],
                "fallback": "local Whisper -> other free Whisper -> ask before acting; "
                            "chosen local voice -> other local voice -> the browser's own voice"}

    @router.get("/wake/settings")
    async def wake_settings(request: Request) -> dict:
        return thresholds(gate_for(signed_in(request)))

    @router.post("/wake/decide")
    async def wake_decide(request: Request) -> dict:
        """For a listener that scored the wake itself (the desktop app, the browser's speech engine)."""
        person = checked(request)
        b = await _json(request)
        conf = _num(b.get("confidence"))
        if conf is None:
            raise HTTPException(status_code=400, detail="Send the hit's confidence (0 to 1).")
        position = str(b.get("position") or "")
        position = position if position in ("start", "end", "only", "followup", "") else ""
        try:
            ms = max(0, min(60000, int(b.get("duration_ms") or 0)))
        except (TypeError, ValueError):
            ms = 0
        hit = wk.WakeHit(str(b.get("phrase") or "arthur")[:30], conf, str(b.get("engine") or "client")[:40],
                         str(b.get("transcript") or "")[:1000], _num(b.get("wake_score")),
                         _num(b.get("stt_confidence")), position, ms)
        gate = gate_for(person)
        action = gate.decide(hit, arthur_speaking=bool(b.get("arthur_speaking")))
        return decided(gate, action)

    @router.post("/wake/listen")
    async def wake_listen(request: Request) -> dict:
        """A short recording (16 kHz mono WAV): transcribed through the router, the name found, then decided.
        Use it when the listener has no speech to text of its own."""
        person = checked(request)
        raw = await request.body()
        if len(raw) > 2_000_000:
            raise HTTPException(status_code=413, detail="Send at most about a minute of audio.")
        try:
            pcm, rate = wav_to_pcm(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        router_ = getattr(state.org, "router", None)
        if router_ is None:
            raise HTTPException(status_code=503, detail="No speech to text is running.")
        hear = RouterTranscriber(router_)
        t: Transcript | None = await asyncio.to_thread(hear, pcm, rate)
        if t is None:
            raise HTTPException(status_code=503, detail="No speech to text is running.")
        gate = gate_for(person)
        follow = request.query_params.get("followup") == "1" or gate.pending is not None
        pos, rest, quality = wk.find_name(t.text, (prefs.get(person).get("wakePhrase") or "arthur"))
        ms = len(pcm) // 2 * 1000 // max(rate, 1)
        unknown = 0.6
        if follow and not pos:
            conf = unknown if t.confidence is None else t.confidence
            hit = wk.WakeHit("", round(conf, 3), f"listen:{t.engine}", t.text, None, t.confidence, "followup", ms)
        else:
            hit = wk.WakeHit("arthur", wk.fuse(None, t.confidence, quality, unknown_stt=unknown),
                             f"listen:{t.engine}", rest, None, t.confidence, pos, ms)
        if not pos and not follow:
            action = "ignore"
            gate.last = wk.Decision("ignore", "name not at the start or end", hit.confidence, *gate.thresholds())
        else:
            action = gate.decide(hit, arthur_speaking=request.query_params.get("speaking") == "1")
        return decided(gate, action) | {"heard": t.text, "stt_confidence": t.confidence, "route": hear.last_route}

    @router.post("/wake/answer")
    async def wake_answer(request: Request) -> dict:
        person = checked(request)
        gate = gate_for(person)
        action = gate.answer(str((await _json(request)).get("text") or "")[:200])
        return decided(gate, action)

    @router.get("/wake/log")
    async def wake_log(request: Request) -> dict:
        gate = gate_for(signed_in(request))
        try:
            limit = max(1, min(1000, int(request.query_params.get("limit", 100))))
        except ValueError:
            limit = 100
        return {"entries": gate.log.recent(limit)}

    @router.get("/wake/tuning")
    async def wake_tuning(request: Request) -> dict:
        gate = gate_for(signed_in(request))
        return wk.tuning_report(gate.log.recent(1000), gate.settings) | {"thresholds": thresholds(gate)}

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
