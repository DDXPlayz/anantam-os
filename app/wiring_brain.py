"""Wires the PA's brain: status-grounded answers, research, filing instructions and ideas, and help."""
from __future__ import annotations

import re
from collections import deque
from datetime import datetime, timedelta, timezone

from app.core.facts import Status
from app.departments.notes import BacklogItem
from app.departments.outreach import REPLY_LABEL, funnel_words
from app.pa import brain, persona
from app.pa.recall import search
from app.pa.speech_acts import Act


IST = timezone(timedelta(hours=5, minutes=30))
GREETING = re.compile(r"^\s*(hi+|hello+|hey+|hii+|namaste|namaskar|good (morning|afternoon|evening)|yo|sup)"
                      r"[\s!.,]*\w{0,10}[\s!.]*$", re.I)
SHOW = re.compile(r"^\s*(yes|y|yeah|yep|sure|ok|okay|haan|ha|han|go ahead|bring (them|it) up|show( me)?( them)?)"
                  r"[\s,]*(please|pls|sir)?[\s!.]*$", re.I)


def org_status(org, person: str, question: str = "") -> str:
    now = datetime.now(IST)                           # the founder's day, not UTC's
    counts = [f for f in org.facts.all() if f.kind == "participant_count" and f.status is Status.VERIFIED
              and org.facts.is_current(f.id)]
    recent = [f for f in counts if now - f.recorded_at <= timedelta(days=30)]
    lines = [f"Today: {now:%a %d %b %Y}",
             f"Sessions confirmed: {len(counts)} in total ({len(recent)} in the last 30 days); students reached "
             f"(sum of confirmed counts): {sum(int(f.value) for f in counts)}"]
    prog = org.facts.current("org:anantam", "programme")
    if prog is not None and prog.status is Status.VERIFIED:
        lines.append(f"Programme: {str(prog.value)[:500]}")
    pending = org.desk.pending()
    mine = [r for r in pending if org.access.can(person, r.needs)]
    lines.append(f"Approvals waiting: {len(pending)} ({len(mine)} for this person)")
    if org.handoffs is not None:
        jobs = org.handoffs.for_person(person)
        lines.append(f"Open jobs for this person: {len(jobs)}" + (": " + "; ".join(h.title for h in jobs[:3])
                                                                  if jobs else ""))
    if org.outreach is not None:
        depts = sorted({org.outreach.department_of(ld) or "other" for ld in org.outreach.leads.values()})
        if not depts:
            lines.append("Leads: none yet")
        for d in depts:
            lines.append(f"{d.capitalize()}: {funnel_words(org.outreach.funnel(d))}")
        hot = org.outreach.promising_leads()[:5]
        if hot:
            lines.append("Promising leads: " + "; ".join(
                f"{ld.org} ({org.outreach.department_of(ld) or 'other'}, {REPLY_LABEL.get(ld.reply_kind, 'replied')})"
                f": {ld.why_fit[:90]}" for ld in hot))
        camps = [f"{x.name} ({x.status.value})" for x in org.outreach.campaigns.values()]
        if camps:
            lines.append("Campaigns: " + ", ".join(camps))
    dept = getattr(org, "partnerships", None)
    if dept is not None and dept.partners and org.access.can(person, "partners.view"):
        lines.append("Partners: " + "; ".join(f"{p.org} ({p.kind}{': ' + p.agreed[:80] if p.agreed else ''})"
                                              for p in dept.active()[:10]))
    record = getattr(org, "track_record", None)
    if record is not None:
        if record.waiting() and org.access.can(person, "decisions.founder"):
            lines.append(f"Track record: {len(record.waiting())} past fact(s) wait for the founder's confirmation "
                         "(say 'track record')")
        past = record.about(question, internal=org.access.can(person, "partners.manage")) if question else []
        if past:
            lines.append("Past work, confirmed by the founder:\n" + "\n".join(past[:20]))
    if org.opportunities is not None:
        opps = [o for o in org.opportunities.items.values() if o.status.value not in ("skipped", "expired")]
        lines.append("Opportunities: " + ("; ".join(f"{o.name} [{o.status.value}"
                                                    + (f", due {o.deadline:%d %b}" if o.deadline else "") + "]"
                                                    for o in opps[:6]) or "none yet"))
    acts = [a for a in org.dispatcher.activities if a.status.value in ("expected", "postponed")]
    if acts:
        lines.append("Upcoming sessions you told me about: " + "; ".join(f"{a.description[:60]} ({a.on:%d %b})"
                                                                        for a in acts[:5]))
    report = getattr(org, "latest_social_report", None)
    if report:
        lines.append("Latest social report: " + " ".join(report.splitlines()[:3]))
    if org.lane is not None and org.lane.queued():
        lines.append(f"Claude lane jobs waiting: {len(org.lane.queued())}")
    return "\n".join(lines)


HISTORY_TURNS = 6          # earlier exchanges the conversational model sees (kept in memory only)


def attach_brain(org) -> None:
    org.chat_history = {}

    def remember(person: str, text: str, reply: str | None) -> str | None:
        """Keep the last few exchanges per person so A.R.T.H.U.R. can hold a conversation."""
        if reply:
            turns = org.chat_history.setdefault(person, deque(maxlen=HISTORY_TURNS * 2))
            turns.append({"role": "user", "content": text[:600]})
            turns.append({"role": "assistant", "content": reply[:600]})
        return reply

    def history(person: str) -> list[dict]:
        return list(org.chat_history.get(person, ()))

    def responder(person: str, act: Act, text: str) -> str | None:
        return remember(person, text, respond(person, act, text))

    def respond(person: str, act: Act, text: str) -> str | None:
        if act is Act.QUESTION:
            known = search(org, person, text, 6)
            found = "What the records say:\n" + "\n".join(f.line() for f in known) + "\n" if known else ""
            return brain.answer(org.router, org.settings.org_name, found + org_status(org, person, text), text,
                                who=org.address(person), history=history(person))
        if act is Act.EXPLORATION:
            out = brain.research(org.router, text, org.settings)
            known = search(org, person, text, 5)
            if known:
                out = "What we already have:\n" + "\n".join(f.line() for f in known) + "\n\n" + out
            if "No AI route is free right now, so I've saved" in out:
                item = BacklogItem("strategy", f"Research: {text[:280]}", f"chat:{person}")
                org.backlog[item.id] = item
                org.undo.did(person, "idea", f"noted on the to-do list: {item.text}", id=item.id)
            return out
        if act is Act.INSTRUCTION:
            started = org.route_instruction(person, text)
            if started is not None:
                return started
            dept = brain.department_for(org.router, text)
            item = BacklogItem(dept, text[:300], f"chat:{person}")
            org.backlog[item.id] = item
            org.undo.did(person, "idea", f"noted on the to-do list: {item.text}", id=item.id)
            if dept == "other":
                return ("I can't start that by itself, so I've noted it on the to-do list. Nothing is running yet. "
                        "The strategist reads the list every week.")
            return (f"Added to the {dept} list. Nothing is running yet: the strategist reads the list every week"
                    + (" (programme ideas stay with you to decide)." if dept == "programme" else "."))
        if act is Act.BRAINSTORM and len(text) > 25:
            item = BacklogItem("strategy", f"Idea: {text[:280]}", f"chat:{person}")
            org.backlog[item.id] = item
            org.undo.did(person, "idea", f"noted on the to-do list: {item.text}", id=item.id)
            return "Noted as an idea, nothing decided. The strategist will weigh it in the next weekly round."
        if act is Act.BRAINSTORM:
            who = org.address(person)
            if GREETING.match(text):
                pending = len([r for r in org.desk.pending() if org.access.can(person, r.needs)])
                jobs = len(org.handoffs.for_person(person)) if org.handoffs is not None else 0
                if pending or jobs:
                    org.dispatcher.expect(person, "show_waiting")         # "yes" brings them up
                return persona.greeting(who, pending, jobs)
            talk = brain.converse(org.router, org.settings.org_name, who, org_status(org, person, text), text,
                                  history=history(person))
            return talk or persona.not_understood(who, text)
        return None

    org.dispatcher.responder = responder

    def help_handler(person: str, msg, text: str) -> str | None:
        word = text.lower().strip("/ ").strip()
        if word in ("help", "start", "menu", "what can you do", "commands"):
            return brain.HELP
        if word in ("notices", "messages", "my messages"):
            got = org.notices.of(person, unread=True)
            org.notices.mark_read(person)
            return "\n\n".join(n.text for n in got[-10:]) or "No new messages."
        if word in ("status", "update", "what's up", "whats up"):
            return org_status(org, person)
        if org.dispatcher.expecting(person, "show_waiting") and SHOW.match(text):
            org.dispatcher.last_question.pop(person, None)
            return show_waiting(person)
        return None

    def show_waiting(person: str) -> str:
        """The answer to "Shall I bring them up?": the approval cards and jobs again, in chat."""
        mine = [r for r in org.desk.pending() if org.access.can(person, r.needs)]
        jobs = org.handoffs.for_person(person) if org.handoffs is not None else []
        for r in mine:
            org.notify_card(r, [person])
        for h in jobs:
            org.notify_handoff(h, [person])
        if not mine and not jobs:
            return f"All clear now, {org.address(person)}: nothing is waiting."
        return f"Here they are, {org.address(person)}: {len(mine)} approval(s) and {len(jobs)} job(s), oldest first."

    org.show_waiting = show_waiting
    org.dispatcher.handlers.insert(0, help_handler)
