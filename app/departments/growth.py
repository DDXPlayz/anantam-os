"""The growth engine: Anantam grows itself, within mandates the founder approves once.

A mandate is a standing approval, e.g. "email up to 100 CSR teams a day for 30 days". Under it the engine:
  - keeps the lead pipeline full (hundreds of leads, from public pages and the Claude lane's web research);
  - has Claude write the pitch in Anantam's current positioning (mission only while the programme is still
    being decided; the programme in the founder's words once it is);
  - sends within the mandate, ramping volume up so the mailbox isn't flagged as spam;
  - follows up, sorts replies, hands warm ones to a person, and asks before booking any meeting;
  - measures the funnel and, weekly, proposes new mandates or volume changes from the real numbers.
When the programme changes, every active pitch is rewritten and comes back for one-tap approval.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

DEPARTMENTS = {"sponsorship": "csr", "partnerships": "school", "grants": "foundation", "pr": "media"}

EXPLORING = """POSITIONING (programme still being finalised): pitch the mission only. Anantam is a young, student-led
nonprofit startup working on youth empowerment and hands-on STEM learning for underprivileged students in Delhi
NCR. Do NOT describe specific programme content, session plans, numbers of sessions or curricula, and do not
promise anything specific. Invite a short conversation about supporting the mission."""

DEFINED = """POSITIONING (programme defined): describe the programme exactly as the founder put it below, use only
verified numbers, and make a specific, concrete ask."""

REVIEW_INSTRUCTIONS = """You run growth for {org}. Using the funnel numbers and context below, decide what Anantam
needs next to grow (sponsorship, partnerships, grants, PR). Propose at most 3 mandates, each a standing approval
the founder can say yes to once. Prefer volume where it works (cold outreach needs hundreds of contacts for a
handful of replies) but be honest about what the numbers show. Never plan or schedule programme sessions.
Format each exactly:
DEPARTMENT: <sponsorship|partnerships|grants|pr>
AUDIENCE: <csr|foundation|brand|school|institute|media|ngo>
DAILY: <emails per day, 10-200>
GOAL: <one measurable goal>
WHY: <one or two sentences grounded in the numbers or context>
---"""

LEADS_INSTRUCTIONS = """Find {n} organisations in India (Delhi NCR first) that fit this audience for {org}:
{audience_desc}
Use web search. Include ONLY contact emails that are published on the organisation's own official pages (CSR
pages, annual reports, contact pages). NEVER guess or construct an email address. No personal phone numbers.
Skip anything already in this list: {known}.
Reply with one line per organisation, exactly:
LEAD: <organisation> | <email> | {kind} | <one line on why they fit, from their page> | <source url>"""

AUDIENCE_DESC = {
    "csr": "companies with CSR programmes in education, STEM, skilling or youth (CSR heads or CSR teams)",
    "foundation": "foundations and trusts that give grants for education or STEM for underprivileged youth",
    "brand": "brands that sponsor student, STEM, maker or robotics activities",
    "school": "NGO-run and government schools, and NGOs that run schools, open to STEM workshops",
    "institute": "colleges, makerspaces and innovation centres that partner with student initiatives",
    "media": "journalists, education blogs and newsletters covering STEM, education or youth in India",
    "ngo": "NGOs working with underprivileged children that could host STEM sessions",
}

AUDIENCE_LABEL = {"csr": "CSR teams", "foundation": "foundations", "brand": "brands", "school": "schools",
                  "institute": "institutes", "media": "journalists and editors", "ngo": "NGOs"}

LEAD_LINE = re.compile(r"^LEAD:\s*(.+?)\s*\|\s*(\S+@\S+?)\s*\|\s*(\w+)\s*\|\s*(.+?)\s*\|\s*(https?://\S+)\s*$", re.M)
MANDATE_BLOCK = re.compile(r"DEPARTMENT:\s*(\w+)\s*\nAUDIENCE:\s*(\w+)\s*\nDAILY:\s*(\d+)\s*\nGOAL:\s*(.+?)\s*\n"
                           r"WHY:\s*(.+?)\s*(?=\n---|\Z)", re.S)

WARMUP_START, WARMUP_STEP, PER_MAILBOX_MAX = 20, 10, 100


@dataclass
class Mandate:
    department: str
    audience: str
    goal: str
    daily: int
    why: str = ""
    days: int = 30
    status: str = "proposed"           # proposed, active, paused, done, declined
    request_id: str | None = None
    campaign_ids: list[str] = field(default_factory=list)   # current pitch last; older pitches keep follow-ups
    approved_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    renewals: int = 0                  # automatic renewals so far (graduated autonomy, ADR-0005)
    renew_noticed: bool = False        # heads-up about the coming renewal already sent this period
    no_renew: bool = False             # the founder said "don't renew"

    @property
    def campaign_id(self) -> str | None:
        return self.campaign_ids[-1] if self.campaign_ids else None

    @property
    def lead_target(self) -> int:
        return self.daily * 7                         # a week of sending ready in the pipeline

    def ends_on(self) -> date | None:
        return (self.approved_at + timedelta(days=self.days)).date() if self.approved_at else None

    def card(self, stage: str, capacity: int) -> str:
        total = self.daily * self.days
        replies = f"{max(1, round(total * 0.01))}-{max(2, round(total * 0.03))}"
        warm = f"{max(1, round(total * 0.002))}-{max(2, round(total * 0.005))}"
        if capacity == 0:
            ramp = "No outreach mailbox is set up yet, so sending starts once one exists (see your doc)."
        else:
            ramp = (f"Volume starts near {min(self.daily, WARMUP_START)} a day and rises to {self.daily} as the "
                    "mailbox earns trust" + (f" (today's safe capacity is {capacity} a day in total)"
                                             if capacity < self.daily else "") + ".")
        voice = ("mission only (your programme isn't final yet, so no programme details)" if stage == "exploring"
                 else "your programme as you described it")
        who = AUDIENCE_LABEL.get(self.audience, f"{self.audience} contacts")
        return (f"Growth proposal ({self.department}): can I email up to {self.daily} {who} a day "
                f"for {self.days} days?\n\nGoal: {self.goal}\nWhy: {self.why}\n\n"
                f"How: I find the leads (public pages only), Claude writes the pitch in Anantam's voice: {voice}. "
                "You approve the first version once. Up to 2 follow-ups; 'no thanks' is final; every reply "
                f"goes to a person with a draft; I ask you before any meeting.\n{ramp}\n"
                f"Expect: about {total} emails over the period. Cold outreach usually gets 1-3% replies "
                f"(roughly {replies}), most of them a polite no; maybe {warm} become real conversations. "
                "I'll report the real numbers every week.")


MAX_AUTO_RENEWALS = 2                  # then the founder decides again
RENEW_NOTICE_DAYS = 3


def renewal_check(f: dict[str, int], renewals: int) -> tuple[bool, str]:
    """Can a finished mandate renew itself on the same terms? Only if it is healthy and hasn't renewed too often.

    Healthy: people are replying (at least 1 in 100 sent, once 200 have gone out) and few ask to be removed
    (under 2 in 100). Too little sent to judge counts as healthy: the warm-up was still ramping.
    """
    if renewals >= MAX_AUTO_RENEWALS:
        return False, f"it has already renewed {renewals} times, so you decide this one"
    sent = f.get("sent", 0)
    if sent >= 200 and f.get("replied", 0) * 100 < sent:
        return False, f"replies are low ({f.get('replied', 0)} from {sent} emails)"
    if sent and f.get("opted_out", 0) * 100 >= 2 * sent:
        return False, f"too many asked to be removed ({f.get('opted_out', 0)} from {sent})"
    return True, "healthy"


def parse_leads(text: str) -> list[dict]:
    return [{"org": o, "email": e.lower(), "kind": k.lower(), "why": w, "source": s}
            for o, e, k, w, s in LEAD_LINE.findall(text or "")]


def parse_mandates(text: str) -> list[Mandate]:
    out = []
    for dept, aud, daily, goal, why in MANDATE_BLOCK.findall(text or ""):
        dept, aud = dept.lower(), aud.lower()
        if dept in DEPARTMENTS and aud in AUDIENCE_DESC:
            out.append(Mandate(dept, aud, goal.strip()[:200], max(10, min(200, int(daily))), why.strip()[:400]))
    return out[:3]


def capacity(mailboxes: int, first_send: date | None, today: date) -> int:
    """Safe emails per day across all mailboxes: a warm-up ramp per mailbox."""
    days = (today - first_send).days if first_send else 0
    per_box = min(PER_MAILBOX_MAX, WARMUP_START + WARMUP_STEP * max(0, days))
    return max(0, mailboxes) * per_box
