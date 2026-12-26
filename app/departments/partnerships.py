"""Partnerships: brings partners in and keeps them (vision: "Companies, brands, schools and institutes. Brings
partners; the founder decides the sessions").

Finding and emailing organisations stays in outreach, which does it for every department. What is this
department's own:
  - its pitch: working together, never a request for money (PITCH, used for every partnerships campaign);
  - a one-page brief before a first conversation, so the founder walks in prepared;
  - the partner register: who agreed to what, and who to stay in touch with;
  - a check-in job for a person when a partner has heard nothing for a month.
It never proposes dates, sessions or a programme.
"""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.config import Settings, settings
from app.core.facts import Sensitivity
from app.workflows.handoffs import Handoff, HandoffDesk
from app.workflows.lane import ClaudeLane, LaneJob, credit

QUIET_DAYS = 30                  # no contact for this long: a person checks in
CHECKINS_A_DAY = 2
STATUSES = ("active", "paused", "ended")

PITCH = """This is a PARTNERSHIP email, not a request for money. Say in one or two sentences what working together
could mean for both sides: what they could bring (students, space, mentors, materials, reach) and what they would
get. Never ask for a donation or name a price. Never promise dates, sessions or a programme: the founder decides
those after a conversation. Ask for one thing only, a short first conversation."""

BRIEF = """Prepare a one-page brief for the founder of {org} ({about}) before a first conversation with {partner}.
Use ONLY the context below. Where you don't know something, write it as a question to ask; never guess facts about
{partner}. No dates, session plans or money amounts: the founder decides those.
Format exactly:
WHO THEY ARE: <two sentences>
WHY WORK TOGETHER: <up to 3 short lines, what each side gets>
WE COULD OFFER: <up to 3 short lines>
WE COULD ASK FOR: <up to 3 short lines, no money>
QUESTIONS FOR THEM: <up to 4 questions>
FOR YOU TO DECIDE: <up to 3 open points>"""
BRIEF_PARTS = ("WHO THEY ARE", "WHY WORK TOGETHER", "WE COULD ASK FOR", "QUESTIONS FOR THEM")


@dataclass
class Partner:
    org: str
    kind: str                         # school, brand, institute, ngo, company, other
    agreed: str = ""                  # what they agreed to, in the words of whoever recorded it
    contact_name: str = ""
    email: str = ""
    status: str = "active"
    since: str = ""                   # ISO dates
    last_contact: str = ""
    checkin_asked: str = ""           # when a person was last asked to check in
    notes: list[list[str]] = field(default_factory=list)       # [ISO date, note]
    lead_id: str = ""
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    def line(self, today: date) -> str:
        days = (today - date.fromisoformat(self.last_contact)).days
        heard = "in touch today" if days <= 0 else f"last contact {days} day{'s' if days != 1 else ''} ago"
        return (f"- {self.org} ({self.kind}" + ("" if self.status == "active" else f", {self.status}") + ")"
                + (f": {self.agreed}" if self.agreed else "") + f"; {heard}")


class Partnerships:
    def __init__(self, *, lane: ClaudeLane, handoffs: HandoffDesk, notify_handoff: Callable[..., None],
                 context: Callable[[], str], tell: Callable[[str], None], brand: Settings = settings) -> None:
        self.lane, self.handoffs, self.notify_handoff = lane, handoffs, notify_handoff
        self.context, self.tell, self.brand = context, tell, brand
        self.partners: dict[str, Partner] = {}
        self.errors: list[str] = []
        lane.on_result("partnerships.brief", self.on_brief)

    # -- the register ----------------------------------------------------------------------------------------
    def find(self, name: str) -> Partner | None:
        """By exact name, else by the one name that contains it."""
        key = name.strip().lower()
        exact = [p for p in self.partners.values() if p.org.lower() == key]
        hits = exact or [p for p in self.partners.values() if key and key in p.org.lower()]
        return hits[0] if len(hits) == 1 else None

    def add(self, org: str, kind: str, today: date, *, agreed: str = "", contact_name: str = "", email: str = "",
            lead_id: str = "") -> Partner:
        """A new partner, or a known one coming back (its history is kept)."""
        p = next((x for x in self.partners.values() if x.org.lower() == org.strip().lower()), None)
        if p is None:
            p = Partner(org.strip(), kind.strip().lower() or "other", since=today.isoformat())
            self.partners[p.id] = p
        p.status, p.last_contact = "active", today.isoformat()
        p.agreed, p.contact_name = agreed.strip() or p.agreed, contact_name.strip() or p.contact_name
        p.email, p.lead_id = email or p.email, lead_id or p.lead_id
        return p

    def note(self, p: Partner, text: str, today: date) -> None:
        p.notes.append([today.isoformat(), text.strip()[:500]])
        p.last_contact = today.isoformat()

    def active(self) -> list[Partner]:
        return sorted((p for p in self.partners.values() if p.status == "active"), key=lambda p: p.org.lower())

    def quiet(self, today: date) -> list[Partner]:
        """Active partners nobody has been in touch with, or been asked to contact, for a month. Longest first."""
        limit = (today - timedelta(days=QUIET_DAYS)).isoformat()
        return sorted((p for p in self.active() if max(p.last_contact, p.checkin_asked) <= limit),
                      key=lambda p: p.last_contact)

    def summary(self, today: date) -> str:
        if not self.partners:
            return "No partners recorded yet."
        ordered = sorted(self.partners.values(), key=lambda p: (STATUSES.index(p.status), p.org.lower()))
        return f"{len(self.active())} active partner(s):\n" + "\n".join(p.line(today) for p in ordered[:25])

    # -- staying in touch ------------------------------------------------------------------------------------
    def check_ins(self, today: date) -> int:
        """Ask a person to write to partners who have heard nothing for a month, a couple a day."""
        due = self.quiet(today)[:CHECKINS_A_DAY]
        for p in due:
            p.checkin_asked = today.isoformat()
            first = p.contact_name.split()[0] if p.contact_name else "there"
            draft = (f"Hi {first},\n\nA short hello from {self.brand.org_name}. [One line on what has happened since "
                     "you last spoke.]\n\nHow has working together been from your side, and is there anything you'd "
                     f"like us to do differently?\n\nWarm regards,\n{self.brand.signoff}")
            days = (today - date.fromisoformat(p.last_contact)).days
            h = Handoff(title=f"Check in with {p.org}",
                        why=f"They're a partner and haven't heard from us for {days} days."
                            + (f" Agreed so far: {p.agreed}." if p.agreed else ""),
                        steps=["Fill in the line in [brackets] with something real.",
                               f"Send it to {p.contact_name or 'your contact there'}"
                               + (f" at {p.email}." if p.email else "."),
                               f"Tap Done. If they reply with news, tell me: partner note: {p.org} | <what they said>"],
                        needs="partners.manage", source=f"partner:{p.id}", copy=[["Message", draft]],
                        due=today + timedelta(days=5))
            h, people = self.handoffs.create(h)
            self.notify_handoff(h, people)
        return len(due)

    def on_handoff_done(self, source: str, today: date) -> None:
        if source.startswith("partner:"):
            p = self.partners.get(source.split(":", 1)[1])
            if p is not None:
                p.last_contact = today.isoformat()

    # -- the brief before a first conversation ---------------------------------------------------------------
    def request_brief(self, org: str, kind: str, why_fit: str, source: str) -> LaneJob | None:
        """Claude writes it. Only what we found publicly goes in: never their emails, which stay on our server."""
        if any(j.kind == "partnerships.brief" and j.status.value != "done" and f"PARTNER: {org}\n" in j.context
               for j in self.lane.jobs.values()):
            return None
        if source == "inbox":
            why_fit = "they wrote to us first"           # the stored reason quotes their email
        return self.lane.submit(
            "partnerships.brief",
            BRIEF.format(org=self.brand.org_name, about=self.brand.about, partner=org),
            f"PARTNER: {org}\nKind: {kind}\nWhy they fit: {why_fit}\nWhere we found them: {source}\n\n{self.context()}",
            Sensitivity.INTERNAL)

    def on_brief(self, job: LaneJob) -> None:
        m = re.search(r"^PARTNER: (.+)$", job.context, re.M)
        text = (job.result or "").strip()
        missing = [part for part in BRIEF_PARTS if f"{part}:" not in text]
        if m is None or missing:
            self.errors.append(f"partnerships.brief {job.id}: missing {', '.join(missing) or 'partner'}")
            return
        note = credit(job)
        self.tell(f"Your brief for {m.group(1)} (for you only, nothing is sent):\n\n{text[:3300]}"
                  + (f"\n\n{note}" if note else ""))
