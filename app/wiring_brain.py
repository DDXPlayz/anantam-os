"""Wires the PA's brain: conversation by default, discussion and recommendations, record-grounded answers, research,
filing instructions and ideas, conversation memory, and help (ADR-0029)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.core.facts import Sensitivity, Status
from app.departments.notes import BacklogItem
from app.departments.outreach import REPLY_LABEL, funnel_words
from app.pa import brain, persona
from app.pa.conversation import Conversations, tokens
from app.pa.screen_chat import attach as attach_screen_chat
from app.pa.recall import decisions, preference_lines, search
from app.pa.speech_acts import Act
from app.router.policy import CallResult, Priority
from app.workflows.approvals import action_label


IST = timezone(timedelta(hours=5, minutes=30))
GREETING = re.compile(r"^\s*(hi+|hello+|hey+|hii+|namaste|namaskar|good (morning|afternoon|evening)|yo|sup)"
                      r"[\s!.,]*\w{0,10}[\s!.]*$", re.I)
IDEA_NOTED = "Noted as an idea, nothing decided. The strategist will weigh it in the next weekly round."
PROPOSAL_NOTED = "Noted as a proposal for the strategist, nothing decided. Say \"decided: ...\" when it's final."
SHOW = re.compile(r"^\s*(yes|y|yeah|yep|sure|ok|okay|haan|ha|han|go ahead|bring (them|it) up|show( me)?( them)?)"
                  r"[\s,]*(please|pls|sir)?[\s!.]*$", re.I)


def _sections(org, person: str, question: str = "") -> list[tuple[str, list[str]]]:
    """The status, as (topic, lines) sections: all of them make "status"; a conversation turn gets the core and the
    sections its words are about (context_for)."""
    now = datetime.now(IST)                           # the founder's day, not UTC's
    counts = [f for f in org.facts.all() if f.kind == "participant_count" and f.status is Status.VERIFIED
              and org.facts.is_current(f.id)]
    recent = [f for f in counts if now - f.recorded_at <= timedelta(days=30)]
    core = [f"Today: {now:%a %d %b %Y}",
            f"Sessions confirmed: {len(counts)} in total ({len(recent)} in the last 30 days); students reached "
            f"(sum of confirmed counts): {sum(int(f.value) for f in counts)}"]
    prog = org.facts.current("org:anantam", "programme")
    if prog is not None and prog.status is Status.VERIFIED:
        core.append(f"Programme: {str(prog.value)[:500]}")
    pending = org.desk.pending()
    mine = [r for r in pending if org.access.can(person, r.needs)]
    core.append(f"Approvals waiting: {len(pending)} ({len(mine)} for this person)")
    if org.handoffs is not None:
        jobs = org.handoffs.for_person(person)
        core.append(f"Open jobs for this person: {len(jobs)}" + (": " + "; ".join(h.title for h in jobs[:3])
                                                                 if jobs else ""))
    out: list[tuple[str, list[str]]] = [("core", core)]
    if org.outreach is not None:
        leads: list[str] = []
        depts = sorted({org.outreach.department_of(ld) or "other" for ld in org.outreach.leads.values()})
        if not depts:
            leads.append("Leads: none yet")
        for d in depts:
            leads.append(f"{d.capitalize()}: {funnel_words(org.outreach.funnel(d))}")
        hot = org.outreach.promising_leads()[:5]
        if hot:
            leads.append("Promising leads: " + "; ".join(
                f"{ld.org} ({org.outreach.department_of(ld) or 'other'}, {REPLY_LABEL.get(ld.reply_kind, 'replied')})"
                f": {ld.why_fit[:90]}" for ld in hot))
        camps = [f"{x.name} ({x.status.value})" for x in org.outreach.campaigns.values()]
        if camps:
            leads.append("Campaigns: " + ", ".join(camps))
        out.append(("leads", leads))
    dept = getattr(org, "partnerships", None)
    if dept is not None and dept.partners and org.access.can(person, "partners.view"):
        out.append(("partners", ["Partners: " + "; ".join(
            f"{p.org} ({p.kind}{': ' + p.agreed[:80] if p.agreed else ''})" for p in dept.active()[:10])]))
    record = getattr(org, "track_record", None)
    if record is not None:
        if record.waiting() and org.access.can(person, "decisions.founder"):
            out.append(("track", [f"Track record: {len(record.waiting())} past fact(s) wait for the founder's "
                                  "confirmation (say 'track record')"]))
        past = record.about(question, internal=org.access.can(person, "partners.manage")) if question else []
        if past:
            out.append(("past", ["Past work, confirmed by the founder:\n" + "\n".join(past[:20])]))
    if org.opportunities is not None:
        opps = [o for o in org.opportunities.items.values() if o.status.value not in ("skipped", "expired")]
        out.append(("opportunities", ["Opportunities: " + ("; ".join(
            f"{o.name} [{o.status.value}" + (f", due {o.deadline:%d %b}" if o.deadline else "") + "]"
            for o in opps[:6]) or "none yet")]))
    acts = [a for a in org.dispatcher.activities if a.status.value in ("expected", "postponed")]
    if acts:
        out.append(("upcoming", ["Upcoming sessions you told me about: " + "; ".join(
            f"{a.description[:60]} ({a.on:%d %b})" for a in acts[:5])]))
    report = getattr(org, "latest_social_report", None)
    if report:
        out.append(("social", ["Latest social report: " + " ".join(report.splitlines()[:3])]))
    results = getattr(org, "results", None)
    founder = org.access.can(person, "decisions.founder")
    if results is not None and getattr(org, "learning", None) is not None and founder:
        from app.wiring_learning import rule_lines
        learned = [f"- {f['text']}" for f in results.digest.get("flags", [])]
        rules = rule_lines(org, None, 8)
        goals = [g["summary"][:240] for g in results.goals.values() if g.get("summary")][-2:]
        if learned or rules or goals:
            out.append(("learning", (["What's working (our own numbers):", *learned] if learned else [])
                        + (["Rules learned from your decisions:", *rules] if rules else [])
                        + (["Goal outcomes: " + " | ".join(goals)] if goals else [])))
    if org.lane is not None and org.lane.queued():
        out.append(("lane", [f"Claude lane jobs waiting: {len(org.lane.queued())}"]))
    return out


def org_status(org, person: str, question: str = "") -> str:
    return "\n".join(line for _, lines in _sections(org, person, question) for line in lines)


# Which status sections a message is about, by its words. "past" is already filtered to the question's words.
TOPICS = {
    "leads": r"lead|sponsor|outreach|campaign|e-?mail|mail|repl|csr|funnel|prospect|donor|fund|pitch|school",
    "partners": r"partner|collab|ngo|mou|school|tie-?up",
    "track": r"track record|past work|history|story|pitch|before",
    "past": r".",
    "opportunities": r"opportunit|grant|fund|competition|fellowship|award|apply|application|deadline|scheme|"
                     r"hackathon|olympiad",
    "upcoming": r"session|workshop|class|upcoming|week|today|tomorrow|friday|monday|saturday|sunday|calendar|visit|"
                r"event|busy|plan",
    "social": r"post|social|instagram|insta|reel|follower|linkedin|content|engagement|views|likes|story|brand|"
              r"visibility|reach",
    "lane": r"claude|lane|queue",
    "learning": r"working|work best|results?|learn|rules?|numbers|perform|reach|repl|recommend|suggest|what should|"
                r"improve|better|goal",
}
CONTEXT_TOKENS = 700          # the per-message slice of org context, in tokens


def context_for(org, person: str, text: str, *, wide: bool = False, budget: int = CONTEXT_TOKENS) -> tuple[str, str]:
    """A compact, relevant slice of what Anantam knows, for one message: the core status, the status sections the
    message is about, the records that mention its words, standing preferences and recent results (for a
    discussion: also recent decisions). Kept under `budget` tokens. Returns (context, the records' lines)."""
    low = text.lower()
    lines: list[str] = []
    for topic, part in _sections(org, person, text):
        if topic == "core" or (wide and topic in ("leads", "opportunities", "upcoming", "social", "learning")) or \
                re.search(TOPICS.get(topic, r"$^"), low):
            lines += part
    known = search(org, person, text, 6)
    records = ("What the records say:\n" + "\n".join(f.line() for f in known)) if known else ""
    if records:
        lines.append(records)
    prefs = preference_lines(org, 8)
    if prefs:
        lines.append("Standing preferences from the founder:\n" + "\n".join(prefs))
    if wide:
        made = [f"- {str(f.value)[:160]}" for f in decisions(org, days=60)[-4:]]
        if made:
            lines.append("Recent decisions:\n" + "\n".join(made))
    done = recent_results(org, person)
    if done and (wide or re.search(r"result|done|finish|work|progress|how (is|are)|going", low)):
        lines.append("Recent results:\n" + "\n".join(done))
    ref = org.conversation.last_ref(person) if getattr(org, "conversation", None) is not None else None
    if ref and ref.get("label"):
        lines.append(f"Last thing we referred to: {ref['label']}")
    out: list[str] = []
    used = 0
    for line in lines:                      # in order of importance: whatever doesn't fit is left out
        cost = tokens(line) + 1
        if used + cost > budget:
            if not out:
                out.append(line[:budget * 4])
            continue
        out.append(line)
        used += cost
    return "\n".join(out), records


def recent_results(org, person: str, days: int = 7, limit: int = 3) -> list[str]:
    board = getattr(org, "work", None)
    if board is None:
        return []
    since = datetime.now(timezone.utc) - timedelta(days=days)
    done = [w for w in board.items.values() if w.status.value == "done" and w.updated_at >= since
            and org.may_ask(person, w.action)]
    done.sort(key=lambda w: w.updated_at, reverse=True)
    return [f"- {w.id} {w.title}: {str(w.result.get('summary', ''))[:120]}" for w in done[:limit]]


SUMMARY_PROMPT = """Update the running summary of a chat between the founder of {org} and their assistant. Keep
what matters for later: topics, open questions, preferences and anything agreed. At most 6 short lines. Never add
facts that aren't in the text."""


def attach_brain(org) -> None:
    def summarise(before: str, turns: list) -> str | None:
        """A rolling summary of older turns by a free model (never the Claude lane), else None (plain lines)."""
        if org.router is None:
            return None
        chat = "\n".join(f"{'Founder' if t.role == 'user' else 'Assistant'}: {t.text[:300]}" for t in turns)
        res = org.router.call("summarise", Sensitivity.INTERNAL, {"messages": [
            {"role": "system", "content": SUMMARY_PROMPT.format(org=org.settings.org_name)},
            {"role": "user", "content": f"SUMMARY SO FAR:\n{before or '(none)'}\n\nNEWER TURNS:\n{chat}"}],
            "max_tokens": 220}, priority=Priority.BATCH)
        return res.output.strip() if isinstance(res, CallResult) and isinstance(res.output, str) else None

    org.conversation = Conversations(summarise)
    attach_screen_chat(org)                      # the same conversation on every device (ADR-0030)
    journal = getattr(org, "journal", None)
    if journal is not None:
        for d in journal.records("chat"):
            org.conversation.load(d)

    def save_chat(j) -> None:
        for p in org.conversation.people():
            j.put_record("chat", p, org.conversation.dump(p))
    org.savers.append(save_chat)

    def on_turn(person: str, said: str, reply: str, *, ai: bool = False, sensitive: bool = False,
                button: str = "") -> None:
        org.conversation.add(person, said, reply, kind="ai" if ai else "command", sensitive=sensitive)
        rid = button.split(":", 1)[1] if ":" in button else ""
        if button.startswith(("approve:", "changes:", "reject:")) and rid in org.desk.requests:
            r = org.desk.requests[rid]                      # a tap on an older card: "it" now means that one
            org.conversation.refer(person, "approval", rid, f"the {action_label(r.action).lower()} draft "
                                   f"\"{' '.join(r.draft.split())[:60]}\"")
        for wid in re.findall(r"\b(W\d{1,5})\b", reply)[-1:]:          # "W12 started" -> "it" can mean W12
            org.conversation.refer(person, "work", wid, f"work item {wid}")
    org.dispatcher.on_turn = on_turn

    def history(person: str) -> list[dict]:
        return org.conversation.history(person)

    def responder(person: str, act: Act, text: str) -> str | None:
        who = org.address(person)
        summary = org.conversation.summary(person)
        if act is Act.QUESTION:
            if GREETING.match(text):
                return greet(person)
            status, records = context_for(org, person, text)
            return brain.answer(org.router, org.settings.org_name, status, text, who=who, history=history(person),
                                summary=summary, records=records)
        if act is Act.DISCUSSION:
            status, _ = context_for(org, person, text, wide=True)
            talk = brain.discuss(org.router, org.settings.org_name, who, status, text, history=history(person),
                                 summary=summary)
            return talk or persona.no_ai(who)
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
        if act in (Act.BRAINSTORM, Act.PROPOSAL):
            # A clearly offered idea: noted for the strategist, and still a conversation.
            item = BacklogItem("strategy", f"Idea: {text[:280]}", f"chat:{person}")
            org.backlog[item.id] = item
            org.undo.did(person, "idea", f"noted on the to-do list: {item.text}", id=item.id)
            status, _ = context_for(org, person, text)
            talk = brain.converse(org.router, org.settings.org_name, who, status, text, history=history(person),
                                  summary=summary, note=brain.IDEA_NOTE)
            noted = IDEA_NOTED if act is Act.BRAINSTORM else PROPOSAL_NOTED
            return f"{talk}\n\n({noted})" if talk else noted
        if act is Act.STATEMENT:
            if GREETING.match(text):
                return greet(person)
            status, _ = context_for(org, person, text)
            talk = brain.converse(org.router, org.settings.org_name, who, status, text, history=history(person),
                                  summary=summary)
            return talk or persona.no_ai(who)
        return None

    def greet(person: str) -> str:
        pending = len([r for r in org.desk.pending() if org.access.can(person, r.needs)])
        jobs = len(org.handoffs.for_person(person)) if org.handoffs is not None else 0
        if pending or jobs:
            org.dispatcher.expect(person, "show_waiting")         # "yes" brings them up
        return persona.greeting(org.address(person), pending, jobs)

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
