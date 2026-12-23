"""Builds the whole organisation from settings and the server's environment.

TEAM_IDS   comma list of chat ids to people:   "telegram:123=dhruva,whatsapp:9199...=dhruva"
TEAM_ROLES comma list of people to templates:  "dhruva=founder,asha=social_media_lead"
The first founder in TEAM_ROLES is bootstrapped; everyone else is granted by that founder.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from collections import Counter
from datetime import datetime, time, timedelta

from app.access.permissions import TEMPLATES, AccessControl
from app.channels.model import Outbox
from app.channels.senders import Button, SendError, TelegramSender, WhatsAppSender
from app.config import Settings
from app.core.events import AuditLog, EventLog
from app.core.facts import ClaimLevel, FactStore, Status
from app.core.journal import Journal
from app.departments.outreach import REPLY_LABEL, funnel_words
from app.departments.scheduling import slot_words
from app.departments.social import SocialDepartment
from app.departments.strategist import Proposal, Strategist
from app.gate.outbound import Gate, OutboundAction
from app.pa.brief import BriefData, compose
from app.pa.dispatcher import IST, Dispatcher
from app.pa.notices import Notice, Notices
from app.pa.reminders import Activity, ActivityStatus, due_reminders, reminder_text
from app.router.policy import Router
from app.workflows.approvals import ApprovalDesk, ApprovalRequest, ApprovalStatus, action_label, card_buttons, card_text
from app.workflows.lane import ClaudeLane, JobStatus, LaneJob
from app.workflows.scheduler import Job, Scheduler

DOCUMENT_TYPES = (".ics", ".pdf", ".csv", ".txt")      # sent as files, not as photos


def activity_from(d: dict) -> Activity:
    return Activity(description=d["description"], on=d["on"], status=ActivityStatus(d["status"]),
                    reminders_sent=d.get("reminders_sent", 0), muted=d.get("muted", False),
                    history=list(d.get("history", [])), id=d["id"])


def lane_job_from(d: dict) -> LaneJob:
    from app.core.facts import Sensitivity
    return LaneJob(kind=d["kind"], instructions=d["instructions"], context=d["context"],
                   sensitivity=Sensitivity(d["sensitivity"]), created_at=d["created_at"],
                   status=JobStatus(d["status"]), claimed_at=d.get("claimed_at"), result=d.get("result"),
                   id=d["id"], done_by=d.get("done_by", ""), written_by=d.get("written_by", "Claude lane"))


def approval_from(d: dict) -> ApprovalRequest:
    a = dict(d["action"])
    a["fact_claims"] = {k: ClaimLevel(v) for k, v in a.get("fact_claims", {}).items()}
    return ApprovalRequest(action=OutboundAction(**a), draft=d["draft"], drafted_by=d["drafted_by"],
                           needs=d["needs"], status=ApprovalStatus(d["status"]), decided_by=d.get("decided_by"),
                           note=d.get("note", ""), media=list(d.get("media", [])), created_at=d["created_at"],
                           replaces=d.get("replaces", ""), id=d["id"])


def parse_pairs(raw: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in (raw or "").split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def build_access(roles: dict[str, str]) -> AccessControl:
    access = AccessControl()
    founders = [p for p, t in roles.items() if t == "founder"]
    if not founders:
        return access                       # nobody can approve anything until a founder is named
    first = founders[0]
    access.bootstrap_founder(first)
    for person, template in roles.items():
        if person != first and template in TEMPLATES:
            access.apply_template(person, template, first)
    return access


@dataclass
class Org:
    settings: Settings
    facts: FactStore
    events: EventLog
    audit: AuditLog
    access: AccessControl
    gate: Gate
    desk: ApprovalDesk
    router: Router | None
    dispatcher: Dispatcher
    social: SocialDepartment
    outbox: Outbox = field(default_factory=Outbox)
    senders: dict = field(default_factory=dict)          # channel -> sender with .send(to, text, buttons)
    delivery_errors: list[str] = field(default_factory=list)
    journal: Journal | None = None
    scheduler: Scheduler = field(default_factory=Scheduler)
    lane: ClaudeLane = field(default_factory=ClaudeLane)
    strategist: Strategist | None = None
    handoffs: object | None = None           # app.workflows.handoffs.HandoffDesk
    outreach: object | None = None           # app.departments.outreach.Outreach
    opportunities: object | None = None      # app.departments.opportunities.Opportunities
    savers: list = field(default_factory=list)
    studio: object | None = None             # app.wiring_studio.StudioDesk
    notices: Notices = field(default_factory=Notices)     # for people with no chat linked
    work: object | None = None               # app.workflows.work.WorkBoard

    def tell_founders(self, text: str) -> None:
        for person in self.founders():
            self.message(person, text)

    # -- people ---------------------------------------------------------------
    def founders(self) -> list[str]:
        return self.access.holders("decisions.founder")

    def message(self, person: str, text: str, buttons: list | None = None,
                media: list | None = None) -> tuple[str, str] | None:
        ids = self.chat_ids(person)
        if not ids:
            self.notices.add(person, text, buttons)          # shown on the screens until read
            return None
        channel, chat_id = ids[0]
        self.outbox.send(channel, chat_id, text, buttons, media=media)
        return channel, chat_id

    # -- scheduled jobs -------------------------------------------------------------
    def brief_data(self, person: str, now: datetime) -> BriefData:
        since = now - timedelta(days=1)
        reqs = list(self.desk.requests.values())
        decisions = [f"{action_label(r.action)}: {(r.draft.splitlines() or [''])[0][:70]}" for r in reqs
                     if r.status is ApprovalStatus.PENDING and self.access.can(person, r.needs)]
        published = [f"{action_label(r.action)} (approved by {r.decided_by})" for r in reqs
                     if r.status is ApprovalStatus.APPROVED and r.created_at >= since]
        moved = [f"confirmed {f.kind.replace('_', ' ')}: {f.value}" for f in self.facts.all()
                 if f.status is Status.VERIFIED and f.recorded_at >= since and self.facts.is_current(f.id)
                 and f.kind in ("participant_count", "decision", "commitment")]
        queued = len(self.router.queue) if self.router is not None else 0
        live = self.router is not None and any(r.available and not r.paid and r.provider not in ("core_cpu", "worker")
                                               for r in self.router.routes.values())
        today = now.astimezone(IST).date()
        deadlines = []
        if self.opportunities is not None:
            deadlines += [f"{o.name}: closes {o.deadline:%a %d %b}" for o in self.opportunities.items.values()
                          if o.deadline and 0 <= (o.deadline - today).days <= 3
                          and o.status.value in ("suggested", "preparing", "with_person")]
        if self.handoffs is not None:
            mine = self.handoffs.for_person(person)
            deadlines += [f"Your job: {h.title}" + (f" (by {h.due:%a %d %b})" if h.due else "")
                          for h in mine if h.due is None or (h.due - today).days <= 3][:5]
        outreach = getattr(self, "outreach", None)
        if outreach is not None and self.access.can(person, "leads.handle"):
            calls = sorted((ld for ld in outreach.leads.values() if ld.meeting_at
                            and 0 <= (datetime.fromisoformat(ld.meeting_at) - now).total_seconds() <= 72 * 3600),
                           key=lambda ld: ld.meeting_at)
            deadlines[:0] = [f"Call with {ld.org}: {slot_words(datetime.fromisoformat(ld.meeting_at))}" for ld in calls]
            ask = [f"{ld.org} wants a call: tell me when you're free" for ld in outreach.leads.values()
                   if ld.reply_kind == "wants_call" and not ld.proposed_slots and not ld.meeting_at
                   and ld.stage.value in ("replied", "with_human")]
            deadlines[len(calls):len(calls)] = ask
            fresh = Counter(t.get("sorted") for ld in outreach.leads.values() for t in ld.touches
                            if t["kind"] == "reply" and t.get("sorted") and t["on"] >= since.date().isoformat())
            if fresh:
                moved.append(f"{sum(fresh.values())} new repl{'y' if sum(fresh.values()) == 1 else 'ies'} to outreach ("
                             + ", ".join(f"{n} {REPLY_LABEL.get(k, k)}" for k, n in fresh.most_common()) + ")")
            for dept in sorted({outreach.department_of(ld) or "other" for ld in outreach.leads.values()}):
                f = outreach.funnel(dept)
                if f["sent"]:
                    moved.append(f"{dept.capitalize()}: {funnel_words(f)}")
        worry = None
        waiting = self.lane.queued() if self.lane is not None else []
        if waiting:
            oldest = min(j.created_at for j in waiting)
            if now - oldest > timedelta(hours=24):
                worry = (f"{len(waiting)} job(s) have waited for your Claude lane since {oldest:%a %d %b}. "
                         "Is your PC on with the lane scheduled? Posts and pitches wait for it.")
        return BriefData(day=today, decisions=decisions, deadlines=deadlines, published=published, moved=moved,
                         worry=worry, system_mode="Full" if live else "Basic (no AI keys yet)",
                         queued_jobs=queued)

    def morning_brief(self, now: datetime) -> None:
        for person in self.founders():
            from app.pa.persona import brief_opening
            who = self.address(person) if hasattr(self, "address") else person
            data = self.brief_data(person, now)
            self.message(person, compose(data, model_available=data.system_mode == "Full",
                                       opening=brief_opening(who, now)))
            if data.decisions:
                self.dispatcher.expect(person, "show_waiting")      # "Shall I bring them up?" -> "yes"
        self.deliver()

    def send_reminders(self, now: datetime) -> None:
        today = now.astimezone(IST).date()
        due = due_reminders(self.dispatcher.activities, today)
        for a in due:
            for person in self.founders()[:1]:          # the founder who runs programmes
                sent = self.message(person, reminder_text(a))
                if sent:
                    self.dispatcher.awaiting_reminder[f"{sent[0]}:{sent[1]}"] = a.id
            a.reminders_sent += 1
        self.deliver()

    def save_state(self) -> None:
        """Persist the records whose state changes. Facts, audit and events persist as they happen."""
        if self.journal is None:
            return
        for a in self.dispatcher.activities:
            self.journal.put_record("activity", a.id, a)
        for r in self.desk.requests.values():
            self.journal.put_record("approval", r.id, r)
        for j in self.lane.jobs.values():
            self.journal.put_record("lane", j.id, j)
        self.journal.put_record("notices", "all", {"items": self.notices.items})
        for saver in self.savers:
            saver(self.journal)

    def chat_ids(self, person: str) -> list[tuple[str, str]]:
        """(channel, id) pairs for a person, Telegram first (cheaper and no 24-hour window)."""
        pairs = [tuple(k.split(":", 1)) for k, p in self.dispatcher.team.items()
                 if p == person and not k.startswith("dashboard:")]     # the dashboard's stand-in key: no sender
        return sorted(pairs, key=lambda cp: cp[0] != "telegram")

    def notify_card(self, request: ApprovalRequest, people: list[str]) -> None:
        media = getattr(self, "media", None)
        paths = [media.assets[m].postable_path for m in request.media
                 if media is not None and m in media.assets and media.assets[m].postable_path]
        for person in people:
            ids = self.chat_ids(person)
            if ids:
                channel, chat_id = ids[0]
                self.outbox.send(channel, chat_id, card_text(request), card_buttons(request), media=paths)

    def deliver(self) -> int:
        """Move the work board along, save, then send everything waiting through real senders, where configured."""
        if self.work is not None:
            self.work.advance()
        self.save_state()
        sent = 0
        waiting, self.outbox.messages = self.outbox.messages, []
        for m in waiting:
            sender = self.senders.get(m.channel)
            if sender is None:
                self.outbox.messages.append(m)          # keep it; no sender yet
                continue
            try:
                videos = [p for p in m.media if str(p).endswith(".mp4")]
                docs = [p for p in m.media if str(p).endswith(DOCUMENT_TYPES)]
                photos = [p for p in m.media if p not in videos and p not in docs]
                if photos and hasattr(sender, "send_album"):
                    sender.send_album(m.to, photos)
                for v in videos:
                    if hasattr(sender, "send_video"):
                        sender.send_video(m.to, v)
                for d in docs:
                    if hasattr(sender, "send_document"):
                        sender.send_document(m.to, d)
                sender.send(m.to, m.text, m.buttons or None)
                sent += 1
            except SendError as exc:
                self.delivery_errors.append(str(exc))
                self.outbox.messages.append(m)
                self._nudge_whatsapp(m.channel, m.to, sender)
        self._save_outbox()
        return sent

    def _save_outbox(self) -> None:
        """What could not be sent yet survives a restart (a sent message must not come back, so: after sending)."""
        if self.journal is not None:
            self.journal.put_record("outbox", "waiting", {"messages": [
                {"channel": m.channel, "to": m.to, "text": m.text, "buttons": [[b.id, b.title] for b in m.buttons],
                 "media": [str(p) for p in m.media]}
                for m in self.outbox.messages if m.channel in self.senders][-200:]})

    def _nudge_whatsapp(self, channel: str, to: str, sender) -> None:
        """Outside WhatsApp's 24-hour window only templates go through: send one approved nudge a day so the
        person replies, which reopens the window and lets the queued messages out."""
        template = getattr(self, "whatsapp_nudge_template", None)
        if channel != "whatsapp" or not template or not hasattr(sender, "send_template"):
            return
        today = datetime.now(IST).date().isoformat()
        nudged = getattr(self, "_nudged", {})
        if nudged.get(to) == today:
            return
        try:
            sender.send_template(to, template)
            nudged[to] = today
            self._nudged = nudged
        except SendError as exc:
            self.delivery_errors.append(str(exc))


def restore_basics(org: Org) -> None:
    """Counts and messages that a restart used to forget: today's sends against the daily caps, today's AI use against
    the free limits, messages not delivered yet, and notices not read yet."""
    j = org.journal
    if j is None:
        return
    for d in j.records("gate_sent"):
        org.gate.load_sent(d.get("counts", []))
    org.savers.append(lambda journal: journal.put_record("gate_sent", "counts", {"counts": org.gate.sent_counts()}))
    if org.router is not None:
        for d in j.records("ai_use"):
            org.router.quotas.load(d.get("days", []))
        org.savers.append(lambda journal: journal.put_record("ai_use", "days", {"days": org.router.quotas.dump()}))
    for d in j.records("notices"):
        org.notices.items = [Notice(**n) for n in d.get("items", [])]
    for d in j.records("outbox"):
        for m in d.get("messages", []):
            org.outbox.send(m["channel"], m["to"], m["text"], [Button(*b) for b in m["buttons"]], media=m["media"])


def build_org(settings: Settings, *, env: dict[str, str] | None = None, router: Router | None = None,
              senders: dict | None = None, journal: Journal | None = None) -> Org:
    env = dict(os.environ) if env is None else env
    if journal is None and env.get("AOS_DB_PATH"):
        journal = Journal(env["AOS_DB_PATH"])
    facts, events, audit = FactStore(), EventLog(), AuditLog()
    if journal is not None:
        facts.load(journal.facts())
        audit.load(journal.audit())
        events.load(journal.events(limit=5000))
        facts.listeners.append(journal.put_fact)
        audit.listeners.append(journal.put_audit)
        events.listeners.append(journal.put_event)
    access = build_access(parse_pairs(env.get("TEAM_ROLES")))
    gate = Gate(facts, access, audit, kill_switches=settings.kill_switches,
                caps={"post": settings.posts_daily_cap, "email": settings.outreach_daily_cap, "pitch": 10})
    desk = ApprovalDesk(gate, access, audit, events)
    if router is None and env.get("AOS_NO_ROUTER") != "1":
        from app.router.adapters import build_router
        router = build_router(settings, env=env)
    dispatcher = Dispatcher(facts, events, audit, parse_pairs(env.get("TEAM_IDS")),
                            pa_name=settings.pa_name, desk=desk)
    if journal is not None:
        dispatcher.activities.extend(activity_from(d) for d in journal.records("activity"))
        for d in journal.records("approval"):
            r = approval_from(d)
            desk.requests[r.id] = r
    org = Org(settings, facts, events, audit, access, gate, desk, router, dispatcher,
              social=None, journal=journal)  # type: ignore[arg-type]
    org.social = SocialDepartment(facts, router, desk, org.notify_card, org=settings.org_name,
                                  brand=settings)
    events.subscribe("activity.confirmed", org.social.on_activity_confirmed)
    if senders is None:
        senders = {}
        if env.get("TELEGRAM_BOT_TOKEN"):
            senders["telegram"] = TelegramSender(env["TELEGRAM_BOT_TOKEN"])
        if env.get("WHATSAPP_TOKEN") and env.get("WHATSAPP_PHONE_NUMBER_ID"):
            senders["whatsapp"] = WhatsAppSender(env["WHATSAPP_TOKEN"], env["WHATSAPP_PHONE_NUMBER_ID"])
    org.senders = senders
    restore_basics(org)
    org.whatsapp_nudge_template = env.get("WHATSAPP_NUDGE_TEMPLATE")      # an approved Meta template name
    org.strategist = Strategist(facts, org.lane, desk, org.notify_card, org=settings.org_name, about=settings.about)
    if journal is not None:
        for d in journal.records("strategist"):
            org.strategist.proposals.update({k: Proposal(**v) for k, v in d.get("proposals", {}).items()})
        org.savers.append(lambda j: j.put_record("strategist", "state", {"proposals": org.strategist.open_proposals()}))
    events.subscribe("approval.approved", org.strategist.on_approved)
    if journal is not None:
        for d in journal.records("lane"):
            j = lane_job_from(d)
            org.lane.jobs[j.id] = j
    org.scheduler.add(Job("morning_brief", time(8, 17), org.morning_brief))
    org.scheduler.add(Job("strategy_weekly", time(19, 7), lambda now: (org.strategist.weekly(now), org.save_state()),
                          weekday=6))
    org.scheduler.add(Job("reminders", time(18, 43), org.send_reminders))
    from app.wiring_growth import attach_growth
    attach_growth(org, env)
    from app.wiring_pr import attach_pr
    attach_pr(org)
    from app.wiring_studio import attach_studio
    attach_studio(org, env)
    from app.pa.recall import attach_recall
    attach_recall(org)
    from app.wiring_growth import pitch_context
    from app.wiring_work import attach_work
    attach_work(org, lambda: pitch_context(org))       # after every department: it starts and follows their work
    from app.workflows.lane_worker import build_worker
    org.lane_worker = build_worker(org, env)

    def lane_status(person: str, msg, text: str) -> str | None:
        if text.lower().strip(" ?/.") in ("lane", "lane status", "claude lane", "claude lane status"):
            return org.lane_worker.summary()
        return None
    dispatcher.handlers.append(lane_status)
    from app.wiring_away import attach_away
    attach_away(org)                   # last: it holds what reaches an away founder, after everything is wired
    if journal is not None:
        saved = journal.records("scheduler")
        if saved:
            org.scheduler.last_run.update(saved[0])
        org.scheduler.on_change = lambda last: journal.put_record("scheduler", "last_run", last)
    return org
