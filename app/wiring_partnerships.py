"""Wires the Partnerships department (app/departments/partnerships.py).

Chat:
  partners                                          -> the register, and past supporters from the track record
  partner: Org | kind | what was agreed | contact   -> record a partner agreed outside email
  partner note: Org | what they said                -> keeps the history, counts as contact
  partner paused: Org / partner ended: Org / partner active: Org
  partner brief: Org                                -> a one-page brief before you talk to them
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from app.core.events import Event
from app.core.facts import Fact, Sensitivity
from app.departments.partnerships import PITCH, STATUSES, Partner, Partnerships
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))
DEPARTMENT = "partnerships"


def attach_partnerships(org, context) -> None:
    dept = org.partnerships = Partnerships(lane=org.lane, handoffs=org.handoffs, notify_handoff=org.notify_handoff,
                                           context=context, tell=org.tell_founders, brand=org.settings)
    org.outreach.pitch_styles[DEPARTMENT] = PITCH
    if org.journal is not None:
        for d in org.journal.records("partner"):
            p = Partner(**d)
            dept.partners[p.id] = p

    def save(journal) -> None:
        for p in dept.partners.values():
            journal.put_record("partner", p.id, p)
    org.savers.append(save)

    def today():
        return datetime.now(IST).date()

    def ours(lead) -> bool:
        return org.outreach.department_of(lead) == DEPARTMENT

    def on_won(e: Event) -> None:
        lead = org.outreach.leads.get(e.payload.get("lead"))
        if lead is not None and ours(lead):
            note = next((t.get("note", "") for t in reversed(lead.touches) if t["kind"] == "won"), "")
            dept.add(lead.org, lead.kind, today(), agreed=note, contact_name=lead.contact_name, email=lead.email,
                     lead_id=lead.id)

    def on_meeting(e: Event) -> None:
        lead = org.outreach.leads.get(e.payload.get("lead"))
        if lead is not None and ours(lead):
            dept.request_brief(lead.org, lead.kind, lead.why_fit, lead.source)

    org.events.subscribe("lead.won", on_won)
    org.events.subscribe("lead.meeting", on_meeting)
    org.events.subscribe("handoff.done", lambda e: dept.on_handoff_done(str(e.payload.get("source", "")), today()))

    def daily(now: datetime) -> None:
        if dept.check_ins(now.astimezone(IST).date()):
            org.save_state()
            org.deliver()
    org.scheduler.add(Job("partner_checkins", time(10, 53), daily))

    def past_supporters() -> list[str]:
        groups = org.track_record.groups(org.track_record.confirmed())
        return [f.subject.split(":", 2)[2] for g in groups if g.key == "history:sponsor" for _, f in g.items]

    def register(person: str) -> str:
        out = dept.summary(today())
        past = past_supporters() if org.access.can(person, "partners.manage") else []
        if past:
            out += ("\n\nPast supporters, worth a personal hello (ask before naming them as partners now): "
                    + ", ".join(past))
        return out

    def record_fact(p: Partner, person: str) -> None:
        """So pitches and the strategist may mention them, exactly as a won lead does."""
        f = org.facts.add(Fact(subject=f"org:{p.org}", kind="partnership",
                               value=f"{p.org} ({p.kind}) agreed to work with {org.settings.org_name}"
                               + (f": {p.agreed}" if p.agreed else ""),
                               source=f"partner:{p.id}", writer=person, sensitivity=Sensitivity.INTERNAL))
        org.facts.verify(f.id, by=person, human=True)

    def set_status(p: Partner, status: str, person: str) -> str:
        was, p.status = p.status, status
        if status == "active":
            p.last_contact = today().isoformat()
            if was != "active":
                record_fact(p, person)
            return f"{p.org} is an active partner."
        for f in [f for f in org.facts.history(f"org:{p.org}", "partnership")
                  if org.facts.is_current(f.id) and f.status.value == "verified"]:
            org.facts.retract(f.id, by=person)
        return f"{p.org} marked as {status}. New posts and pitches won't mention them as a partner."

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip()
        if low in ("partners", "/partners", "partnerships", "our partners"):
            return register(person) if org.access.can(person, "partners.view") else None
        if not low.startswith("partner") or ":" not in low:
            return None
        verb, _, rest = text.strip().partition(":")
        verb = " ".join(verb.lower().split())
        if verb not in ("partner", "partner note", "partner brief", *(f"partner {s}" for s in STATUSES)):
            return None
        if not org.access.can(person, "partners.manage"):
            return "Only people who manage partners can do that."
        parts = [x.strip() for x in rest.split("|")] + ["", "", ""]
        name = parts[0]
        if verb == "partner":
            if not name or not parts[1]:
                return ("Format: partner: Org | kind (school, brand, institute, ngo, company) | what was agreed "
                        "| contact")
            p = dept.add(name, parts[1], today(), agreed=parts[2], contact_name=parts[3])
            for f in [f for f in org.facts.history(f"org:{p.org}", "partnership") if org.facts.is_current(f.id)
                      and f.status.value == "verified"]:
                org.facts.retract(f.id, by=person)            # what was agreed changed: one current fact per partner
            record_fact(p, person)
            org.save_state()
            return f"Recorded {p.org} as a partner. I'll ask someone to check in if it goes quiet for a month."
        p = dept.find(name)
        if verb == "partner brief":
            key = name.lower()
            leads = [ld for ld in org.outreach.leads.values() if key and key in ld.org.lower()]
            if p is None and len(leads) != 1:
                return "Which organisation? Use its name as it appears in 'leads' or 'partners'."
            src = leads[0] if len(leads) == 1 else None
            job = dept.request_brief(src.org if src else p.org, src.kind if src else p.kind,
                                     src.why_fit if src else (p.agreed or "already a partner"),
                                     src.source if src else "our partner register")
            org.save_state()
            return "Claude is writing the brief; it comes to you here." if job is not None else \
                "That brief is already being written."
        if p is None:
            return "I couldn't find that partner. Say 'partners' to see the names."
        if verb == "partner note":
            if not parts[1]:
                return "Format: partner note: Org | what they said"
            dept.note(p, parts[1], today())
            reply = f"Noted on {p.org}."
        else:
            reply = set_status(p, verb.split()[1], person)
        org.save_state()
        return reply

    org.dispatcher.handlers.append(handler)
