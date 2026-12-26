"""Class consent: when every student in a session has a signed guardian form, that session's photos may show
faces on the platforms the forms cover. Recorded only after an explicit read-back; withdrawable at any time.

Chat (founder or co-founder):
  consent: last session | social, website        (or a date instead of "last session", e.g. 5/12)
  consent withdrawn: last session
The forms themselves stay with the team (paper or the vault); the ledger records who confirmed what, when.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.core.events import Event
from app.core.facts import Fact, Sensitivity, Status
from app.gate.outbound import ConsentRecord
from app.pa.reminders import ActivityStatus, parse_new_date

SCOPES = {"social", "website", "press"}


def class_id(activity_id: str) -> str:
    return f"class:{activity_id}"


def find_activity(org, ref: str):
    held = [a for a in org.dispatcher.activities if a.status is ActivityStatus.HELD]
    ref = ref.strip().lower()
    if ref in ("last session", "last", "latest", "today"):
        return max(held, key=lambda a: a.on, default=None)
    when = parse_new_date(ref, datetime.now(timezone.utc).date())
    if when is not None:
        return next((a for a in held if a.on == when), None)
    return None


def apply_consents(org) -> None:
    """Rebuild gate records and photo flags from the ledger (start-up and after every change)."""
    org.gate.consents = {k: v for k, v in org.gate.consents.items() if not k.startswith("class:")}
    for a in org.media.assets.values():
        a.consent_scopes = []
    for f in org.facts.all():
        if f.kind != "consent" or f.status is not Status.VERIFIED or not org.facts.is_current(f.id):
            continue
        activity_id = f.subject.split(":", 1)[1]
        scopes = set(f.value.get("scopes", [])) & SCOPES
        org.gate.consents[class_id(activity_id)] = ConsentRecord(class_id(activity_id), scopes, is_minor=True)
        for a in org.media.for_activity(f.subject):
            a.consent_scopes = sorted(scopes)
    for a in org.media.assets.values():      # studio boards: unblurred only while every consent they show is current
        if a.consent_keys:
            held = [set(getattr(org.gate.consents.get(k), "scopes", ()) or ()) for k in a.consent_keys]
            a.consent_scopes = sorted(set.intersection(*held)) if all(held) else []


def attach_consent(org) -> None:
    pending: dict[str, tuple[str, list[str]]] = {}
    apply_consents(org)

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip()
        if (person in pending and low in ("yes", "y", "haan", "confirm", "no", "nahi")
                and org.dispatcher.expecting(person, "consent")):
            activity_id, scopes = pending.pop(person)
            if low in ("no", "nahi"):
                return "Okay, faces stay blurred for that session."
            f = org.facts.add(Fact(subject=f"activity:{activity_id}", kind="consent",
                                   value={"scopes": scopes, "basis": "signed guardian forms held by the team"},
                                   source=f"chat:{person}", writer=person, sensitivity=Sensitivity.PARTICIPANT))
            org.facts.verify(f.id, by=person, human=True)
            apply_consents(org)
            org.events.publish(Event(type="consent.recorded", source="consent",
                                     subjects=(f"activity:{activity_id}",), payload={"scopes": scopes}))
            ids = {a.id for a in org.media.for_activity(f"activity:{activity_id}")}
            redraft = "social" in scopes and any(set(r.media) & ids for r in org.desk.pending())
            if redraft:
                org.social.propose(f"activity:{activity_id}")
            return (f"Recorded. Photos from that session can show faces on: {', '.join(scopes)}. "
                    "Names stay hidden. Say 'consent withdrawn: ...' any time to undo."
                    + (" A version showing faces is now waiting for approval next to the blurred one: approve "
                       "whichever you prefer." if redraft else ""))
        if low.startswith("delete photos:"):
            if not org.access.can(person, "people.manage"):
                return "Only the founder or a co-founder can delete a session's photos."
            a = find_activity(org, text.split(":", 1)[1])
            if a is None:
                return "Which session? Say 'last session' or its date, e.g. delete photos: 5/12"
            subject = f"activity:{a.id}"
            removed = set(org.media.delete_activity(subject))
            if not removed:
                return "There are no photos stored for that session."
            if org.journal is not None:
                for rid in removed:
                    org.journal.delete_record("media", rid)
            published = [r for r in org.desk.requests.values() if set(r.media) & removed
                         and r.id in getattr(org.publisher, "published", {})]
            for r in org.desk.pending():
                if set(r.media) & removed:
                    org.desk.handle_button(person, f"reject:{r.id}")
            org.events.publish(Event(type="media.deleted", source="consent", subjects=(subject,),
                                     payload={"count": len(removed), "by": person}))
            org.save_state()
            if published:
                from app.workflows.handoffs import Handoff
                h = Handoff(title="Take down posts with deleted photos",
                            why="A deletion was requested for a session's photos; these posts used them.",
                            steps=[f"Open the {r.action.channel} post from {r.created_at:%d %b}: "
                                   f"\"{r.draft.splitlines()[-1][:60]}\" and delete it." for r in published]
                            + ["Tap Done when all are removed."],
                            needs="social.publish_manual", source=f"deletion:{a.id}")
                h, people = org.handoffs.create(h)
                org.notify_handoff(h, people)
            return (f"Deleted {len(removed)} file(s) from that session, and withdrew any drafts using them."
                    + (f" {len(published)} published post(s) used them: the social lead has a job to take them "
                       "down." if published else ""))
        if low.startswith("consent withdrawn:") or low.startswith("consent withdraw:"):
            if not org.access.can(person, "people.manage"):
                return "Only the founder or a co-founder can change consent records."
            a = find_activity(org, text.split(":", 1)[1])
            f = org.facts.current(f"activity:{a.id}", "consent") if a else None
            if f is None:
                return "I couldn't find a consent record for that session."
            org.facts.retract(f.id, person)
            apply_consents(org)
            org.events.publish(Event(type="consent.withdrawn", source="consent", subjects=(f"activity:{a.id}",)))
            return ("Withdrawn. Faces from that session are blurred again in anything new. If photos were "
                    "already posted with faces, take those posts down (I can list them from the dashboard).")
        if low.startswith("consent:"):
            if not org.access.can(person, "people.manage"):
                return "Only the founder or a co-founder can record consent."
            ref, _, scope_text = text.split(":", 1)[1].partition("|")
            a = find_activity(org, ref)
            if a is None:
                return "Which session? Say 'last session' or its date, e.g. consent: 5/12 | social"
            scopes = sorted({s for s in re.split(r"[,\s]+", scope_text.lower()) if s in SCOPES}) or ["social"]
            pending[person] = (a.id, scopes)
            org.dispatcher.expect(person, "consent")
            return (f"Please confirm: EVERY student in \"{a.description[:60]}\" ({a.on:%d %b}) has a guardian "
                    f"consent form, signed, covering {', '.join(scopes)}. If even one is missing, say no and faces "
                    "stay blurred. Reply yes to confirm.")
        return None

    org.dispatcher.handlers.append(handler)
