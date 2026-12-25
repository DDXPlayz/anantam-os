"""Wires graduated autonomy (ADR-0005): track records, the one-time ask, heads-ups with Stop, taking it back."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.channels.senders import Button
from app.core.events import Event
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalStatus, card_text
from app.workflows.autonomy import Autonomy, label, lane_of

IST = timezone(timedelta(hours=5, minutes=30))
MANUAL_WORDS = {"manual", "manual all", "manual everything", "ask me everything", "stop autonomy"}


def attach_autonomy(org) -> None:
    auto = Autonomy()
    if org.journal is not None:
        for d in org.journal.records("autonomy"):
            auto = Autonomy.from_dict(d)
    org.autonomy = auto
    org.savers.append(lambda journal: journal.put_record("autonomy", "state", org.autonomy.to_dict()))

    def req(e: Event):
        return org.desk.requests.get(e.payload.get("request"))

    # -- the founder's decisions build (or reset) the track record -------------------------------
    def ask(lane: str) -> None:
        out = org.desk.submit(OutboundAction("autonomy", "system", tier=3), org.autonomy.card(lane),
                              "ai:A.R.T.H.U.R.")
        if out.request is not None:
            org.autonomy.asked[out.request.id] = lane
            org.notify_card(out.request, out.notify)

    def on_approved(e: Event) -> None:
        r = req(e)
        if r is None or e.payload.get("auto"):
            return
        if r.action.kind == "autonomy":
            lane = org.autonomy.asked.pop(r.id, None)
            if lane:
                org.autonomy.grant(lane, r.decided_by or "founder")
            return
        lane = lane_of(r.action)
        if lane:
            org.autonomy.decided(lane, clean=True)
            if org.autonomy.ready(lane):
                ask(lane)

    def on_not_approved(e: Event) -> None:
        r = req(e)
        if r is None:
            return
        if r.action.kind == "autonomy":
            lane = org.autonomy.asked.pop(r.id, None)
            if lane:
                org.autonomy.declined[lane] = org.autonomy.streak.get(lane, 0)
            return
        lane = lane_of(r.action)
        if lane:
            org.autonomy.decided(lane, clean=False)

    org.events.subscribe("approval.approved", on_approved)
    org.events.subscribe("approval.rejected", on_not_approved)
    org.events.subscribe("approval.changes_requested", on_not_approved)

    # -- under a grant: approve, hold for the veto window, give a heads-up ---------------------------
    def autopilot(r) -> str | None:
        g = org.autonomy.covering(r.action)
        if g is None:
            return None
        if r.action.kind != "post":
            return g.granted_by                                 # e.g. an email batch: sends next morning
        at = datetime.now(timezone.utc) + timedelta(hours=g.veto_hours)
        if org.planner.upcoming is not None and org.planner.upcoming > at:
            at = org.planner.upcoming                          # a planned post keeps its planned time
        planned = org.planner.schedule.get(r.id)
        if planned is None or datetime.fromisoformat(planned) < at:
            org.planner.schedule[r.id] = at.isoformat()         # the publisher waits until then
        return g.granted_by

    org.desk.autopilot = autopilot

    def on_auto(e: Event) -> None:
        r = req(e)
        if r is None:
            return
        lane = lane_of(r.action)
        g = org.autonomy.grants.get(lane) if lane else None
        if g is None:
            return
        g.sent += 1
        org.autonomy.outcome(lane, r.id, vetoed=False)
        at = org.planner.schedule.get(r.id)
        when = (datetime.fromisoformat(at).astimezone(IST).strftime("%a %H:%M") if at
                else "tomorrow morning" if r.action.kind == "email_batch" else "soon")
        media = getattr(org, "media", None)
        paths = [media.assets[m].postable_path for m in r.media
                 if media is not None and m in media.assets and media.assets[m].postable_path]
        org.message(g.granted_by, f"Heads-up: this goes out {when} on your standing approval for "
                                  f"{label(lane)}. Tap Stop if it shouldn't.\n\n" + card_text(r),
                    [Button(f"veto:{r.id}", "Stop")], media=paths)

    org.events.subscribe("approval.auto", on_auto)

    # -- Stop, and chat commands -------------------------------------------------------------
    def stop(person: str, rid: str) -> str:
        if rid in org.publisher.going:
            return "It's going out at this moment, so I can't stop it. Remove it in the app if needed." + _count(rid)
        if rid in org.publisher.published:
            return ("It's already out. Apps can't delete posts on most platforms, so remove it in the app if "
                    "needed. I've counted it as a stop.") + _count(rid)
        r = org.desk.requests.get(rid)
        reply = org.desk.veto(person, rid)
        if r is not None and r.status is ApprovalStatus.REJECTED and r.note == "vetoed":
            org.planner.schedule.pop(rid, None)
            reply += _count(rid)
        return reply

    def _count(rid: str) -> str:
        r = org.desk.requests.get(rid)
        lane = lane_of(r.action) if r is not None else None
        if lane and org.autonomy.outcome(lane, rid, vetoed=True):
            return (f"\n\nThat's the second stop recently, so I've gone back to asking you about every one of "
                    f"the {label(lane)}. I'll offer again after another clean run.")
        return ""

    def handler(person: str, msg, text: str) -> str | None:
        if text.startswith("veto:"):
            reply = stop(person, text.split(":", 1)[1])
            org.save_state()
            return reply
        low = text.lower().strip(" .!/")
        if low in ("autonomy", "autopilot", "what do you do on your own", "standing approvals"):
            return org.autonomy.summary()
        if low in MANUAL_WORDS or low.startswith("manual "):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can change what I do on my own."
            word = low.split(" ", 1)[1] if " " in low else "all"
            lanes = [ln for ln in list(org.autonomy.grants) if word in ("all", "everything") or word in ln]
            if not lanes:
                return "Nothing runs on its own right now, so everything already comes to you."
            for ln in lanes:
                org.autonomy.revoke(ln)
            org.audit.record(person, "autonomy.revoked", ",".join(lanes), "ok", "")
            org.save_state()
            return "Done. I'll ask you about every one of these again: " + ", ".join(label(ln) for ln in lanes) + "."
        return None

    org.dispatcher.handlers.append(handler)
