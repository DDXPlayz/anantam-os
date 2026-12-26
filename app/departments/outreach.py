"""Outreach: brings in leads, contacts them, follows up, reads replies, and hands the conversation to a person.

Quality rules (founder, 1 Dec 2026): no useless cold mail.
  - Claude (the Claude lane) writes each campaign: subject, email and two follow-ups. The founder approves
    the campaign once; free models only fill in {first_name}, {org} and one grounded line per lead.
  - Targeted: a lead needs a reason it fits. Low volume, within the daily cap, one to one.
  - At most two follow-ups. "No thanks" puts them on do-not-contact for good.
  - When someone replies with interest, a person takes over with a drafted reply (a hand-off).
"""
from __future__ import annotations

import enum
import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from app.channels.email import EmailError, EmailUnsure, ImapReader, InboundEmail, OutboundEmail, SmtpSender
from app.channels.ledger import SendLedger
from app.config import Settings, settings
from app.core.events import Event, EventLog
from app.core.facts import Sensitivity
from app.core.floor import stepping_aside
from app.gate.outbound import Gate, OutboundAction
from app.plain.pitch import yours
from app.router.policy import CallResult, Priority, Router
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.handoffs import Handoff, HandoffDesk
from app.workflows.lane import ClaudeLane, LaneJob, lane_author

EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[a-z]{2,}$", re.I)
OPT_OUT = re.compile(r"\b(no thanks|not interested|unsubscribe|remove me|stop (emailing|writing)|do not contact|"
                     r"don'?t contact|nahi chahiye|mat bhejo)\b", re.I)
NOT_NOW = re.compile(r"\b(not (right )?now|maybe later|next (year|quarter)|budget (is )?(closed|exhausted))\b", re.I)
DECLINE = re.compile(r"\b(not (a )?(good )?fit|unable to (support|help|consider)|(can'?t|cannot|won'?t be able to) "
                     r"(support|help|consider|take this)|have to (decline|pass)|we('ll| will) pass|no budget|"
                     r"not (in a position|able) to|not something we)\b", re.I)
WANTS_CALL = re.compile(r"\b(call|meet|meeting|zoom|google meet|teams link|catch up|hop on|speak|schedule|slot|"
                        r"connect (this|next) week)\b", re.I)
REPLY_KINDS = ("declined", "not_now", "question", "wants_call", "interested")
REPLY_LABEL = {"declined": "declined", "not_now": "said not now", "question": "has a question",
               "wants_call": "wants a call", "interested": "interested"}
SORT_PROMPT = ("Sort this reply to an outreach email from a nonprofit. Reply with one word: "
               "declined (a no), not_now (maybe later), question (asks something before deciding), wants_call "
               "(asks for or agrees to a call or meeting), interested (positive, no call yet).")
PLACEHOLDERS = {"first_name", "org", "why_line"}
FOLLOW_UP_GAPS = (4, 7)          # days after first email, then after follow-up 1
GIVE_UP_AFTER = 10               # days after follow-up 2


class Stage(str, enum.Enum):
    FOUND = "found"
    QUEUED = "queued"
    CONTACTED = "contacted"
    REPLIED = "replied"
    WITH_HUMAN = "with_human"
    MEETING = "meeting"
    WON = "won"
    LOST = "lost"
    OPTED_OUT = "opted_out"
    BAD_EMAIL = "bad_email"


# Which department a lead belongs to when no growth mandate says otherwise.
AUDIENCE_DEPARTMENT = {"csr": "sponsorship", "company": "sponsorship", "foundation": "grants", "grant": "grants",
                       "brand": "partnerships", "school": "partnerships", "ngo": "partnerships",
                       "institute": "partnerships", "media": "pr", "journalist": "pr"}


class CampaignStatus(str, enum.Enum):
    WRITING = "writing"
    PENDING = "pending"
    APPROVED = "approved"
    PAUSED = "paused"


@dataclass
class Lead:
    org: str
    email: str
    kind: str                         # school, csr, brand, foundation, media, ngo, institute, other
    why_fit: str                      # one line: why this organisation, grounded in a source
    source: str                       # where it came from (URL, "founder", "inbox")
    contact_name: str = ""
    campaign_id: str | None = None
    stage: Stage = Stage.FOUND
    touches: list[dict] = field(default_factory=list)    # {"on", "kind", "note", "message_id"}
    follow_ups: int = 0
    next_on: date | None = None
    owner: str | None = None
    reply_kind: str = ""              # how their latest reply was sorted: one of REPLY_KINDS
    promising: bool = False           # they want a call or are clearly interested
    proposed_slots: list[str] = field(default_factory=list)   # call times we offered (ISO), awaiting their pick
    meeting_at: str | None = None     # the call they agreed to (ISO)
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    @property
    def first_message_id(self) -> str | None:
        return next((t.get("message_id") for t in self.touches if t["kind"] == "email"), None)


@dataclass
class Campaign:
    name: str
    goal: str
    audience: str                     # lead kind this campaign is for
    department: str = ""              # whose pitch it is (partnerships writes its own kind); "" = general outreach
    subject: str = ""
    body: str = ""
    follow_up_1: str = ""
    follow_up_2: str = ""
    status: CampaignStatus = CampaignStatus.WRITING
    daily_cap: int = 10
    request_id: str | None = None
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    def card(self) -> str:
        volume = f"max {self.daily_cap} a day" if self.daily_cap else "volume set by its growth mandate"
        return (f"Campaign: {self.name} (to {self.audience} leads, {volume})\nGoal: {self.goal}\n\n"
                f"Subject: {self.subject}\n\n{self.body}\n\nFollow-up 1 (day 4):\n{self.follow_up_1}\n\n"
                f"Follow-up 2 (day 11):\n{self.follow_up_2}")


CAMPAIGN_INSTRUCTIONS = """You write outreach emails for {org_name}, {about}.
Campaign: {name}. Goal: {goal}. Audience: {audience}.
{style}Write ONE short, specific, human email (under 130 words) and two short follow-ups (under 60 words each).
Use these placeholders exactly where they fit: {{first_name}}, {{org}}, {{why_line}} (one sentence on why this
organisation, filled in per lead). No other placeholders. No made-up numbers or claims beyond the context.
Plain text, no links unless given in the context, sign off as "{signoff}".
Format exactly:
SUBJECT: <subject>
BODY:
<email>
FOLLOWUP1:
<text>
FOLLOWUP2:
<text>"""

SECTION = re.compile(r"^(SUBJECT|BODY|FOLLOWUP1|FOLLOWUP2):[ \t]*(.*)$", re.M)


LEADING_SUBJECT = re.compile(r"^\s*(?:\*\*)?subject:(?:\*\*)?[^\n]*\n+", re.I)
LEADING_GREETING = re.compile(r"^(?:dear|hi|hello|hey|greetings)\b[^,.!\n]{0,60}[,!]\s*", re.I)


def clean_email_body(text: str) -> str:
    """A model's email draft without the 'Subject: ...' line it sometimes puts first (the subject is set
    separately)."""
    return LEADING_SUBJECT.sub("", text.strip(), count=1).strip()


def parse_campaign(text: str) -> dict[str, str] | None:
    parts: dict[str, str] = {}
    matches = list(SECTION.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        parts[m.group(1)] = (m.group(2) + text[m.end():end]).strip()   # text after m.end() starts with its newline
    if not all(parts.get(k) for k in ("SUBJECT", "BODY", "FOLLOWUP1", "FOLLOWUP2")):
        return None
    for v in parts.values():
        if set(re.findall(r"\{(\w+)\}", v)) - PLACEHOLDERS:
            return None                              # unknown placeholder: reject rather than send it
    return parts


class _Safe(dict):
    def __missing__(self, key):
        return ""


def fill(template: str, lead: Lead, why_line: str) -> str:
    first = lead.contact_name.split()[0] if lead.contact_name.strip() else "there"
    return template.format_map(_Safe(first_name=first, org=lead.org, why_line=why_line)).strip()


class Outreach:
    def __init__(self, *, gate: Gate, desk: ApprovalDesk, handoffs: HandoffDesk, lane: ClaudeLane,
                 events: EventLog, router: Router | None, smtp: SmtpSender, imap: ImapReader,
                 notify_card: Callable[[ApprovalRequest, list[str]], None],
                 notify_handoff: Callable[[Handoff, list[str]], None],
                 tell_founders: Callable[[str], None], org_name: str = "Anantam",
                 brand: Settings = settings) -> None:
        self.gate, self.desk, self.handoffs, self.lane, self.events = gate, desk, handoffs, lane, events
        self.router, self.smtp, self.imap = router, smtp, imap
        self.notify_card, self.notify_handoff, self.tell_founders = notify_card, notify_handoff, tell_founders
        self.org_name, self.brand = org_name, brand
        self.leads: dict[str, Lead] = {}
        self.campaigns: dict[str, Campaign] = {}
        self.pitch_styles: dict[str, str] = {}     # department -> its own campaign instructions
        self.errors: list[str] = []
        self.ledger = SendLedger()              # with a database: what left, or may have (app/channels/ledger.py)
        self.review_batches = False            # D4: the founder reviews each day's emails as one batch
        # D4: review key -> the exact email the founder approved in a batch ({"to", "subject", "body"}).
        # Only these words are sent; a key with no stored words waits for the next batch.
        self.cleared: dict[str, dict] = {}
        self.department_of: Callable[[Lead], str | None] = lambda lead: AUDIENCE_DEPARTMENT.get(lead.kind)
        # Called for each reply from a lead before it is sorted; one that returns True has dealt with it.
        self.reply_hooks: list[Callable[[Lead, InboundEmail], bool]] = []
        lane.on_result("outreach.campaign", self.on_campaign_written)

    # -- leads ----------------------------------------------------------------
    def by_email(self, addr: str) -> Lead | None:
        addr = addr.lower()
        return next((lead for lead in self.leads.values() if lead.email == addr), None)

    def add_lead(self, org: str, email_addr: str, kind: str, why_fit: str, source: str,
                 contact_name: str = "") -> tuple[Lead | None, str]:
        email_addr = email_addr.strip().lower()
        if not EMAIL_RE.match(email_addr):
            return None, "That email address doesn't look right."
        if email_addr in self.gate.do_not_contact:
            return None, "They asked not to be contacted, so I won't add them."
        if self.by_email(email_addr):
            return None, "Already a lead."
        if len(why_fit.strip()) < 10:
            return None, "Add one line on why they fit, so the email can be specific."
        lead = Lead(org.strip(), email_addr, kind.strip().lower() or "other", why_fit.strip(), source,
                    contact_name.strip())
        self.leads[lead.id] = lead
        self._assign(lead)
        self.events.publish(Event(type="lead.found", source="outreach", payload={"lead": lead.id, "kind": lead.kind}))
        return lead, f"Lead added: {lead.org} ({lead.kind})."

    def _assign(self, lead: Lead) -> None:
        if lead.stage is not Stage.FOUND:
            return
        c = next((c for c in self.campaigns.values()
                  if c.status is CampaignStatus.APPROVED and c.audience == lead.kind), None)
        if c is not None:
            lead.campaign_id, lead.stage = c.id, Stage.QUEUED

    # -- campaigns ------------------------------------------------------------
    def propose_campaign(self, name: str, goal: str, audience: str, context: str, daily_cap: int = 10,
                         department: str = "") -> Campaign:
        audience = audience.lower()
        c = Campaign(name, goal, audience, department or AUDIENCE_DEPARTMENT.get(audience, ""), daily_cap=daily_cap)
        self.campaigns[c.id] = c
        job = self.lane.submit("outreach.campaign", self.instructions_for(c), f"CAMPAIGN_ID: {c.id}\n{context}",
                               Sensitivity.INTERNAL)
        c.request_id = None
        self.events.publish(Event(type="campaign.writing", source="outreach", payload={"campaign": c.id,
                                                                                      "job": job.id}))
        return c

    def instructions_for(self, c: Campaign) -> str:
        """What Claude is asked to write: the department's own pitch, or the general outreach email."""
        ask = self.pitch_styles.get(c.department, "")
        return CAMPAIGN_INSTRUCTIONS.format(org_name=self.org_name, about=self.brand.about, name=c.name, goal=c.goal,
                                            audience=c.audience, signoff=self.brand.signoff,
                                            style=f"{ask.strip()}\n" if ask else "")

    def on_campaign_written(self, job: LaneJob) -> None:
        m = re.search(r"CAMPAIGN_ID: (\w+)", job.context)
        c = self.campaigns.get(m.group(1)) if m else None
        parts = parse_campaign(job.result or "")
        if c is None or parts is None:
            self.errors.append(f"campaign job {job.id}: unusable result")
            return
        c.subject, c.body = parts["SUBJECT"], parts["BODY"]
        c.follow_up_1, c.follow_up_2 = parts["FOLLOWUP1"], parts["FOLLOWUP2"]
        c.status = CampaignStatus.PENDING
        out = self.desk.submit(OutboundAction("email", "email", tier=2, campaign_id=c.id), c.card(),
                               f"ai:outreach ({lane_author(job)})")
        if out.request is not None:
            c.request_id = out.request.id
            self.notify_card(out.request, out.notify)

    def on_approved(self, e: Event) -> None:
        rid = e.payload.get("request")
        c = next((c for c in self.campaigns.values() if c.request_id == rid), None)
        if c is None:
            return
        c.status = CampaignStatus.APPROVED
        self.gate.approved_campaigns.add(c.id)
        for lead in self.leads.values():
            self._assign(lead)

    # -- sending ----------------------------------------------------------------
    def why_line(self, lead: Lead) -> str:
        """One specific sentence per lead. Free model, grounded in why_fit; falls back to why_fit itself."""
        fallback = yours(lead.why_fit)
        if self.router is None:
            return fallback
        res = self.router.call("draft", Sensitivity.INTERNAL, {"messages": [
            {"role": "system", "content": "Rewrite the note as ONE natural sentence for an email to the organisation, "
                                          "addressed to them, under 30 words. Use only facts in the note. "
                                          "Reply with the sentence only."},
            {"role": "user", "content": f"Organisation: {lead.org}\nNote: {lead.why_fit}"}], "max_tokens": 80},
            priority=Priority.BATCH)
        if isinstance(res, CallResult) and isinstance(res.output, str):
            text = res.output.strip().strip('"')
            # The template already greets them ("Hi Priya,"): drop a second greeting the model added.
            rest = LEADING_GREETING.sub("", text, count=1)
            if rest != text and rest:
                text = rest[0].upper() + rest[1:]
            nums_ok = set(re.findall(r"\d+", text)) <= set(re.findall(r"\d+", lead.why_fit))
            if 10 < len(text) < 300 and nums_ok and "{" not in text:
                return text
        return fallback

    def _send(self, lead: Lead, subject: str, body: str, today: date, kind: str,
              in_reply_to: str | None = None) -> bool:
        action = OutboundAction("email", "email", tier=2, recipient=lead.email, campaign_id=lead.campaign_id)
        return self._leave(self.review_key(lead, kind), lead, action, kind, subject, body, today, note=subject,
                           in_reply_to=in_reply_to)

    def send_reply(self, lead: Lead, subject: str, body: str, today: date, approver: str, kind: str = "reply_sent",
                   in_reply_to: str | None = None, key: str = "") -> bool:
        """One email a person approved (not part of a campaign): the gate checks that person's approval. The key says
        which email this is ("call:<request>"): approved twice, it still leaves once."""
        action = OutboundAction("email", "email", tier=2, recipient=lead.email, approver=approver)
        words = hashlib.sha256(f"{subject}\n{body}".encode()).hexdigest()[:16]
        return self._leave(key or f"{lead.id}:{kind}:{words}", lead, action, kind, subject, body, today,
                           note=body[:500], in_reply_to=in_reply_to)

    def _leave(self, key: str, lead: Lead, action: OutboundAction, kind: str, subject: str, body: str, today: date, *,
               note: str, in_reply_to: str | None) -> bool:
        """The one way an email to a lead goes out: through the gate, and written down before it leaves (ADR-0023).
        True when it is out, now or from an earlier attempt that never got to say so."""
        before = self.ledger.get(key)
        if before is not None:
            if self.ledger.leaving(key):
                return False                               # on its way at this moment
            self._went(lead, before)
            return True
        if not self.gate.check(action, today).allowed:
            return False
        first = next((t for t in lead.touches if t["kind"] == "email"), None)
        prefer = first.get("mailbox") if first and kind != "email" else None        # keep the thread together
        out = OutboundEmail(lead.email, subject, body, in_reply_to=in_reply_to)
        try:
            box = self.smtp.choose(prefer, self.department_of(lead))
            self.ledger.begin(key, lead=lead.id, to=lead.email, kind=kind, note=note, on=today.isoformat(),
                              message_id=out.message_id, mailbox=box, n=lead.follow_ups)
            with stepping_aside():                         # other people's messages go on meanwhile
                self.smtp.send(out, prefer=box, department=self.department_of(lead))
        except EmailUnsure as exc:
            self.errors.append(str(exc))
            self._went(lead, self.ledger.left(key, sure=False, mailbox=box))
            self.tell_founders(self._unsure_words([lead], "The connection broke while an email was going out"))
            return True
        except Exception as exc:  # refused, or it could not be put together: it has not left
            self.ledger.refused(key)
            self.errors.append(str(exc) if isinstance(exc, EmailError) else f"email: {type(exc).__name__}: {exc}"[:200])
            return False
        self._went(lead, self.ledger.left(key, mailbox=box))
        return True

    def _went(self, lead: Lead, sent: dict) -> None:
        """What an email that left means for its lead. Counted once, however often it is asked."""
        if any(t.get("message_id") == sent["message_id"] for t in lead.touches):
            return
        on = date.fromisoformat(sent["on"])
        self.gate.record_sent(OutboundAction("email", "email", recipient=lead.email), on)
        lead.touches.append({"on": sent["on"], "kind": sent["kind"], "note": sent["note"],
                             "message_id": sent["message_id"], "mailbox": sent["mailbox"]})
        self.cleared.pop(sent["key"], None)
        if sent["kind"] == "email" and lead.stage is Stage.QUEUED:
            lead.stage, lead.next_on = Stage.CONTACTED, on + timedelta(days=FOLLOW_UP_GAPS[0])
        elif sent["kind"] == "follow_up" and lead.stage is Stage.CONTACTED and lead.follow_ups == sent["n"]:
            lead.follow_ups += 1
            lead.next_on = on + timedelta(days=FOLLOW_UP_GAPS[1] if lead.follow_ups == 1 else GIVE_UP_AFTER)

    def settle(self) -> int:
        """At start-up: emails that left before the lead was saved. Nothing is sent again; the ones nobody can be sure
        of are named to the founder."""
        doubtful, n = [], 0
        for sent in list(self.ledger.entries.values()):
            lead = self.leads.get(sent["lead"])
            if sent["state"] == "sending":
                sent = self.ledger.left(sent["key"], sure=False, mailbox=sent["mailbox"])
                doubtful += [lead] if lead is not None else []
            if lead is not None and not any(t.get("message_id") == sent["message_id"] for t in lead.touches):
                self._went(lead, sent)
                n += 1
        if doubtful:
            self.tell_founders(self._unsure_words(doubtful, "I was cut off while an email was going out"))
        return n

    @staticmethod
    def _unsure_words(leads: list[Lead], what: str) -> str:
        names = ", ".join(f"{ld.org} ({ld.email})" for ld in leads[:5])
        return (f"{what}: {names}. I can't tell whether it arrived, so I count it as sent and won't send it "
                "again. To be sure, look in the outreach mailbox under Sent.")

    def _still_due(self, lead: Lead, kind: str, key: str) -> bool:
        """The list was made a moment ago and other work went on since: is this email still wanted?"""
        c = self.campaigns.get(lead.campaign_id or "")
        return (c is not None and c.status is CampaignStatus.APPROVED and key == self.review_key(lead, kind)
                and lead.stage is (Stage.QUEUED if kind == "email" else Stage.CONTACTED))

    @staticmethod
    def review_key(lead: Lead, kind: str) -> str:
        return f"{lead.id}:{kind}:{lead.follow_ups if kind == 'follow_up' else 0}"

    def _due_leads(self, today: date, keep: Callable[[Lead, str], bool] | None = None
                   ) -> list[tuple[Campaign, Lead, str]]:
        """Who would get an email today, within each campaign's cap: (campaign, lead, kind). Nothing is written yet.
        keep, if given, picks which of them count (and so take a place under the cap)."""
        out = []
        for c in list(self.campaigns.values()):
            if c.status is not CampaignStatus.APPROVED:
                continue
            n = 0
            for lead in [lead for lead in self.leads.values() if lead.campaign_id == c.id]:
                if n >= c.daily_cap:
                    break
                if lead.stage is Stage.QUEUED:
                    kind = "email"
                elif (lead.stage is Stage.CONTACTED and lead.next_on and lead.next_on <= today
                      and lead.follow_ups < 2):
                    kind = "follow_up"
                else:
                    continue
                if keep is None or keep(lead, kind):
                    out.append((c, lead, kind))
                    n += 1
        return out

    def render(self, c: Campaign, lead: Lead, kind: str) -> tuple[str, str]:
        """The words of one email: (subject, body). A first email asks a free model for the lead's line."""
        if kind == "email":
            return fill(c.subject, lead, ""), fill(c.body, lead, self.why_line(lead))
        text = c.follow_up_1 if lead.follow_ups == 0 else c.follow_up_2
        return "Re: " + fill(c.subject, lead, ""), fill(text, lead, "")

    def _due(self, today: date) -> list[tuple[Campaign, Lead, str, str, str]]:
        """What would go out today, within each campaign's cap: (campaign, lead, kind, subject, body)."""
        return [(c, lead, kind, *self.render(c, lead, kind)) for c, lead, kind in self._due_leads(today)]

    def preview_due(self, today: date) -> list[dict]:
        """Emails that still need the founder's batch review (D4), for the evening batch card. Each carries the exact
        words that will be sent if the batch is approved."""
        out = []
        for c, lead, kind in self._due_leads(today):        # why_line waits for a model, and others work meanwhile
            key = self.review_key(lead, kind)
            if self.approved_words(lead, kind) is not None:
                continue                                    # already approved, word for word
            subject, body = self.render(c, lead, kind)
            out.append({"key": key, "campaign": c.id, "lead": lead.id, "org": lead.org, "to": lead.email,
                        "kind": kind, "subject": subject, "body": body})
        return out

    def clear_batch(self, items: list[dict]) -> None:
        """The founder approved these emails: remember each one's exact words, which are what will be sent."""
        for i in items:
            if i.get("key") and i.get("subject") and i.get("body"):
                self.cleared[i["key"]] = {"to": i.get("to", ""), "subject": i["subject"], "body": i["body"]}

    def unclear(self, keys) -> None:
        for k in keys:
            self.cleared.pop(k, None)

    def approved_words(self, lead: Lead, kind: str) -> tuple[str, str] | None:
        """The subject and body the founder approved for this email, or None (then it waits for the next batch)."""
        a = self.cleared.get(self.review_key(lead, kind))
        if not a or not a.get("subject") or not a.get("body") or (a.get("to") or lead.email) != lead.email:
            return None
        return a["subject"], a["body"]

    def send_due(self, now: datetime) -> int:
        today = now.date()
        if not self.smtp.configured:
            return 0
        for lead in list(self.leads.values()):             # two follow-ups and no reply: close it
            if lead.stage is Stage.CONTACTED and lead.follow_ups >= 2 and lead.next_on and lead.next_on <= today:
                lead.stage = Stage.LOST
                lead.touches.append({"on": today.isoformat(), "kind": "closed", "note": "no reply"})
        sent = 0

        def approved(lead: Lead, kind: str) -> bool:
            return self.approved_words(lead, kind) is not None

        for c, lead, kind in self._due_leads(today, approved if self.review_batches else None):
            key = self.review_key(lead, kind)
            if self.review_batches:
                words = self.approved_words(lead, kind)    # exactly what the founder approved, never re-written
                if words is None:
                    continue                               # waits for the founder's batch review
            else:
                words = self.render(c, lead, kind)         # campaign mode: the founder approved the template
            if not self._still_due(lead, kind, key):
                continue
            sent += self._send(lead, *words, today, kind, lead.first_message_id if kind == "follow_up" else None)
        return sent

    # -- inbox ------------------------------------------------------------------------
    def read_inbox(self, now: datetime) -> dict[str, int]:
        counts = {"lead_replies": 0, "opted_out": 0, "other": 0, "auto": 0}
        try:
            mails = self.imap.fetch_unseen()
        except EmailError as exc:
            self.errors.append(str(exc))
            return counts
        self.errors += [str(e) for e in getattr(self.imap, "read_errors", [])]
        other: list[InboundEmail] = []
        for m in mails:
            try:
                self._read_one(m, now, counts, other)
            except Exception as exc:  # the mail is already marked read: one bad one must not lose the rest
                self.errors.append(f"inbox: {type(exc).__name__}: {exc}"[:200])
                other.append(m)
        self._read_others(other, now, counts)
        return counts

    def lead_of(self, m: InboundEmail) -> Lead | None:
        """The lead an email belongs to: its address, or the email of ours it answers (a colleague often replies)."""
        lead = self.by_email(m.sender)
        if lead is None and m.in_reply_to:
            lead = next((ld for ld in self.leads.values()
                         if any(t.get("message_id") == m.in_reply_to for t in ld.touches)), None)
        return lead

    def _read_one(self, m: InboundEmail, now: datetime, counts: dict[str, int], other: list[InboundEmail]) -> None:
        lead = self.lead_of(m)
        if m.bounce:
            bounced = next((lead for lead in self.leads.values() if lead.email in m.body.lower()), None)
            if bounced is not None:
                bounced.stage = Stage.BAD_EMAIL
            counts["auto"] += 1
            return
        if lead is None:
            if not m.auto:
                other.append(m)
                counts["other"] += 1
            return
        if m.auto:
            if lead.next_on:
                lead.next_on += timedelta(days=3)          # out of office: wait a little longer
            counts["auto"] += 1
            return
        counts["lead_replies"] += 1
        lead.touches.append({"on": now.date().isoformat(), "kind": "reply", "note": m.body[:500],
                             "message_id": m.message_id})
        if any(hook(lead, m) for hook in self.reply_hooks):     # e.g. they picked one of the call times
            counts["handled"] = counts.get("handled", 0) + 1
            return
        if OPT_OUT.search(m.body) or OPT_OUT.search(m.subject):
            lead.stage, lead.reply_kind, lead.promising = Stage.OPTED_OUT, "declined", False
            lead.touches[-1]["sorted"] = "declined"
            self.gate.do_not_contact.update({lead.email, m.sender.strip().lower()})   # a colleague may answer
            counts["opted_out"] += 1
            return
        kind = self.sort_reply(m)
        lead.reply_kind, lead.touches[-1]["sorted"] = kind, kind
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "declined":                          # a polite no: close it, no job for anyone
            lead.stage, lead.next_on, lead.promising = Stage.LOST, None, False
            self.events.publish(Event(type="lead.declined", source="outreach", payload={"lead": lead.id}))
            return
        lead.stage = Stage.REPLIED
        lead.promising = kind in ("wants_call", "interested")
        self._hand_over(lead, m, kind)

    def _read_others(self, other: list[InboundEmail], now: datetime, counts: dict[str, int]) -> None:
        """People who aren't leads: a new inquiry becomes one, the rest is told to the founder."""
        rest = []
        for m in other:
            if self.is_inquiry(m):
                domain = m.sender.split("@")[-1]
                lead, _ = self.add_lead(domain, m.sender, "inbound", f"They wrote to us first: {m.subject[:120]}",
                                        source="inbox", contact_name=m.sender_name)
                if lead is not None:
                    lead.stage, lead.reply_kind, lead.promising = Stage.REPLIED, "interested", True
                    lead.touches.append({"on": now.date().isoformat(), "kind": "reply", "note": m.body[:500],
                                         "message_id": m.message_id})
                    self._hand_over(lead, m)
                    counts["inquiries"] = counts.get("inquiries", 0) + 1
                    continue
            rest.append(m)
        if rest:
            lines = [f"- {m.sender_name or m.sender}: {m.subject[:70]}" for m in rest[:8]]
            self.tell_founders("New emails in the outreach inbox (not from leads):\n" + "\n".join(lines))

    def is_inquiry(self, m: InboundEmail) -> bool:
        """Someone writing to us first about working together, supporting us, or featuring us."""
        if self.router is None:
            return False
        res = self.router.call("classify", Sensitivity.CONFIDENTIAL, {"messages": [
            {"role": "system", "content": "Is this email from a person or organisation interested in working with, "
                                          f"supporting, inviting or featuring a {self.brand.short}? "
                                          "Reply with one word: inquiry, newsletter, spam or other."},
            {"role": "user", "content": f"Subject: {m.subject}\n\n{m.body[:1500]}"}], "max_tokens": 5},
            priority=Priority.BATCH)
        return isinstance(res, CallResult) and isinstance(res.output, str) and \
            res.output.strip().lower().startswith("inquiry")

    def sort_reply(self, m: InboundEmail) -> str:
        """declined, not_now, question, wants_call or interested. A free model sorts it; plain rules if none."""
        if self.router is not None:
            res = self.router.call("classify", Sensitivity.CONFIDENTIAL, {"messages": [
                {"role": "system", "content": SORT_PROMPT},
                {"role": "user", "content": f"Subject: {m.subject}\n\n{m.body[:1500]}"}], "max_tokens": 5},
                priority=Priority.BATCH)
            if isinstance(res, CallResult) and isinstance(res.output, str):
                word = res.output.strip().lower().strip(".!\"' ").replace("-", "_").replace(" ", "_")
                if word in REPLY_KINDS:
                    return word
        body = f"{m.subject}\n{m.body}"
        if NOT_NOW.search(body):
            return "not_now"
        if DECLINE.search(body):
            return "declined"
        if WANTS_CALL.search(m.body):
            return "wants_call"
        if "?" in m.body:
            return "question"
        return "interested"

    def draft_reply(self, lead: Lead, m: InboundEmail) -> str:
        fallback = (f"Hi {lead.contact_name.split()[0] if lead.contact_name else 'there'},\n\nThank you for "
                    "getting back to us. [Answer their question here.]\n\nWarm regards,\n" + self.brand.signoff)
        if self.router is None:
            return fallback
        res = self.router.call("draft", Sensitivity.CONFIDENTIAL, {"messages": [
            {"role": "system", "content": f"Draft a short, warm reply for {self.org_name} "
                                          f"({self.brand.short}). Answer only what you can from the "
                                          "thread; put [brackets] where a person must add facts. No promises "
                                          "of dates, money or numbers. Under 120 words."},
            {"role": "user", "content": f"Our email:\n{lead.touches[0].get('note', '') if lead.touches else ''}\n\n"
                                        f"Their reply:\n{m.body[:1500]}"}], "max_tokens": 300},
            priority=Priority.INTERACTIVE)
        if isinstance(res, CallResult) and isinstance(res.output, str) and clean_email_body(res.output):
            return clean_email_body(res.output)
        return fallback

    def _hand_over(self, lead: Lead, m: InboundEmail, kind: str = "interested") -> None:
        why = {"not_now": "They said not now; a kind reply keeps the door open.",
               "question": "They asked a question before deciding: answer it and keep it moving.",
               "wants_call": "They want a call. Tell me when you're free and I'll draft the reply with a time.",
               }.get(kind, "They replied to our outreach. This is a warm lead: you take it from here.")
        h = Handoff(
            title=f"Reply to {lead.contact_name or lead.email} at {lead.org}",
            why=why,
            steps=["Open the outreach Gmail and find their email (search for the organisation name).",
                   "Read their message (copied below).",
                   "Copy the draft reply, fill in anything in [brackets], and send it from Gmail.",
                   "Tap Done. Tell me in chat if they agree to something, and I'll record it."],
            needs="leads.handle", source=f"lead:{lead.id}",
            copy=[["Their message", m.body[:1500]], ["Draft reply", self.draft_reply(lead, m)]],
            link="https://mail.google.com/", due=datetime.now(timezone.utc).date() + timedelta(days=2))
        h, people = self.handoffs.create(h)
        self.notify_handoff(h, people)

    def on_handoff_done(self, e: Event) -> None:
        src = str(e.payload.get("source", ""))
        if src.startswith("lead:"):
            lead = self.leads.get(src.split(":", 1)[1])
            if lead is not None and lead.stage is Stage.REPLIED:
                lead.stage, lead.owner = Stage.WITH_HUMAN, e.payload.get("by")

    # -- reporting ----------------------------------------------------------------------
    def funnel(self, department: str | None = None) -> dict[str, int]:
        """The founder's numbers: sent, replied, declined, in conversation, promising, ready for a call."""
        leads = [ld for ld in self.leads.values()
                 if department is None or (self.department_of(ld) or "other") == department]
        live = (Stage.REPLIED, Stage.WITH_HUMAN, Stage.MEETING)
        return {"leads": len(leads),
                "sent": sum(1 for ld in leads if any(t["kind"] == "email" for t in ld.touches)),
                "replied": sum(1 for ld in leads if ld.reply_kind),
                "declined": sum(1 for ld in leads if ld.reply_kind == "declined"),
                "in_conversation": sum(1 for ld in leads if ld.reply_kind and ld.stage in live),
                "promising": sum(1 for ld in leads if ld.promising and ld.stage in live),
                "ready_for_call": sum(1 for ld in leads if ld.reply_kind == "wants_call" and ld.stage in
                                      (Stage.REPLIED, Stage.WITH_HUMAN)),
                "meetings": sum(1 for ld in leads if ld.stage is Stage.MEETING),
                "won": sum(1 for ld in leads if ld.stage is Stage.WON)}

    def promising_leads(self, department: str | None = None) -> list[Lead]:
        live = (Stage.REPLIED, Stage.WITH_HUMAN, Stage.MEETING)
        leads = [ld for ld in self.leads.values() if ld.promising and ld.stage in live
                 and (department is None or (self.department_of(ld) or "other") == department)]
        return sorted(leads, key=lambda ld: (ld.reply_kind != "wants_call", ld.org.lower()))

    def pipeline_counts(self) -> dict[str, int]:
        counts = {s.value: 0 for s in Stage}
        for lead in self.leads.values():
            counts[lead.stage.value] += 1
        return counts


def funnel_words(f: dict[str, int]) -> str:
    """'3,000 sent, 200 replied, 170 declined, 30 in conversation, 5 promising (2 ready for a call), 1 meeting'."""
    if not f.get("leads"):
        return "no leads yet"
    if not f.get("sent"):
        return f"{f['leads']:,} leads found, none emailed yet"
    out = (f"{f['sent']:,} sent, {f['replied']:,} replied, {f['declined']:,} declined, "
           f"{f['in_conversation']:,} in conversation, {f['promising']:,} promising "
           f"({f['ready_for_call']:,} ready for a call)")
    if f.get("meetings"):
        out += f", {f['meetings']} meeting{'s' if f['meetings'] != 1 else ''}"
    if f.get("won"):
        out += f", {f['won']} won"
    return out
