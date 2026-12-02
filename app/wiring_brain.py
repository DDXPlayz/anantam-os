"""Wires the PA's brain: status-grounded answers, research, filing instructions and ideas, and help."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.core.facts import Status
from app.departments.notes import BacklogItem
from app.pa import brain
from app.pa.speech_acts import Act
from app.pa.wake import spoken_name


IST = timezone(timedelta(hours=5, minutes=30))
GREETING = re.compile(r"^\s*(hi+|hello+|hey+|hii+|namaste|namaskar|good (morning|afternoon|evening)|yo|sup)"
                      r"[\s!.,]*\w{0,10}[\s!.]*$", re.I)


def org_status(org, person: str) -> str:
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
        c = {k: v for k, v in org.outreach.pipeline_counts().items() if v}
        lines.append("Leads: " + (", ".join(f"{k} {v}" for k, v in c.items()) or "none yet"))
        camps = [f"{x.name} ({x.status.value})" for x in org.outreach.campaigns.values()]
        if camps:
            lines.append("Campaigns: " + ", ".join(camps))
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


def attach_brain(org) -> None:
    def responder(person: str, act: Act, text: str) -> str | None:
        if act is Act.QUESTION:
            return brain.answer(org.router, org.settings.org_name, org_status(org, person), text)
        if act is Act.EXPLORATION:
            out = brain.research(org.router, text)
            if out.startswith("No AI route"):
                item = BacklogItem("strategy", f"Research: {text[:280]}", f"chat:{person}")
                org.backlog[item.id] = item
            return out
        if act is Act.INSTRUCTION:
            dept = brain.department_for(org.router, text)
            item = BacklogItem(dept, text[:300], f"chat:{person}")
            org.backlog[item.id] = item
            if dept == "other":
                return "Added to the general to-do list. I'll pick it up with the next round of work."
            return (f"Added to the {dept} list. It'll go into that department's next round of work"
                    + (" (programme ideas stay with you to decide)." if dept == "programme" else "."))
        if act is Act.BRAINSTORM and len(text) > 25:
            item = BacklogItem("strategy", f"Idea: {text[:280]}", f"chat:{person}")
            org.backlog[item.id] = item
            return "Noted as an idea, nothing decided. The strategist will weigh it in the next weekly round."
        if act is Act.BRAINSTORM:
            if GREETING.match(text):
                pending = len([r for r in org.desk.pending() if org.access.can(person, r.needs)])
                jobs = len(org.handoffs.for_person(person)) if org.handoffs is not None else 0
                extra = (f" {pending} approval(s) and {jobs} job(s) are waiting for you." if pending or jobs
                         else " Nothing is waiting for you right now.")
                return f"Hi! {spoken_name(org.settings.pa_name)} here." + extra + " Send 'help' to see what I can do."
            return "I'm not sure what you mean. Tell me in a sentence, or send 'help' to see what I can do."
        return None

    org.dispatcher.responder = responder

    def help_handler(person: str, msg, text: str) -> str | None:
        word = text.lower().strip("/ ").strip()
        if word in ("help", "start", "menu", "what can you do", "commands"):
            return brain.HELP
        if word in ("status", "update", "what's up", "whats up"):
            return org_status(org, person)
        return None

    org.dispatcher.handlers.insert(0, help_handler)
