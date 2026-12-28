"""Wires the growth departments (outreach, opportunities) and hand-offs into the organisation.

Chat commands (team members with the right role):
  lead: Org | email | kind | why they fit | contact name (optional)
  campaign: name | audience kind | goal
  opportunity: https://...                     (read a page and suggest what fits)
  leads                                        (pipeline counts)
  jobs                                         (your open hand-offs, re-sent with buttons)
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from app.channels.email import ImapReader, SmtpSender
from app.channels.ledger import SendLedger
from app.core.events import Event
from app.core.facts import Fact, Sensitivity, Status
from app.departments.opportunities import Opportunities, Opportunity, OppStatus
from app.departments.outreach import Campaign, CampaignStatus, Lead, Outreach, Stage
from app.departments.scout import extract_items, fetch_text
from app.workflows.handoffs import Handoff, HandoffDesk, HandoffStatus, card_buttons, card_text
from app.workflows.scheduler import Job

LEAD_EXTRACT = """List organisations on this page that could support or partner with ORGANISATION
(CSR teams, foundations, companies, schools, institutes, media).
Only include ones with a contact email shown on the page. For each: {"org", "email", "kind"
(csr|foundation|brand|school|institute|media|ngo|other), "contact_name" (or null), "why" (one line, from the page)}."""


# -- persistence codecs ---------------------------------------------------------------------
def handoff_from(d: dict) -> Handoff:
    return Handoff(title=d["title"], why=d["why"], steps=list(d["steps"]), needs=d["needs"], source=d["source"],
                   copy=[list(x) for x in d.get("copy", [])], link=d.get("link"), due=d.get("due"),
                   status=HandoffStatus(d["status"]), owner=d.get("owner"), done_by=d.get("done_by"),
                   note=d.get("note", ""), nudges=d.get("nudges", 0), created_at=d["created_at"], id=d["id"])


def lead_from(d: dict) -> Lead:
    return Lead(org=d["org"], email=d["email"], kind=d["kind"], why_fit=d["why_fit"], source=d["source"],
                contact_name=d.get("contact_name", ""), campaign_id=d.get("campaign_id"), stage=Stage(d["stage"]),
                touches=list(d.get("touches", [])), follow_ups=d.get("follow_ups", 0), next_on=d.get("next_on"),
                owner=d.get("owner"), reply_kind=d.get("reply_kind", ""), promising=d.get("promising", False),
                proposed_slots=list(d.get("proposed_slots", [])), meeting_at=d.get("meeting_at"), id=d["id"])


def campaign_from(d: dict) -> Campaign:
    return Campaign(name=d["name"], goal=d["goal"], audience=d["audience"],
                    department=d.get("department", ""), subject=d.get("subject", ""),
                    body=d.get("body", ""), follow_up_1=d.get("follow_up_1", ""), follow_up_2=d.get("follow_up_2", ""),
                    status=CampaignStatus(d["status"]), daily_cap=d.get("daily_cap", 10),
                    request_id=d.get("request_id"), id=d["id"])


def opportunity_from(d: dict) -> Opportunity:
    return Opportunity(name=d["name"], kind=d["kind"], url=d["url"], deadline=d.get("deadline"),
                       eligibility=d["eligibility"], why=d["why"], source=d["source"],
                       needs_registration=d.get("needs_registration", False), fit=d.get("fit", 5),
                       status=OppStatus(d["status"]), request_id=d.get("request_id"),
                       pack=[list(x) for x in d.get("pack", [])], id=d["id"])


def org_context(org, department: str | None = None) -> str:
    """What every department may say about Anantam: settings plus verified facts only, then what the departments learn
    from (ADR-0031): the founder's approved rules for this department, the latest numbers, acknowledged critic notes,
    goal outcomes and recent meeting notes, within a token budget."""
    facts = [f for f in org.facts.all() if org.facts.is_current(f.id) and f.status is Status.VERIFIED
             and f.sensitivity in (Sensitivity.PUBLIC, Sensitivity.INTERNAL)]
    counts = [f for f in facts if f.kind == "participant_count"]
    lines = [f"About {org.settings.org_name}: {org.settings.about}.",
             f"Registered organisation: {'yes' if org.opportunities and org.opportunities.registered else 'not yet'}.",
             f"Verified sessions recorded: {len(counts)}; students reached (sum of confirmed counts): "
             f"{sum(int(f.value) for f in counts)}."]
    programme = org.facts.current("org:anantam", "programme")
    if programme is not None and programme.status is Status.VERIFIED:
        lines.append(f"The programme now (from the founder): {str(programme.value)[:1200]}")
    shared = ("decision", "strategy", "partnership")
    lines += [f"- {f.kind}: {str(f.value)[:300]}" for f in facts if f.kind in shared][-10:]
    from app.pa.recall import preference_lines
    prefs = preference_lines(org)
    if prefs:
        lines += ["Standing preferences from the founder (always follow these):", *prefs]
    report = getattr(org, "latest_social_report", None)
    if report:
        lines.append("Latest social media report:\n" + report)
    if getattr(org, "learning", None) is not None:
        from app.wiring_learning import learning_context
        learned = learning_context(org, department)
        if learned:
            lines.append(learned)
    return "\n".join(lines)


def pitch_context(org, department: str | None = None) -> str:
    """org_context plus the confirmed track record: for stories, pitches, applications and advice. Captions about
    one session don't get it, so an old number can't slip into today's post."""
    past = org.track_record.context()
    return org_context(org, department) + (f"\n\n{past}" if past else "")


def attach_growth(org, env: dict[str, str]) -> None:
    org.handoffs = HandoffDesk(org.access, org.audit, org.events)

    def notify_handoff(h: Handoff, people: list[str], media: list[str] | None = None) -> None:
        for person in people:
            if not org.chat_ids(person):
                continue                          # the job is already on their screen, with its text to copy
            org.message(person, card_text(h), card_buttons(h), media=media)
            for label, text in h.copy:
                org.message(person, f"{label}:\n\n{text}")

    org.notify_handoff = notify_handoff
    # Any mail provider on Anantam's own domain (Google Workspace, Zoho, ...): servers come from settings.
    smtp_host = env.get("OUTREACH_SMTP_HOST") or "smtp.gmail.com"
    smtp_port = int(env.get("OUTREACH_SMTP_PORT") or 465)
    imap_host = env.get("OUTREACH_IMAP_HOST") or "imap.gmail.com"
    from_name = env.get("OUTREACH_FROM_NAME") or None
    smtp = SmtpSender(env.get("OUTREACH_EMAIL") or "", env.get("OUTREACH_APP_PASSWORD") or "",
                      host=smtp_host, port=smtp_port, from_name=from_name)
    imap = ImapReader(env.get("OUTREACH_EMAIL") or "", env.get("OUTREACH_APP_PASSWORD") or "", host=imap_host)
    # OUTREACH_MAILBOXES: "address:password" (shared) or "department=address:password" (that department's own)
    extra, owners = [], {}
    for item in (env.get("OUTREACH_MAILBOXES") or "").split(","):
        if ":" not in item:
            continue
        dept, _, box = item.strip().partition("=") if "=" in item.split(":", 1)[0] else ("", "", item.strip())
        addr, pw = box.rsplit(":", 1)
        extra.append((addr.strip(), pw.strip()))
        if dept.strip():
            owners[addr.strip()] = dept.strip().lower()
    if extra:                                   # several mailboxes: rotate, each with its own warm-up
        from app.channels.email import MailboxPool
        from app.departments.growth import capacity as ramp_capacity
        senders = [smtp] + [SmtpSender(a, p, host=smtp_host, port=smtp_port, from_name=from_name)
                            for a, p in extra]
        readers = [imap] + [ImapReader(a, p, host=imap_host) for a, p in extra]
        pool = MailboxPool(senders, readers, lambda first, today: ramp_capacity(1, first, today))
        pool.owners = owners
        if org.journal is not None:
            for d in org.journal.records("mailboxes"):
                pool.first_send.update(d.get("first_send", {}))
                pool.sent_today.update({k: tuple(v) for k, v in d.get("sent_today", {}).items()})
        org.savers.append(lambda journal: journal.put_record("mailboxes", "pool", {
            "first_send": pool.first_send, "sent_today": pool.sent_today}))
        smtp = imap = pool
    org.outreach = Outreach(gate=org.gate, desk=org.desk, handoffs=org.handoffs, lane=org.lane, events=org.events,
                            router=org.router, smtp=smtp, imap=imap, notify_card=org.notify_card,
                            notify_handoff=notify_handoff, tell_founders=org.tell_founders,
                            org_name=org.settings.org_name, brand=org.settings)
    org.opportunities = Opportunities(
        router=org.router, lane=org.lane, desk=org.desk, handoffs=org.handoffs, events=org.events,
        notify_card=org.notify_card, notify_handoff=notify_handoff, context=lambda: pitch_context(org, "opportunities"),
        org_name=org.settings.org_name, brand=org.settings, registered=env.get("ANANTAM_REGISTERED") == "1",
        sources=[u.strip() for u in (env.get("OPPORTUNITY_SOURCES") or "").split(",") if u.strip()])
    org.lead_sources = [u.strip() for u in (env.get("LEAD_SOURCES") or "").split(",") if u.strip()]

    from app.wiring_track_record import attach_track_record
    attach_track_record(org, env)

    ev = org.events
    ev.subscribe("approval.approved", org.outreach.on_approved)
    ev.subscribe("approval.approved", org.opportunities.on_approved)
    ev.subscribe("approval.rejected", org.opportunities.on_rejected)
    ev.subscribe("handoff.done", org.outreach.on_handoff_done)
    ev.subscribe("handoff.done", org.opportunities.on_handoff_done)

    # -- restore ---------------------------------------------------------------------
    j = org.journal
    org.outreach.ledger = SendLedger(j)
    if j is not None:
        for d in j.records("handoff"):
            h = handoff_from(d)
            org.handoffs.items[h.id] = h
        for d in j.records("campaign"):
            c = campaign_from(d)
            org.outreach.campaigns[c.id] = c
            if c.status is CampaignStatus.APPROVED:
                org.gate.approved_campaigns.add(c.id)
        for d in j.records("lead"):
            lead = lead_from(d)
            org.outreach.leads[lead.id] = lead
        for d in j.records("opportunity"):
            o = opportunity_from(d)
            org.opportunities.items[o.id] = o
        for d in j.records("gate"):
            org.gate.do_not_contact.update(d.get("do_not_contact", []))

    def save(journal) -> None:
        for h in org.handoffs.items.values():
            journal.put_record("handoff", h.id, h)
        for c in org.outreach.campaigns.values():
            journal.put_record("campaign", c.id, c)
        for lead in org.outreach.leads.values():
            journal.put_record("lead", lead.id, lead)
        for o in org.opportunities.items.values():
            journal.put_record("opportunity", o.id, o)
        journal.put_record("gate", "state", {"do_not_contact": sorted(org.gate.do_not_contact)})

    org.savers.append(save)

    # -- scheduled jobs ------------------------------------------------------------------
    def run_and_deliver(fn):
        def job(now):
            fn(now)
            org.deliver()
        return job

    def nudges(now):
        for h in org.handoffs.due_nudges(now):
            h.nudges += 1
            people = [h.owner] if h.owner else org.access.holders(h.needs)
            for person in people:
                org.message(person, "Reminder. " + card_text(h), card_buttons(h))

    def scout_leads(now):
        found = 0
        lead_extract = LEAD_EXTRACT.replace("ORGANISATION", org.settings.about)
        for url in org.lead_sources:
            try:
                text = fetch_text(url)
            except Exception as exc:  # network or HTTP error: try the next source
                org.outreach.errors.append(f"{url}: {type(exc).__name__}")
                continue
            for item in extract_items(org.router, lead_extract, text):
                lead, _ = org.outreach.add_lead(str(item.get("org") or ""), str(item.get("email") or ""),
                                                str(item.get("kind") or "other"), str(item.get("why") or ""),
                                                source=url, contact_name=str(item.get("contact_name") or ""))
                found += lead is not None
        if found:
            org.tell_founders(f"Lead scout: {found} new leads found. They'll be contacted only through a campaign "
                              "you approve. Send 'leads' to see the pipeline.")

    sched = org.scheduler
    # The morning email send is one step: growth_daily (wiring_engine, 10:41) sets the caps, then sends once.
    sched.add(Job("inbox", time(0, 0), run_and_deliver(org.outreach.read_inbox), every=timedelta(minutes=20)))
    sched.add(Job("handoff_nudges", time(17, 13), run_and_deliver(nudges)))
    sched.add(Job("opportunity_scout", time(11, 23), run_and_deliver(org.opportunities.scout), weekday=2))
    sched.add(Job("opportunity_expire", time(0, 41), lambda now: org.opportunities.expire(now.date())))
    sched.add(Job("lead_scout", time(11, 47), run_and_deliver(scout_leads), weekday=1))

    org.dispatcher.handlers.append(lambda person, msg, text: chat_command(org, person, msg, text))
    from app.wiring_media import attach_media
    attach_media(org, env)
    from app.wiring_tokens import attach_tokens
    attach_tokens(org, env)
    from app.wiring_consent import apply_consents, attach_consent
    attach_consent(org)
    from app.wiring_erasure import attach_erasure
    attach_erasure(org)                # a guardian's withdrawal: erase everything about one participant (ADR-0027)
    org.apply_consents = lambda: apply_consents(org)
    from app.wiring_context import attach_context
    attach_context(org)
    from app.wiring_analyst import attach_analyst
    attach_analyst(org, env)
    from app.wiring_dev import attach_dev
    attach_dev(org, lambda: pitch_context(org, "critic"))
    from app.pa.persona import address, parse_addresses
    org.addresses = parse_addresses(env.get("PA_ADDRESS"))
    # How A.R.T.H.U.R. addresses people: PA_ADDRESS, else "sir" for founders (founder's wish), else first name.
    founder_roles = {p.strip().lower() for p, _, role in
                     (i.partition("=") for i in (env.get("TEAM_ROLES") or "").split(",")) if role.strip() == "founder"}
    # Only the real founder(s) by role, not an acting founder holding founder access for a while.
    org.address = lambda p: address(p, {**{f: "sir" for f in founder_roles}, **org.addresses})
    from app.wiring_brain import attach_brain
    attach_brain(org)
    from app.wiring_team import attach_team
    attach_team(org)
    from app.wiring_accounts import attach_accounts
    attach_accounts(org)
    from app.wiring_ops import attach_ops
    attach_ops(org)
    from app.wiring_wins import attach_wins
    attach_wins(org, env)
    from app.wiring_revise import attach_revisions
    attach_revisions(org)
    from app.wiring_personal import attach_personal
    attach_personal(org)
    from app.wiring_engine import attach_engine
    attach_engine(org, env, lambda: pitch_context(org, "outreach"))
    from app.wiring_partnerships import attach_partnerships
    attach_partnerships(org, lambda: pitch_context(org, "partnerships"))
    from app.wiring_calls import attach_calls
    attach_calls(org)
    from app.wiring_trends import attach_trends
    social_context = attach_trends(org, lambda: org_context(org, "social"))
    from app.wiring_planner import attach_planner
    attach_planner(org, social_context)
    from app.wiring_autonomy import attach_autonomy
    attach_autonomy(org)
    from app.wiring_watchdog import attach_watchdog
    attach_watchdog(org, env)
    from app.wiring_email_review import attach_email_review
    attach_email_review(org, env)

    # Claude writes the posts when the lane is set up (founder's rule); free models are the fallback.
    writer = (env.get("SOCIAL_WRITER") or ("claude" if env.get("LANE_TOKEN") else "free")).lower()
    if writer == "claude":
        org.social.lane = org.lane
        org.social.context_extra = social_context
        org.lane.on_result("social.caption", lambda job: (org.social.on_caption(job), org.deliver()))
        if org.journal is not None:
            for d in org.journal.records("social_waiting"):
                org.social.waiting.update(d.get("map", {}))
        org.savers.append(lambda journal: journal.put_record("social_waiting", "map", {"map": org.social.waiting}))

        def caption_timeouts(now):
            if org.social.expire_waiting(now):
                org.deliver()

        org.scheduler.add(Job("caption_timeout", time(0, 0), caption_timeouts, every=timedelta(hours=1)))
    from app.wiring_post_requests import attach_post_requests
    attach_post_requests(org, env, lambda: pitch_context(org, "social"))
    # Every free-model path follows the founder's preferences and learned rules too, not only Claude's (ADR-0031).
    from app.wiring_learning import guidance
    org.social.guidance = lambda: guidance(org, "social")
    org.strategist.context_extra = lambda: pitch_context(org, "strategist")
    org.strategist.results = lambda now: strategist_results(org, now)
    org.strategist.backlog = lambda: [f"[{b.department}] {b.text}" for b in org.open_backlog()
                                      if b.department in ("strategy", "social", "outreach", "partnerships",
                                                          "opportunities")]

    def considered(job) -> None:
        for b in org.open_backlog():                      # read by the strategist this week: off the list
            if f"[{b.department}] {b.text}" in job.context:
                b.status = "used"
    org.strategist.on_considered = considered


def strategist_results(org, now: datetime) -> str:
    """Results over the strategist's longer look-back (90 days), as numbers, with the email funnels."""
    results = getattr(org, "results", None)
    if results is None:
        return ""
    from app.departments.results import LOOKBACK
    leads = list(org.outreach.leads.values()) if org.outreach is not None else []
    m = results.measure(leads, now - LOOKBACK, now + timedelta(days=1))
    if not any(v for v in m.values()):
        return ""
    return (f"Results in the last {LOOKBACK.days} days: " + ", ".join(f"{k} {v}" for k, v in m.items() if v)
            + ". (Email opens are not tracked.)")


def _split(rest: str, n: int) -> list[str]:
    parts = [p.strip() for p in (rest.split("|") if "|" in rest else rest.split(",", n - 1))]
    return parts + [""] * (n - len(parts))


def chat_command(org, person: str, msg, text: str) -> str | None:
    hd, out, opp, access = org.handoffs, org.outreach, org.opportunities, org.access
    if msg.button_reply:
        reply = hd.handle_button(person, msg.button_reply)
        if reply is not None and reply.startswith("What's in the way"):
            org.dispatcher.expect(person, "cant_reason")
        return reply
    if org.dispatcher.expecting(person, "cant_reason"):
        note = hd.handle_note(person, text)
        if note is not None:
            org.dispatcher.last_question.pop(person, None)
            return note
    low = text.lower()
    if low in ("jobs", "my jobs", "/jobs"):
        mine = hd.for_person(person)
        if not mine:
            return "Nothing waiting for you."
        for h in mine[:5]:
            org.message(person, card_text(h), card_buttons(h))
        return f"{len(mine)} job(s) for you. Cards re-sent above."
    if low in ("leads", "/leads"):
        if not access.can(person, "leads.view") and not access.can(person, "outreach.view"):
            return None
        c = out.pipeline_counts()
        return ("Leads: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in c.items() if v)) if any(c.values()) \
            else "No leads yet."
    if low.startswith(("won:", "lost:", "lead note:")):
        if not access.can(person, "leads.handle"):
            return "Only people who handle leads can update them."
        verb, _, rest = text.partition(":")
        name, _, note = rest.partition("|")
        key = name.strip().lower()
        matches = [ld for ld in out.leads.values() if key and (key in ld.org.lower() or key == ld.email)]
        if len(matches) != 1:
            return ("Which lead? " + ", ".join(ld.org for ld in matches[:5])) if matches else \
                "I couldn't find that lead. Use the organisation name as it appears in 'leads'."
        lead = matches[0]
        today = datetime.now(timezone.utc).date().isoformat()
        verb = verb.strip().lower()
        if verb == "lead note":
            before = {"id": lead.id, "stage": lead.stage.value, "owner": lead.owner, "touches": len(lead.touches) + 1}
            lead.touches.append({"on": today, "kind": "note", "note": note.strip()[:500]})
            org.undo.did(person, "lead", f"note on {lead.org}", **before)
            return f"Noted on {lead.org}."
        before = {"id": lead.id, "stage": lead.stage.value, "owner": lead.owner, "touches": len(lead.touches) + 1}
        lead.stage = Stage.WON if verb == "won" else Stage.LOST
        lead.owner = lead.owner or person
        lead.touches.append({"on": today, "kind": verb, "note": note.strip()[:500]})
        if verb == "won":
            f = org.facts.add(Fact(subject=f"org:{lead.org}", kind="partnership",
                                   value=f"{lead.org} ({lead.kind}) agreed to work with Anantam"
                                   + (f": {note.strip()}" if note.strip() else ""),
                                   source=f"lead:{lead.id}", writer=person, sensitivity=Sensitivity.INTERNAL))
            f = org.facts.verify(f.id, by=person, human=True)
            org.undo.did(person, "lead", f"{lead.org} marked as won", fact=f.id, **before)
            org.events.publish(Event(type="lead.won", source="outreach", payload={"lead": lead.id}))
            return f"Brilliant. {lead.org} recorded as won; the strategist and future pitches can now mention it."
        org.undo.did(person, "lead", f"{lead.org} marked as lost", **before)
        return f"{lead.org} marked as lost. They won't be contacted again by this campaign."
    if low.startswith("lead:"):
        if not access.can(person, "leads.handle"):
            return "Only people who handle leads can add them."
        org_name, email_addr, kind, why, contact = _split(text[5:], 5)
        lead, reply = out.add_lead(org_name, email_addr, kind, why, source=f"chat:{person}", contact_name=contact)
        if lead is not None:
            org.undo.did(person, "lead", f"lead added: {lead.org}", id=lead.id, added=True)
        if lead is not None and lead.stage is Stage.FOUND:
            reply += f" No approved campaign for '{lead.kind}' leads yet, so nothing is sent."
        return reply
    if low.startswith("campaign:"):
        if not access.can(person, "outreach.approve_campaign"):
            return "Only someone who approves campaigns can start one."
        name, audience, goal = _split(text[9:], 3)
        if not (name and audience and goal):
            return "Format: campaign: name | audience (csr, school, brand, foundation, media) | goal"
        out.propose_campaign(name, goal, audience, pitch_context(org, "outreach"))
        if org.write_plain():
            return ("No Claude is connected, so I wrote a plain version by rules. The email and both follow-ups are on "
                    "the approval card; read it closely, because nothing is sent until you approve it.")
        org.save_state()
        return ("Claude will write it on the next lane run (your Claude Code). You'll get the full email and "
                "follow-ups to approve before anything is sent.")
    if low.startswith("opportunity:"):
        url = text.split(":", 1)[1].strip()
        if not url.startswith("https://"):
            return "Send it as: opportunity: https://..."
        found = opp.from_url(url, datetime.now(timezone.utc))
        for o in found:
            opp.suggest(o)
        return f"Read the page: {len(found)} opportunit{'y' if len(found) == 1 else 'ies'} found." if found else \
            "I couldn't find an open opportunity on that page (or no AI route is available right now)."
    return None
