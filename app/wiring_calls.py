"""Scheduling calls with leads from the founder's availability (task E). See app/departments/scheduling.py.

  i'm free thursday after 5            -> for the one lead waiting for a call: a drafted reply with two times
  free for Acme: tomorrow at 4pm       -> the same, naming the lead
  calls                                -> calls agreed and times waiting for an answer

The drafted reply goes to the approval desk (meetings never become autonomous, ADR-0005). After the approval it is
sent in the lead's email thread. When the lead picks a time, the meeting is recorded with a reminder and a calendar
invite; if they can't make it, the reply goes to a person with a draft, as any other reply does.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.core.events import Event
from app.core.facts import Sensitivity
from app.departments.outreach import Stage, clean_email_body
from app.departments.scheduling import IST, parse_availability, pick_slot, proposal_template, slot_words
from app.gate.outbound import OutboundAction
from app.router.policy import CallResult, Priority

FREE = re.compile(r"^\s*(?:i'?m|i am|im)\s+free\s+(?P<when>.+)$", re.I)
FREE_FOR = re.compile(r"^\s*(?:free for|call with|schedule (?:a )?call with)\s+(?P<org>[^:|]+)[:|]\s*(?P<when>.+)$",
                      re.I)
WAITING = (Stage.REPLIED, Stage.WITH_HUMAN)


def attach_calls(org) -> None:
    proposals: dict[str, dict] = {}            # approval request id -> {"lead", "slots", "subject", "body"}
    if org.journal is not None:
        for d in org.journal.records("call_proposal"):
            proposals[d["request"]] = d

    def save(journal) -> None:
        for rid, p in proposals.items():
            journal.put_record("call_proposal", rid, p)
    org.savers.append(save)

    def waiting_for_call() -> list:
        return [ld for ld in org.outreach.leads.values()
                if ld.reply_kind == "wants_call" and ld.stage in WAITING and not ld.proposed_slots]

    def draft(lead, slots) -> str:
        first = lead.contact_name.split()[0] if lead.contact_name else ""
        fallback = proposal_template(first, slots, org.settings.org_name)
        their = next((t["note"] for t in reversed(lead.touches) if t["kind"] == "reply"), "")
        if org.router is None:
            return fallback
        times = "\n".join(f"- {slot_words(s)}" for s in slots)
        res = org.router.call("draft", Sensitivity.CONFIDENTIAL, {"messages": [
            {"role": "system", "content": f"Write a short, warm email for {org.settings.org_name} "
                                          f"(a {org.settings.short}) proposing a call. Offer exactly the times listed, "
                                          "copied word for word, as a list. No other promises or numbers. "
                                          f"Under 90 words. Sign off as '{org.settings.signoff}'. "
                                          "Reply with the email only."},
            {"role": "user", "content": f"Name: {first or 'there'}\nOrganisation: {lead.org}\n"
                                        f"Their reply:\n{their[:800]}\n\nTimes:\n{times}"}], "max_tokens": 300},
            priority=Priority.INTERACTIVE)
        text = clean_email_body(res.output) if isinstance(res, CallResult) and isinstance(res.output, str) else ""
        if not text or any(slot_words(s) not in text for s in slots):
            return fallback                       # every offered time must be in it exactly as we'll record it
        return text

    def propose(person: str, lead, slots) -> str:
        body = draft(lead, slots)
        subject = next((t["note"] for t in lead.touches if t["kind"] == "email"), "") or "Our call"
        subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        out = org.desk.submit(OutboundAction("email", "email", tier=2, recipient=lead.email),
                              f"Reply to {lead.contact_name or lead.email} at {lead.org}, proposing a call\n"
                              f"Subject: {subject}\n\n{body}", "ai:outreach (call times)")
        if out.request is None:
            return "I couldn't put that reply up for approval: " + "; ".join(out.decision.reasons)
        proposals[out.request.id] = {"request": out.request.id, "lead": lead.id, "by": person, "subject": subject,
                                     "body": body, "slots": [s.isoformat() for s in slots]}
        org.notify_card(out.request, out.notify)
        org.save_state()
        return (f"Drafted a reply to {lead.org} offering " + " or ".join(slot_words(s) for s in slots)
                + ". It's on your approval card; it goes once you approve it.")

    def on_approved(e: Event) -> None:
        p = proposals.pop(e.payload.get("request"), None)
        if p is None:
            return
        lead = org.outreach.leads.get(p["lead"])
        if lead is None:
            return
        reply_to = next((t.get("message_id") for t in reversed(lead.touches) if t["kind"] == "reply"), None)
        ok = org.outreach.send_reply(lead, p["subject"], p["body"], datetime.now(IST).date(),
                                     approver=e.payload.get("by") or p["by"], kind="call_proposal",
                                     in_reply_to=reply_to, key=f"call:{p['request']}")
        if ok:
            lead.proposed_slots = list(p["slots"])
            if org.journal is not None:
                org.journal.delete_record("call_proposal", p["request"])
            org.message(p["by"], f"Sent to {lead.org}. I'll record the call as soon as they pick a time.")
        else:
            proposals[p["request"]] = p
            org.message(p["by"], f"The reply to {lead.org} couldn't be sent yet (the mailbox or the gate stopped "
                                 "it). It's still approved; I'll say when it goes.")
    org.events.subscribe("approval.approved", on_approved)

    def on_reply(lead, m) -> bool:
        if not lead.proposed_slots:
            return False
        slots = [datetime.fromisoformat(s) for s in lead.proposed_slots]
        picked = pick_slot(f"{m.subject}\n{m.body}", slots)
        lead.proposed_slots = []
        if picked is None:
            return False                          # sorted and handed to a person like any reply
        person = next((p for p in org.founders()), None) or "founder"
        text = org.record_meeting(lead, slot_words(picked), person, start=picked)
        lead.reply_kind = "wants_call"
        org.message(person, f"{lead.contact_name or lead.org} at {lead.org} confirmed {slot_words(picked)}. {text}")
        return True
    org.outreach.reply_hooks.append(on_reply)

    def calls_text() -> str:
        now = datetime.now(timezone.utc)
        agreed = sorted((ld for ld in org.outreach.leads.values() if ld.meeting_at
                         and datetime.fromisoformat(ld.meeting_at) > now), key=lambda ld: ld.meeting_at)
        offered = [ld for ld in org.outreach.leads.values() if ld.proposed_slots]
        waiting = waiting_for_call()
        lines = [f"- {slot_words(datetime.fromisoformat(ld.meeting_at))}: {ld.org}" for ld in agreed]
        lines += [f"- offered to {ld.org}: " + " or ".join(slot_words(datetime.fromisoformat(s))
                                                            for s in ld.proposed_slots) for ld in offered]
        lines += [f"- {ld.org} wants a call: say 'free for {ld.org}: <when you're free>'" for ld in waiting]
        return "Calls with leads:\n" + "\n".join(lines) if lines else "No calls with leads yet."

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip()
        if low in ("calls", "/calls"):
            return calls_text() if org.access.can(person, "leads.handle") else None
        m = FREE_FOR.match(text) or FREE.match(text)
        if m is None or not org.access.can(person, "leads.handle"):
            return None
        if "org" in m.groupdict() and m.group("org"):
            key = m.group("org").strip().lower()
            hits = [ld for ld in org.outreach.leads.values() if key in ld.org.lower() and ld.stage in WAITING]
            if len(hits) != 1:
                return f"I can't find one lead waiting to hear from us called '{m.group('org').strip()}'."
        else:
            hits = waiting_for_call()
            if not hits:
                # Never hand this to the open conversation: it would guess at leads that don't exist.
                return ("No lead is waiting for call times right now. When one asks for a call, I'll tell you, "
                        "and you can say when you're free.")
            if len(hits) > 1:
                return ("Which one? " + ", ".join(ld.org for ld in hits[:6])
                        + f". Say: free for {hits[0].org}: {m.group('when').strip()}")
        slots = parse_availability(m.group("when"), datetime.now(timezone.utc))
        if not slots:
            return ("When exactly? For example: 'Thursday after 5', 'tomorrow at 4pm' or 'on 12/12 between 3 and "
                    "5'. I only propose times that are at least an hour away.")
        return propose(person, hits[0], slots)
    org.dispatcher.handlers.append(handler)
