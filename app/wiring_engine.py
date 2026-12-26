"""Wires the growth engine (see app/departments/growth.py).

Chat (founder):
  growth                          -> active mandates and their funnel numbers
  grow                            -> run the growth review now (Claude lane)
  pause mandate <department>      /  resume mandate <department>
  meeting: <organisation> | <when>  -> record a meeting a lead agreed to; reminder the day before
"""
from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta, timezone

from app.core.events import Event
from app.core.facts import Fact, Sensitivity, Status
from app.channels.calendar import ics, write_invite
from app.channels.senders import Button
from app.departments.growth import (AUDIENCE_DESC, AUDIENCE_LABEL, DEFINED, EXPLORING, LEADS_INSTRUCTIONS,
                                    MAX_AUTO_RENEWALS, RENEW_NOTICE_DAYS, REVIEW_INSTRUCTIONS, Mandate, capacity,
                                    parse_leads, parse_mandates, renewal_check)
from app.departments.opportunities import OppStatus
from app.departments.outreach import AUDIENCE_DEPARTMENT, CampaignStatus, Stage
from app.gate.outbound import OutboundAction
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))


def mandate_from(d: dict) -> Mandate:
    return Mandate(department=d["department"], audience=d["audience"], goal=d["goal"], daily=d["daily"],
                   why=d.get("why", ""), days=d.get("days", 30), status=d["status"], request_id=d.get("request_id"),
                   campaign_ids=list(d.get("campaign_ids", [])), approved_at=d.get("approved_at"),
                   created_at=d["created_at"], id=d["id"], renewals=d.get("renewals", 0),
                   renew_noticed=d.get("renew_noticed", False), no_renew=d.get("no_renew", False))


def attach_engine(org, env: dict[str, str], context) -> None:
    mandates: dict[str, Mandate] = {}
    state = {"first_send": None, "bulk": {}}          # bulk: request id -> [opportunity ids]
    org.mandates = mandates

    if org.journal is not None:
        for d in org.journal.records("mandate"):
            m = mandate_from(d)
            mandates[m.id] = m
        for d in org.journal.records("engine"):
            fs = d.get("first_send")
            state["first_send"] = date.fromisoformat(fs) if fs else None
            state["bulk"] = d.get("bulk", {})
            state["starters_done"] = d.get("starters_done", False)

    def save(journal) -> None:
        for m in mandates.values():
            journal.put_record("mandate", m.id, m)
        journal.put_record("engine", "state", {"first_send": state["first_send"].isoformat()
                                               if state["first_send"] else None, "bulk": state["bulk"],
                                               "starters_done": state.get("starters_done", False)})

    org.savers.append(save)

    # -- positioning ------------------------------------------------------------------------------
    def stage() -> str:
        if (env.get("POSITIONING") or "").lower() == "exploring":
            return "exploring"
        p = org.facts.current("org:anantam", "programme")
        return "defined" if p is not None and p.status is Status.VERIFIED else "exploring"

    def pitch_context() -> str:
        return (EXPLORING.format(org=org.settings.org_name, about=org.settings.about) if stage() == "exploring"
                else DEFINED) + "\n\n" + context()

    org.growth_stage = stage

    def today_capacity(today: date) -> int:
        pool = org.outreach.smtp
        if hasattr(pool, "capacity"):
            return pool.capacity(today)               # each mailbox on its own warm-up ramp
        return capacity(1 if org.outreach.smtp.configured else 0, state["first_send"], today)

    # -- mandates -----------------------------------------------------------------------------------
    def propose(m: Mandate) -> Mandate | None:
        same = [x for x in mandates.values() if x.department == m.department and x.audience == m.audience
                and x.status in ("proposed", "active")]
        if any(x.status == "proposed" for x in same):
            return None                                   # one open question per department at a time
        mandates[m.id] = m
        out = org.desk.submit(OutboundAction("mandate", "growth", tier=3),
                              m.card(stage(), today_capacity(datetime.now(IST).date())), "ai:growth engine")
        if out.request is not None:
            m.request_id = out.request.id
            org.notify_card(out.request, out.notify)
        org.save_state()
        return m

    org.propose_mandate = propose

    def start_pitch(m: Mandate) -> None:
        c = org.outreach.propose_campaign(f"{m.department}: {m.goal[:60]}", m.goal, m.audience, pitch_context(),
                                          daily_cap=0, department=m.department)
        m.campaign_ids.append(c.id)

    def on_approved(e: Event) -> None:
        rid = e.payload.get("request")
        m = next((m for m in mandates.values() if m.request_id == rid), None)
        if m is not None and m.status == "proposed":
            for old in mandates.values():                 # a new mandate replaces an older one for the same aim
                if old is not m and old.status == "active" and (old.department, old.audience) == (
                        m.department, m.audience):
                    old.status = "done"
                    m.campaign_ids = list(old.campaign_ids)
            m.status, m.approved_at = "active", datetime.now(timezone.utc)
            if not m.campaign_ids:
                start_pitch(m)
            request_leads(m, min(60, m.lead_target))      # research starts now, not at tomorrow's daily run
            org.save_state()
            return
        bulk = state["bulk"].pop(rid, None)
        if bulk is not None:
            for oid in bulk:
                o = org.opportunities.items.get(oid)
                if o is not None and o.status.value in ("found", "suggested"):
                    org.opportunities.prepare(o)
            org.save_state()
        # A rewritten pitch was approved: it takes over; older pitches only finish their follow-ups.
        for m in mandates.values():
            if m.status == "active" and len(m.campaign_ids) > 1:
                new = org.outreach.campaigns.get(m.campaign_ids[-1])
                if new is not None and new.status is CampaignStatus.APPROVED:
                    for cid in m.campaign_ids[:-1]:
                        old = org.outreach.campaigns.get(cid)
                        if old is not None and old.status is CampaignStatus.APPROVED:
                            old.daily_cap = 0
                            for lead in org.outreach.leads.values():
                                if lead.campaign_id == cid and lead.stage is Stage.QUEUED:
                                    lead.campaign_id = new.id

    def on_rejected(e: Event) -> None:
        rid = e.payload.get("request")
        m = next((m for m in mandates.values() if m.request_id == rid), None)
        if m is not None and m.status == "proposed":
            m.status = "declined"
        state["bulk"].pop(rid, None)

    org.events.subscribe("approval.approved", on_approved)
    org.events.subscribe("approval.rejected", on_rejected)

    def on_programme(e: Event) -> None:
        """The founder's direction changed: every active pitch is rewritten for one-tap approval."""
        for m in mandates.values():
            if m.status == "active":
                start_pitch(m)
        if any(m.status == "active" for m in mandates.values()):
            org.tell_founders("Your programme changed, so Claude is rewriting every active pitch to match. "
                              "Each new version comes to you once; until then the current ones keep running.")
        org.save_state()

    org.events.subscribe("programme.updated", on_programme)

    # -- the daily run --------------------------------------------------------------------------------
    def funnel(m: Mandate) -> dict[str, int]:
        leads = [ld for ld in org.outreach.leads.values() if ld.campaign_id in m.campaign_ids]
        sent = sum(1 for ld in leads for t in ld.touches if t["kind"] in ("email", "follow_up"))
        return {"leads": len(leads), "queued": sum(ld.stage is Stage.QUEUED for ld in leads), "sent": sent,
                "replied": sum(ld.stage in (Stage.REPLIED, Stage.WITH_HUMAN, Stage.WON, Stage.MEETING)
                               for ld in leads),
                "meetings": sum(ld.stage in (Stage.MEETING, Stage.WON) for ld in leads),
                "won": sum(ld.stage is Stage.WON for ld in leads),
                "opted_out": sum(ld.stage is Stage.OPTED_OUT for ld in leads)}

    org.mandate_funnel = funnel

    def department_of(lead) -> str | None:
        """A lead belongs to the department whose mandate brought it in; otherwise its audience decides."""
        m = next((m for m in mandates.values() if lead.campaign_id and lead.campaign_id in m.campaign_ids), None)
        return m.department if m is not None else AUDIENCE_DEPARTMENT.get(lead.kind)

    org.outreach.department_of = department_of

    def request_leads(m: Mandate, n: int) -> None:
        if any(j.kind == "growth.leads" and m.id in j.context and j.status.value != "done"
               for j in org.lane.jobs.values()):
            return                                        # one research job per mandate at a time
        known = ", ".join(sorted({ld.org for ld in org.outreach.leads.values()})[:80]) or "none"
        org.lane.submit("growth.leads",
                        LEADS_INSTRUCTIONS.format(n=n, org=org.settings.org_name, kind=m.audience,
                                                  audience_desc=AUDIENCE_DESC.get(m.audience, m.audience),
                                                  known=known),
                        f"MANDATE_ID: {m.id}", Sensitivity.INTERNAL)

    def on_leads(job) -> None:
        added = 0
        for item in parse_leads(job.result or ""):
            lead, _ = org.outreach.add_lead(item["org"], item["email"], item["kind"], item["why"],
                                            source=item["source"])
            added += lead is not None
        org.save_state()
        if added:
            org.events.publish(Event(type="growth.leads_added", source="growth", payload={"count": added}))

    org.lane.on_result("growth.leads", on_leads)

    STARTERS = [("sponsorship", "csr", 100, "5 conversations with CSR teams that fund education"),
                ("grants", "foundation", 40, "3 grant conversations with foundations funding youth STEM"),
                ("partnerships", "school", 30, "5 NGO or government schools open to sessions"),
                ("pr", "media", 20, "2 features in education media or blogs")]

    def starters() -> int:
        """As soon as a mailbox exists, propose the first mandates instead of waiting to be asked."""
        if state.get("starters_done") or mandates or not org.outreach.smtp.configured:
            return 0
        state["starters_done"] = True
        n = 0
        for dept, aud, daily_n, goal in STARTERS:
            why = ("Anantam has no pipeline here yet. Cold outreach is a numbers game: hundreds of contacts for a "
                   "handful of warm conversations, so it starts now and ramps up safely.")
            n += propose(Mandate(dept, aud, goal, daily_n, why)) is not None
        return n

    org.growth_starters = starters

    def renewal(m: Mandate, now: datetime, today: date) -> None:
        """Healthy mandates renew themselves on the same terms (at most twice), after a heads-up with a Stop."""
        end = m.ends_on()
        if end is None:
            return
        f = funnel(m)
        ok, why = renewal_check(f, m.renewals)
        name = f"{m.department} → {AUDIENCE_LABEL.get(m.audience, m.audience)}, {m.daily}/day"
        if today <= end:
            if ok and not m.no_renew and not m.renew_noticed and (end - today).days < RENEW_NOTICE_DAYS:
                m.renew_noticed = True
                for p in org.founders():
                    org.message(p, f"Heads-up: the {name} mandate ends {end.strftime('%d %b')}. It's working "
                                   f"({f['sent']} sent, {f['replied']} replies, {f['meetings']} meetings), so I'll "
                                   f"renew it for another {m.days} days on the same terms unless you tap Stop.",
                                [Button(f"norenew:{m.id}", "Don't renew")])
            return
        if ok and not m.no_renew:
            m.renewals += 1
            m.approved_at, m.renew_noticed = now, False
            org.audit.record("growth engine", "mandate.renewed", m.id, "ok", f"renewal {m.renewals}")
            org.tell_founders(f"Renewed the {name} mandate for {m.days} more days (renewal {m.renewals} of "
                              f"{MAX_AUTO_RENEWALS}): {f['sent']} sent, {f['replied']} replies, "
                              f"{f['meetings']} meetings, {f['won']} won so far.")
            return
        m.status = "done"
        reason = "you asked me not to renew it" if m.no_renew else why
        org.tell_founders(f"Mandate finished ({name}): {f['sent']} emails, {f['replied']} replies, "
                          f"{f['meetings']} meetings, {f['won']} won. Not renewed: {reason}. "
                          "The weekly growth review will suggest what's next.")

    def plan_today(now: datetime, today: date) -> None:
        starters()
        cap = today_capacity(today)
        active = [m for m in mandates.values() if m.status == "active"]
        for m in active:
            renewal(m, now, today)
        active = [m for m in active if m.status == "active"]
        share = cap // len(active) if active else 0
        for m in active:
            c = org.outreach.campaigns.get(m.campaign_id or "")
            if c is not None and c.status is CampaignStatus.APPROVED:
                c.daily_cap = min(m.daily, share)
            ready = sum(1 for ld in org.outreach.leads.values()
                        if ld.kind == m.audience and ld.stage in (Stage.FOUND, Stage.QUEUED))
            if ready < m.lead_target:
                request_leads(m, min(60, m.lead_target - ready))
        # The gate's daily ceiling is the mailbox's safe capacity; mandates share it, manual campaigns fit inside.
        org.gate.caps["email"] = cap if active else org.settings.outreach_daily_cap

    def daily(now: datetime) -> None:
        """The one morning email step: share out today's capacity, then send what is due (once)."""
        today = now.astimezone(IST).date()
        try:
            plan_today(now, today)
        except Exception as exc:  # planning failed: the gate's caps from before still hold, and today's emails go
            org.outreach.errors.append(f"growth plan: {type(exc).__name__}: {exc}"[:200])
        sent = org.outreach.send_due(now)
        if sent and state["first_send"] is None:
            state["first_send"] = today
        org.save_state()
        org.deliver()

    org.growth_daily = daily

    # -- the weekly growth review -------------------------------------------------------------------
    def review(now: datetime):
        lines = [f"Stage: {stage()} (exploring = programme not final; pitch the mission only)",
                 f"Safe email capacity today: {today_capacity(now.astimezone(IST).date())} a day"]
        for m in mandates.values():
            if m.status in ("active", "done"):
                f = funnel(m)
                lines.append(f"Mandate {m.department}/{m.audience} ({m.status}, {m.daily}/day): sent {f['sent']}, "
                             f"replies {f['replied']}, meetings {f['meetings']}, won {f['won']}, "
                             f"opted out {f['opted_out']}")
        partners = org.partnerships
        lines.append(f"Partners: {len(partners.active())} active, {len(partners.quiet(now.astimezone(IST).date()))} "
                     "not contacted for a month")
        opp = [o for o in org.opportunities.items.values() if o.status.value in ("found", "suggested")]
        lines.append(f"Open opportunities found: {len(opp)}")
        return org.lane.submit("growth.review", REVIEW_INSTRUCTIONS.format(org=org.settings.org_name),
                               "\n".join(lines) + "\n\n" + pitch_context(), Sensitivity.INTERNAL)

    def on_review(job) -> None:
        for m in parse_mandates(job.result or ""):
            propose(m)
        org.deliver()

    org.lane.on_result("growth.review", on_review)
    org.growth_review = review

    def bulk_opportunities(now: datetime) -> None:
        """Many opportunities found: one question for all of them, not one card each."""
        cands = [o for o in org.opportunities.candidates() if o.status.value == "found"]
        if len(cands) < 3 or state["bulk"]:
            return
        names = "\n".join(f"- {o.name} ({o.kind}" + (f", closes {o.deadline:%d %b}" if o.deadline else "") + ")"
                          for o in cands[:15])
        text = (f"I found {len(cands)} opportunities that fit Anantam. Can I prepare applications for all of them? "
                "Claude writes every answer; each becomes a short guided sign-up job for someone on the team.\n\n"
                + names + ("\n..." if len(cands) > 15 else ""))
        out = org.desk.submit(OutboundAction("mandate", "growth", tier=3), text, "ai:growth engine")
        if out.request is not None:
            state["bulk"][out.request.id] = [o.id for o in cands]
            for o in cands:
                o.status = OppStatus.SUGGESTED
            org.notify_card(out.request, out.notify)
        org.save_state()
        org.deliver()

    org.bulk_opportunities = bulk_opportunities

    sched = org.scheduler
    sched.add(Job("growth_daily", time(10, 41), daily))
    sched.add(Job("growth_review", time(19, 23), lambda now: (review(now), org.save_state()), weekday=6))
    sched.add(Job("bulk_opportunities", time(11, 53), bulk_opportunities, weekday=2))

    # -- chat ---------------------------------------------------------------------------------------
    def meeting_invite(lead, start: datetime) -> str | None:
        media = getattr(org, "media", None)
        if media is None:
            return None
        lines = [f"Anantam x {lead.org}. Why they fit: {lead.why_fit}", f"Email: {lead.email}"]
        if lead.contact_name:
            lines.insert(1, f"Contact: {lead.contact_name}")
        why = "\n".join(lines)
        try:
            return write_invite(os.path.join(str(media.root), "invites"), lead.org,
                                ics(f"Meeting: Anantam x {lead.org}", start, description=why))
        except OSError:
            return None

    def record_meeting(lead, when_text: str, person: str, start: datetime | None = None) -> str:
        """A meeting the lead agreed to: stage, fact, a reminder 2 hours before, and a calendar invite."""
        lead.stage = Stage.MEETING
        if start is not None:
            lead.meeting_at = start.isoformat()
        lead.touches.append({"on": datetime.now(IST).date().isoformat(), "kind": "meeting",
                             "note": when_text[:120]})
        f = org.facts.add(Fact(subject=f"org:{lead.org}", kind="meeting", value=f"Meeting agreed: "
                               f"{when_text[:120]}", source=f"lead:{lead.id}", writer=person,
                               sensitivity=Sensitivity.INTERNAL))
        org.events.publish(Event(type="lead.meeting", source="growth", payload={"lead": lead.id, "fact": f.id}))
        org.save_state()
        reminder = ""
        remind = getattr(org, "personal_reminders", None)
        if start is None and remind is not None and when_text:
            from app.wiring_personal import parse_reminder
            parsed = parse_reminder(f"remind me to prepare for the {lead.org} meeting {when_text}",
                                    datetime.now(timezone.utc))
            start = parsed[1] if parsed is not None else None
        if remind is not None and start is not None:
            import secrets
            rid = secrets.token_hex(4)
            at = start - timedelta(hours=2)
            remind[rid] = {"id": rid, "person": person, "what": f"prepare for the {lead.org} meeting", "done": False,
                           "at": max(at, datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
            reminder = " I'll remind you 2 hours before."
            invite = meeting_invite(lead, start)
            if invite:
                org.message(person, f"Calendar invite for the {lead.org} meeting: tap the file to add it "
                                    "to your calendar. You can attach it to your email to them too.",
                            media=[invite])
                reminder += " Calendar invite sent."
        return f"Meeting with {lead.org} recorded ({when_text or 'time to confirm'}).{reminder}"

    org.record_meeting = record_meeting

    def handler(person: str, msg, text: str) -> str | None:
        if text.startswith("norenew:"):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can change a mandate."
            m = mandates.get(text.split(":", 1)[1])
            if m is None or m.status not in ("active", "paused"):
                return "That mandate has already finished."
            m.no_renew = True
            org.save_state()
            return f"OK. The {m.department} mandate finishes on {m.ends_on():%d %b} and won't renew."
        low = text.lower().strip()
        if low in ("growth", "/growth", "mandates"):
            if not org.access.can(person, "outreach.view") and not org.access.can(person, "decisions.founder"):
                return None
            act = [m for m in mandates.values() if m.status in ("active", "paused", "proposed")]
            if not act:
                return "No growth mandates yet. Say 'grow' and I'll propose what Anantam needs next."
            out = [f"Stage: {stage()} · safe capacity today {today_capacity(datetime.now(IST).date())} emails/day"]
            for m in act:
                f = funnel(m)
                out.append(f"- {m.department} → {m.audience}, {m.daily}/day ({m.status}): {f['leads']} leads, "
                           f"{f['sent']} sent, {f['replied']} replies, {f['meetings']} meetings, {f['won']} won")
            return "\n".join(out)
        if low in ("grow", "/grow"):
            if not org.access.can(person, "decisions.founder"):
                return None
            review(datetime.now(timezone.utc))
            org.save_state()
            return "Growth review queued for Claude's next lane run. Proposals come to you as one-tap cards."
        if low.startswith(("pause mandate", "resume mandate")):
            if not org.access.can(person, "decisions.founder"):
                return None
            dept = low.split("mandate", 1)[1].strip()
            hits = [m for m in mandates.values() if m.department == dept and m.status in ("active", "paused")]
            if not hits:
                return f"No mandate for {dept or 'that'}. Say 'growth' to see them."
            for m in hits:
                m.status = "paused" if low.startswith("pause") else "active"
                c = org.outreach.campaigns.get(m.campaign_id or "")
                if c is not None and low.startswith("pause"):
                    c.daily_cap = 0
            org.save_state()
            return f"{dept.capitalize()} {'paused' if low.startswith('pause') else 'resumed'}."
        if (low.startswith("meeting:") and "|" in text) or low.startswith("meeting with "):
            if not org.access.can(person, "leads.handle"):
                return None
            body = text.split(":", 1)[1] if low.startswith("meeting:") else text[len("meeting with "):]
            name, _, when_text = body.partition("|")
            key = name.strip().lower()
            hits = [ld for ld in org.outreach.leads.values() if key and key in ld.org.lower()]
            if len(hits) != 1:
                return "Which organisation? Format: meeting: Org | Thu 4pm"
            return record_meeting(hits[0], when_text.strip(), person)
        return None

    org.dispatcher.handlers.append(handler)
