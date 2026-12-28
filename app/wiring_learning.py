"""The learning loop (ADR-0031): lessons from the founder's decisions, results as numbers, and both in every prompt.

Nightly (23:17): the day's "Change" notes (with the draft before and after), rejections with reasons and vetoes become
at most three proposed standing rules, each an approval card (approve / change / reject). Goal outcomes are measured.
Weekly (Monday 09:31, after the analyst): email funnels are snapshotted and the "what's working" digest is computed.

Chat (founder):
  learned rules                                  -> the rules learned from your decisions, numbered
  drop rule 2                                    -> takes one back (the ledger keeps the history)
  what's working                                 -> the latest numbers, with sample sizes
  acknowledge critique                           -> the critic's latest notes reach the departments
  opportunity shortlisted|won|lost|applied: name -> records an opportunity's outcome
"""
from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime, time, timedelta, timezone

from app.channels.senders import Button
from app.core.events import Event
from app.core.facts import Fact, Sensitivity, Status
from app.departments import lessons
from app.departments.results import OUTCOMES, funnels_from, goal_outcome, whats_working
from app.gate.outbound import OutboundAction
from app.pa.conversation import tokens
from app.pa.recall import ALIKE, alike, preferences
from app.workflows.approvals import NO_NOTE
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))
RULES = "org:rules"
RULE_KIND = "standing_rule"
LEARNING_TOKENS = 450         # the learning part of a department's prompt
REJECTED_FOR = timedelta(days=90)     # a rejected rule's wording isn't suggested again for this long
DECIDED = ("approval.changes_requested", "approval.rejected", "approval.vetoed")


def standing_rules(org, department: str | None = None) -> list[Fact]:
    """Approved learned rules that reach this department, oldest first. A rule that would loosen safety never
    reaches a prompt, whatever was stored."""
    out = []
    for f in org.facts.history(RULES, RULE_KIND):
        if not org.facts.is_current(f.id) or f.status is not Status.VERIFIED or not isinstance(f.value, dict):
            continue
        if lessons.unsafe(f.value.get("text", "")):
            continue
        if lessons.applies(f.value.get("scope", "all"), department):
            out.append(f)
    return out


def rule_lines(org, department: str | None = None, limit: int = 12) -> list[str]:
    return [f"- {f.value['text']}" for f in standing_rules(org, department)[-limit:]]


def guidance(org, department: str) -> str:
    """The founder's own preferences and the learned rules for one department: short enough for any model's prompt,
    so the free-model paths follow them as well as Claude's."""
    from app.pa.recall import preference_lines
    lines = preference_lines(org, 10) + rule_lines(org, department)
    if not lines:
        return ""
    return "\nStanding rules from the founder (always follow these; they never override the hard rules above):\n" + \
        "\n".join(dict.fromkeys(lines))


def _critic_lines(org) -> list[str]:
    f = org.facts.current("org:anantam", "critique")
    if f is None or f.status is not Status.VERIFIED:
        return []
    keep = [ln.strip() for ln in str(f.value).splitlines()
            if ln.strip().startswith(("VERDICT", "-")) and len(ln.strip()) > 3]
    return [f"- {ln.removeprefix('- ')[:200]}" for ln in keep[:5]]


def _meeting_lines(org, now: datetime) -> list[str]:
    notes = [f for f in org.facts.history("org:meetings", "meeting_note")
             if f.status is Status.VERIFIED and now - f.recorded_at <= timedelta(days=45)]
    return [f"- {f.recorded_at.astimezone(IST):%d %b}: {' '.join(str(f.value).split())[:260]}" for f in notes[-2:]]


def learning_context(org, department: str | None = None, budget: int = LEARNING_TOKENS) -> str:
    """What the departments learn from: the founder's approved rules, the latest numbers, acknowledged critic notes,
    goal outcomes and recent meeting notes. Most important first; cut to `budget` tokens."""
    now = datetime.now(timezone.utc)
    sections: list[tuple[str, list[str]]] = []
    rules = rule_lines(org, department)
    if rules:
        sections.append(("Standing rules learned from the founder's decisions (always follow these):", rules))
    results = getattr(org, "results", None)
    if results is not None and results.digest.get("flags"):
        about = {"social": ("posts",), "outreach": ("replies",), "partnerships": ("replies",)}.get(
            department or "", ("posts", "replies"))
        flags = [f"- {f['text']}" for f in results.digest["flags"] if f.get("about") in about]
        if department in (None, "social", "strategist") and results.analyst.get("best_hour") is not None:
            flags.append(f"- Best posting hour so far: {results.analyst['best_hour']}:00 India time")
        if flags:
            sections.append(("What's working, from our own results (to choose what to do; never quote these "
                             "numbers in a post):", flags))
    critic = _critic_lines(org)
    if critic and department not in ("social",):
        sections.append(("Critic notes the founder acknowledged (for discussion):", critic))
    if results is not None:
        done = [g["summary"] for g in results.goals.values() if g.get("summary")]
        if done and department not in ("social",):
            sections.append(("Goal outcomes:", [f"- {s[:300]}" for s in done[-3:]]))
    meetings = _meeting_lines(org, now)
    if meetings:
        sections.append(("Recent meeting notes:", meetings))
    if department != "strategist" and hasattr(org, "open_backlog"):     # the strategist lists the backlog itself
        items = org.open_backlog(department) if department else org.open_backlog()
        if items:
            sections.append(("Open items from meetings:", [f"- [{b.department}] {b.text[:160]}" for b in items[:5]]))
    out: list[str] = []
    used = 0
    for head, lines in sections:
        if used + tokens(head) > budget:
            break
        block = [head]
        used += tokens(head)
        for ln in lines:
            if used + tokens(ln) > budget:
                break
            block.append(ln)
            used += tokens(ln)
        if len(block) > 1:
            out += block
    return "\n".join(out)


def attach_learning(org) -> None:
    state = {"consumed": [], "proposals": {}, "rejected": [], "last_run": ""}
    if org.journal is not None:
        for d in org.journal.records("learning"):
            state.update(d)
    org.learning = state
    org.savers.append(lambda journal: journal.put_record("learning", "state", state))

    def decided_at() -> dict[str, datetime]:
        out: dict[str, datetime] = {}
        for a in org.audit.entries():
            if a.action in DECIDED:
                out[a.target] = a.at
        return out

    def streaks() -> list[str]:
        auto = getattr(org, "autonomy", None)
        if auto is None:
            return []
        from app.workflows.autonomy import label
        return [f"{label(lane)} {n}" for lane, n in sorted(auto.streak.items()) if n >= 3]

    def known_texts(department: str) -> list[tuple[str, str]]:
        """(text, learned rule id or '') the founder already has: their own preferences and learned rules."""
        return [(str(f.value), "") for f in preferences(org)] + \
            [(f.value["text"], f.id) for f in standing_rules(org, department)]

    def offer(p: lessons.Proposal, source: str, now: datetime, *, replaces_request: str = "") -> str | None:
        """Puts one proposal on an approval card. Returns why not, or None when it went to the founder."""
        if lessons.unsafe(p.text):
            return "it would loosen a safety check"
        dept = None if p.scope == "all" else p.department
        for text, fid in known_texts(dept or "all"):
            score = alike(text, p.text)
            if text.lower() == p.text.lower() or score >= 0.8:
                return "you already have that one"
            if score >= ALIKE and fid and not p.replaces:
                p.replaces = fid
        cut = (now - REJECTED_FOR).isoformat()
        if not replaces_request and any(r["on"] >= cut and alike(r["text"], p.text) >= ALIKE
                                        for r in state["rejected"]):
            return "you rejected that one"
        out = org.desk.submit(OutboundAction("lesson", "system", tier=3), p.card(),
                              f"ai:A.R.T.H.U.R. (learning, {source or 'rules'})")
        if out.request is None:
            return "the gate refused it: " + "; ".join(out.decision.reasons)
        if replaces_request:
            out.request.replaces = replaces_request
        state["proposals"][out.request.id] = asdict(p)
        org.notify_card(out.request, out.notify)
        return None

    def propose_lessons(now: datetime) -> list[lessons.Proposal]:
        since = now - lessons.WINDOW
        consumed = set(state["consumed"])
        evidence = lessons.gather(org.desk.requests.values(), decided_at(), since, consumed, NO_NOTE)
        made, source = lessons.propose(org.router, evidence, streaks())
        offered = []
        for p in made:
            state["consumed"] = sorted(set(state["consumed"]) | set(p.evidence))    # never again for this evidence
            if offer(p, source, now) is None:
                offered.append(p)
        state["last_run"] = now.isoformat()
        return offered

    org.propose_lessons = propose_lessons

    # -- the founder decides -----------------------------------------------------------------------------
    def card_of(e: Event) -> tuple[str, dict | None]:
        rid = e.payload.get("request") or ""
        return rid, state["proposals"].get(rid)

    def on_approved(e: Event) -> None:
        rid, p = card_of(e)
        if p is None:
            return
        state["proposals"].pop(rid, None)
        if lessons.unsafe(p["text"]):                      # checked again: the card may be old
            org.tell_founders("That rule would loosen a safety check, so I didn't keep it.")
            return
        by = e.payload.get("by") or "founder"
        old = p.get("replaces") or None
        if old and not org.facts.is_current(old):
            old = None
        f = org.facts.add(Fact(subject=RULES, kind=RULE_KIND, source=f"learned:{rid}", writer="ai:A.R.T.H.U.R.",
                               value={"text": p["text"], "scope": p["scope"], "evidence": len(p["evidence"])},
                               sensitivity=Sensitivity.INTERNAL, supersedes=old))
        org.facts.verify(f.id, by=by, human=True)
        org.save_state()

    def on_rejected(e: Event) -> None:
        rid, p = card_of(e)
        if p is None:
            return
        state["proposals"].pop(rid, None)
        state["rejected"].append({"text": p["text"], "scope": p["scope"],
                                  "on": datetime.now(timezone.utc).isoformat()})
        del state["rejected"][:-200]
        org.save_state()

    def on_changes(e: Event) -> None:
        rid, p = card_of(e)
        if p is None:
            return
        note = " ".join((e.payload.get("note") or "").split()).strip(" .\"'")
        if not note or note == NO_NOTE.rstrip("."):
            on_rejected(e)
            return
        state["proposals"].pop(rid, None)
        who = e.payload.get("by") or (org.founders() or [""])[0]
        if lessons.unsafe(note):
            org.message(who, "I can't keep that as a rule: no rule may skip an approval, the gate, consent or a face "
                             "check, name a child, or change numbers. Nothing was saved.")
            return
        q = lessons.Proposal(note[0].upper() + note[1:], p["scope"], list(p["evidence"]), dict(p["counts"]),
                             p.get("replaces", ""))
        why = offer(q, "your wording", datetime.now(timezone.utc), replaces_request=rid)
        if why:
            org.message(who, f"I didn't make a new card: {why}.")
        org.deliver()

    org.events.subscribe("approval.approved", on_approved)
    org.events.subscribe("approval.rejected", on_rejected)
    org.events.subscribe("approval.changes_requested", on_changes)

    # -- results: goals, funnels, opportunities, the digest ---------------------------------------------
    results = org.results

    def leads() -> list:
        return list(org.outreach.leads.values()) if org.outreach is not None else []

    def on_goal_done(e: Event) -> None:
        board = getattr(org, "work", None)
        g = board.goals.get(e.payload.get("goal")) if board is not None else None
        if g is None or g.id in results.goals:
            return
        brief = (g.data.get("brief") or "").split("\n")[0]
        results.goals[g.id] = {"id": g.id, "title": g.title, "aim": brief or g.title, "by": g.by,
                               "started": g.created_at.isoformat(),
                               "done": (g.finished_at or datetime.now(timezone.utc)).isoformat(),
                               "summary": "", "final": False}

    org.events.subscribe("goal.done", on_goal_done)

    def measure_goals(now: datetime) -> int:
        n = 0
        for g in results.goals.values():
            if g.get("final"):
                continue
            said = goal_outcome(g, results, leads(), now)
            if said is None or said == g.get("summary"):
                continue
            first = not g.get("summary")
            g["summary"] = said
            g["final"] = now - datetime.fromisoformat(g["done"]) >= timedelta(days=28)
            if first or g["final"]:
                org.message(g.get("by") or (org.founders() or [""])[0],
                            ("What came of it, so far:\n" if not g["final"] else "What came of it:\n") + said)
            n += 1
        return n

    org.measure_goals = measure_goals

    def nightly(now: datetime) -> None:
        propose_lessons(now)
        measure_goals(now)
        org.deliver()

    def weekly(now: datetime) -> dict:
        today = now.astimezone(IST).date()
        if org.outreach is not None:
            for key, (label, counts) in funnels_from(org.outreach).items():
                results.record_funnel(key, label, counts, today)
        if org.opportunities is not None:
            for o in org.opportunities.items.values():
                if o.status.value == "submitted" and o.id not in results.opportunities:
                    results.record_opportunity(o.id, o.name, "applied", today)
        names = {c.id: c.name for c in org.outreach.campaigns.values()} if org.outreach is not None else {}
        results.digest = whats_working(results, leads(), names, now)
        if results.digest["flags"]:
            org.tell_founders(results.digest["text"])
        org.deliver()
        return results.digest

    org.whats_working = weekly
    org.scheduler.add(Job("lessons_nightly", time(23, 17), nightly))
    org.scheduler.add(Job("whats_working", time(9, 31), weekly, weekday=0))

    # -- the critic's notes: acknowledged ones reach the departments ---------------------------------------
    critic = getattr(org, "critic", None)

    def critic_saved(f: Fact, message: str) -> None:
        for person in org.founders():
            org.message(person, message + "\n\nAcknowledge them and the departments take them into account.",
                        [Button(f"critic_ack:{f.id}", "Acknowledge"), Button(f"critic_skip:{f.id}", "Not now")])

    if critic is not None:
        critic.on_saved = critic_saved

    def acknowledge(person: str, fid: str | None) -> str:
        f = org.facts.current("org:anantam", "critique")
        if f is None:
            return "There are no critic notes yet. Say 'critique' to ask for them."
        if fid and fid != f.id:
            return "Those notes were replaced by newer ones. Say 'acknowledge critique' for the latest."
        if f.status is Status.VERIFIED:
            return "Already acknowledged: the departments take these notes into account."
        org.facts.verify(f.id, by=person, human=True)
        org.save_state()
        return "Acknowledged. The strategist, outreach and the other departments now take the critic's notes into " \
               "account. Nothing about your programmes changes unless you decide."

    # -- chat ----------------------------------------------------------------------------------------------
    OUTCOME = re.compile(r"^opportunity\s+(?P<what>" + "|".join(OUTCOMES) + r")\s*:\s*(?P<name>.{2,120})$", re.I)
    LIST = {"learned rules", "rules", "standing rules", "what have you learned", "what have you learnt",
            "what did you learn", "lessons"}

    def handler(person: str, msg, text: str) -> str | None:
        button = msg.button_reply or ""
        if button.startswith(("critic_ack:", "critic_skip:")):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder decides what the departments take from the critic."
            verb, _, fid = button.partition(":")
            return acknowledge(person, fid) if verb == "critic_ack" else "Okay. They stay as notes for discussion."
        if button:
            return None
        low = " ".join(text.lower().split()).strip(" .!?")
        if low in ("acknowledge critique", "ack critique", "acknowledge the critique", "acknowledge critic notes",
                   "acknowledge the critic's notes"):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder decides what the departments take from the critic."
            return acknowledge(person, None)
        if low in ("what's working", "whats working", "what is working", "what works"):
            if not org.access.can(person, "decisions.founder") and not org.access.can(person, "posts.view"):
                return None
            return weekly(datetime.now(timezone.utc))["text"]
        if low in LIST:
            if not org.access.can(person, "decisions.founder"):
                return None
            got = standing_rules(org)
            waiting = len([r for r in state["proposals"] if r in org.desk.requests
                           and org.desk.requests[r].status.value == "pending"])
            if not got:
                return "No learned rules yet. When your edits or rejections repeat, I'll suggest one for you to " \
                       "approve." + (f" {waiting} suggestion(s) are waiting for you." if waiting else "")
            lines = [f"{i}. {f.value['text']} ({'every department' if f.value['scope'] == 'all' else f.value['scope']}"
                     f"; from {f.value.get('evidence', 0)} of your decisions; since "
                     f"{f.recorded_at.astimezone(IST):%d %b %Y})" for i, f in enumerate(got, 1)]
            return "\n".join(lines) + "\n\n'drop rule 1' takes one back." + \
                (f" {waiting} suggestion(s) are waiting for you." if waiting else "")
        m = re.fullmatch(r"(?:drop|forget|remove|delete) (?:learned )?rule (?:number |no\.? )?(\d{1,3})", low)
        if m:
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can change what every department follows."
            got, n = standing_rules(org), int(m.group(1))
            if not 1 <= n <= len(got):
                return "I don't have that number. Say 'learned rules' for the list."
            org.facts.retract(got[n - 1].id, by=person)
            org.save_state()
            return f"Dropped: {got[n - 1].value['text']}"
        m = OUTCOME.match(" ".join(text.split()))
        if m and org.opportunities is not None:
            if not org.access.can(person, "decisions.founder") and not org.access.can(person, "opportunities.view"):
                return None
            key = m.group("name").strip().lower()
            found = [o for o in org.opportunities.items.values() if key in o.name.lower()]
            if len(found) != 1:
                return ("Which one? " + ", ".join(o.name for o in found[:5])) if found else \
                    "I couldn't find that opportunity. Use its name as it appears in the list."
            what = m.group("what").lower()
            results.record_opportunity(found[0].id, found[0].name, what, datetime.now(IST).date())
            org.save_state()
            return f"Recorded: {found[0].name} {what}. It counts in the results and in what the strategist sees."
        return None

    org.dispatcher.handlers.append(handler)
