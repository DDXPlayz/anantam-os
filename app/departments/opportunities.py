"""Opportunities: finds grants, awards, competitions, conferences and schemes; suggests them; prepares the pack.

The AOS finds and prepares. A person signs up and submits (logins, one-time codes, CAPTCHAs and declarations
are a person's job), guided step by step by a hand-off card.
"""
from __future__ import annotations

import enum
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import httpx

from app.config import Settings, settings
from app.core.events import Event, EventLog
from app.core.facts import Sensitivity
from app.departments.scout import extract_items, fetch_text
from app.gate.outbound import OutboundAction
from app.router.policy import Router
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.handoffs import Handoff, HandoffDesk
from app.workflows.lane import ClaudeLane, LaneJob

KINDS = {"grant", "award", "competition", "conference", "scheme", "fellowship", "event", "other"}

EXTRACT = """List the opportunities on this page that a {short} in India could apply to
or take part in (grants, awards, competitions, conferences, government schemes, fellowships, events).
For each: {"name", "kind" (grant|award|competition|conference|scheme|fellowship|event|other), "url",
"deadline" (YYYY-MM-DD or null), "eligibility" (one line), "needs_registration" (true if it requires a registered
organisation, else false), "fit" (0-10 for a {short} in Delhi), "why" (one line)}."""

PACK_INSTRUCTIONS = """Prepare the application pack for {org} for this opportunity: {name} ({kind}).
Link: {url}. Eligibility: {eligibility}. Deadline: {deadline}.
Using only the context about {org} below, write the answers a person will paste into the form.
Format each item exactly as:
Q: <the question or field, as the form likely asks it>
A: <the answer, ready to paste; put [brackets] where a person must add a fact you don't have>
Also add one item "Q: Documents to keep ready" listing documents usually needed."""

RESEARCH_INSTRUCTIONS = """Find up to {n} current opportunities that {org} ({about}; not yet a registered
organisation) could apply to or take part in: grants, awards, competitions, conferences, government schemes,
fellowships and local events.
Use web search. Use ONLY the organiser's own official page for each, and only ones whose deadline is after
{today} (or open with no deadline). Never guess a deadline or a link. Skip anything in this list: {known}.
Reply with one line each, exactly:
OPP: <name> | <grant|award|competition|conference|scheme|fellowship|event|other> | <official url> | <deadline
YYYY-MM-DD or none> | <who can apply, one line> | <needs a registered organisation: yes or no> | <fit 0-10 for
{org}> | <why it fits, one line>"""

OPP_LINE = re.compile(r"^OPP:\s*(.+?)\s*\|\s*(\w+)\s*\|\s*(https?://\S+)\s*\|\s*(\S+)\s*\|\s*(.+?)\s*\|"
                      r"\s*(yes|no)\s*\|\s*(\d+)\s*\|\s*(.+?)\s*$", re.M | re.I)

QA = re.compile(r"^Q:\s*(.+?)\nA:\s*(.+?)(?=\nQ:|\Z)", re.S | re.M)


class OppStatus(str, enum.Enum):
    FOUND = "found"
    SUGGESTED = "suggested"
    PREPARING = "preparing"
    WITH_PERSON = "with_person"
    SUBMITTED = "submitted"
    SKIPPED = "skipped"
    EXPIRED = "expired"


@dataclass
class Opportunity:
    name: str
    kind: str
    url: str
    deadline: date | None
    eligibility: str
    why: str
    source: str
    needs_registration: bool = False
    fit: int = 5
    status: OppStatus = OppStatus.FOUND
    request_id: str | None = None
    pack: list[list[str]] = field(default_factory=list)
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    def card(self, registered: bool) -> str:
        lines = [f"Opportunity: {self.name} ({self.kind})", f"Deadline: {self.deadline:%d %b %Y}" if self.deadline
                 else "Deadline: not stated", f"Who can apply: {self.eligibility}", f"Why it fits: {self.why}",
                 f"Link: {self.url}"]
        if self.needs_registration and not registered:
            lines.append("Note: it needs a registered organisation, which Anantam isn't yet.")
        lines.append("\nApprove = I prepare every answer and hand someone a 10-minute sign-up.")
        return "\n".join(lines)


def _date(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


class Opportunities:
    def __init__(self, *, router: Router | None, lane: ClaudeLane, desk: ApprovalDesk, handoffs: HandoffDesk,
                 events: EventLog, notify_card: Callable[[ApprovalRequest, list[str]], None],
                 notify_handoff: Callable[[Handoff, list[str]], None], context: Callable[[], str],
                 org_name: str = "Anantam", brand: Settings = settings, registered: bool = False,
                 http: httpx.Client | None = None, sources: list[str] | None = None) -> None:
        self.router, self.lane, self.desk, self.handoffs, self.events = router, lane, desk, handoffs, events
        self.notify_card, self.notify_handoff, self.context = notify_card, notify_handoff, context
        self.org_name, self.brand, self.registered, self.http = org_name, brand, registered, http
        self.sources = sources or []
        self.items: dict[str, Opportunity] = {}
        self.errors: list[str] = []
        lane.on_result("opportunity.pack", self.on_pack)
        lane.on_result("opportunity.research", self.on_research)

    def _known(self, name: str, url: str) -> bool:
        n = name.strip().lower()
        return any(o.url == url or o.name.strip().lower() == n for o in self.items.values())

    def add(self, item: dict, source: str, today: date) -> Opportunity | None:
        name, url = str(item.get("name") or "").strip(), str(item.get("url") or source).strip()
        if not name or not url.startswith("http") or self._known(name, url):
            return None
        deadline = _date(item.get("deadline"))
        if deadline is not None and deadline < today:
            return None
        kind = str(item.get("kind") or "other").lower()
        try:
            fit = max(0, min(10, int(item.get("fit") or 5)))
        except (TypeError, ValueError):
            fit = 5
        o = Opportunity(name[:160], kind if kind in KINDS else "other", url, deadline,
                        str(item.get("eligibility") or "not stated")[:300], str(item.get("why") or "")[:300],
                        source, bool(item.get("needs_registration")), fit)
        self.items[o.id] = o
        return o

    def from_url(self, url: str, now: datetime) -> list[Opportunity]:
        try:
            text = fetch_text(url, self.http)
        except (httpx.HTTPError, ValueError) as exc:
            self.errors.append(f"{url}: {type(exc).__name__}")
            return []
        extract = EXTRACT.replace("{short}", self.brand.short)
        found = [o for o in (self.add(i, url, now.date()) for i in extract_items(self.router, extract, text)) if o]
        return found

    def scout(self, now: datetime, max_suggestions: int = 3) -> int:
        """Reads the listing pages in OPPORTUNITY_SOURCES with a free model, and asks Claude to research more."""
        self.research(now)
        new: list[Opportunity] = []
        for url in self.sources:
            new += self.from_url(url, now)
        ranked = sorted((o for o in new if o.fit >= 6), key=lambda o: (-o.fit, o.deadline or date.max))
        for o in ranked[:max_suggestions]:
            self.suggest(o)
        return len(new)

    def research(self, now: datetime, n: int = 8) -> LaneJob | None:
        """Claude searches the web for opportunities (weekly, with the source pages)."""
        if any(j.kind == "opportunity.research" and j.status.value != "done" for j in self.lane.jobs.values()):
            return None                                   # one research job at a time
        known = "; ".join(sorted(o.name for o in self.items.values()))[:1500] or "(none)"
        return self.lane.submit("opportunity.research",
                                RESEARCH_INSTRUCTIONS.format(n=n, org=self.org_name, about=self.brand.about,
                                                             today=now.date().isoformat(), known=known),
                                self.context(), Sensitivity.INTERNAL)

    def on_research(self, job: LaneJob, max_suggestions: int = 3) -> int:
        today = job.created_at.date() if isinstance(job.created_at, datetime) else date.today()
        new = []
        for name, kind, url, deadline, elig, reg, fit, why in OPP_LINE.findall(job.result or ""):
            o = self.add({"name": name, "kind": kind, "url": url, "deadline": None if deadline.lower() == "none"
                          else deadline, "eligibility": elig, "needs_registration": reg.lower() == "yes",
                          "fit": fit, "why": why}, f"lane:{job.id}", today)
            if o is not None:
                new.append(o)
        if not new and (job.result or "").strip():
            self.errors.append(f"opportunity research {job.id}: no usable OPP lines")
        ranked = sorted((o for o in new if o.fit >= 6 and (self.registered or not o.needs_registration)),
                        key=lambda o: (-o.fit, o.deadline or date.max))
        for o in ranked[:max_suggestions]:
            self.suggest(o)
        return len(new)

    def suggest(self, o: Opportunity) -> None:
        out = self.desk.submit(OutboundAction("application", "opportunity", tier=2), o.card(self.registered),
                               "ai:opportunities")
        if out.request is not None:
            o.status, o.request_id = OppStatus.SUGGESTED, out.request.id
            self.notify_card(out.request, out.notify)

    def on_approved(self, e: Event) -> None:
        o = next((o for o in self.items.values() if o.request_id == e.payload.get("request")), None)
        if o is not None:
            self.prepare(o)

    def candidates(self, min_fit: int = 6) -> list[Opportunity]:
        """Open opportunities nobody has decided on yet, best first."""
        return sorted((o for o in self.items.values() if o.status in (OppStatus.FOUND, OppStatus.SUGGESTED)
                       and o.fit >= min_fit and (self.registered or not o.needs_registration)),
                      key=lambda o: (-o.fit, o.deadline or date.max))

    def prepare(self, o: Opportunity) -> None:
        o.status = OppStatus.PREPARING
        self.lane.submit("opportunity.pack",
                         PACK_INSTRUCTIONS.format(org=self.org_name, name=o.name, kind=o.kind, url=o.url,
                                                  eligibility=o.eligibility,
                                                  deadline=o.deadline.isoformat() if o.deadline else "not stated"),
                         f"OPPORTUNITY_ID: {o.id}\n{self.context()}", Sensitivity.INTERNAL)

    def on_rejected(self, e: Event) -> None:
        o = next((o for o in self.items.values() if o.request_id == e.payload.get("request")), None)
        if o is not None:
            o.status = OppStatus.SKIPPED

    def on_pack(self, job: LaneJob) -> None:
        m = re.search(r"OPPORTUNITY_ID: (\w+)", job.context)
        o = self.items.get(m.group(1)) if m else None
        if o is None:
            return
        o.pack = [[q.strip(), a.strip()] for q, a in QA.findall((job.result or "").strip())]
        if not o.pack:
            self.errors.append(f"pack for {o.id}: no Q/A items")
            return
        due = (o.deadline - timedelta(days=2)) if o.deadline else None
        h = Handoff(
            title=f"Submit: {o.name}",
            why="Approved by the founder. Everything is prepared; it takes about 10 minutes."
                + (f" Deadline {o.deadline:%d %b}." if o.deadline else ""),
            steps=["Open the link.",
                   "Sign up or log in with the outreach email address.",
                   "Paste each answer from the messages below into the matching field. Fill anything in [brackets].",
                   "Upload documents if asked (the last item lists them).",
                   "Submit, then tap Done. If something blocks you, tap Can't and say what."],
            needs="opportunities.submit", source=f"opportunity:{o.id}", copy=o.pack, link=o.url, due=due)
        h, people = self.handoffs.create(h)
        o.status = OppStatus.WITH_PERSON
        self.notify_handoff(h, people)

    def on_handoff_done(self, e: Event) -> None:
        src = str(e.payload.get("source", ""))
        if src.startswith("opportunity:"):
            o = self.items.get(src.split(":", 1)[1])
            if o is not None:
                o.status = OppStatus.SUBMITTED
                self.events.publish(Event(type="opportunity.submitted", source="opportunities",
                                          payload={"opportunity": o.id, "name": o.name}))

    def expire(self, today: date) -> int:
        n = 0
        for o in self.items.values():
            if o.deadline and o.deadline < today and o.status in (OppStatus.FOUND, OppStatus.SUGGESTED,
                                                                  OppStatus.PREPARING):
                o.status = OppStatus.EXPIRED
                n += 1
        return n
