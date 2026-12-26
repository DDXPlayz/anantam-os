"""The everyday things people say to an assistant, that no department owns (ADR-0021).

Tried after every department's own commands and before anything is left to a model or filed as an "idea":
questions the records answer, corrections, changes to the newest draft, jobs for someone on the team, approving in
words, "say that again" and small talk. Where A.R.T.H.U.R. can't do something, it says so instead of noting it down.
"""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.core.events import Event
from app.departments.publisher import caption_of
from app.pa import answers, hinglish
from app.pa.reminders import find_date
from app.pa.when import understand
from app.plain import edits
from app.workflows.approvals import ApprovalStatus, action_label
from app.workflows.handoffs import Handoff, HandoffStatus, card_buttons, card_text

IST = timezone(timedelta(hours=5, minutes=30))
_IT = (r"(?:it|this|that|them|these|those|all|everything|"
       r"(?:the|that|this|my) (?:last |latest |new )?(?:post|draft|email|card|caption|one)|"
       r"all of (?:it|them)|all (?:the )?(?:posts|approvals|drafts|cards))")
DECIDE = re.compile(rf"(?:yes,? )?(?:approved?|accept|reject|publish|post|send|delete|discard|scrap|bin|cancel) {_IT}"
                    r"(?: out)?(?: now| please| right away)*|(?:approved?|reject(?:ed)?)")
CHANGE = re.compile(
    rf"(?:can you |could you |please )*(?:(?:make|rewrite|redo|rephrase|reword) {_IT}\b.*|"
    r"(?:change|fix|drop|remove|shorten|lengthen|update) (?:the |its |those |all )?(?:hashtags?|caption|tone|ending|"
    r"opening|title|"
    rf"wording|first line|last line|emojis?)\b.*|(?:shorten|rewrite|redo|rephrase) {_IT}|"
    r"(?:a (?:bit|little) |much )?(?:shorter|longer|simpler|punchier|(?:more|less) \w+)(?: please)?)", re.I)
EXACT = re.compile(r"(?:please )?(?:replace|change|swap|say|write|use|add|put|include|start|end|remove|drop|delete|no|"
                   r"fewer|less|only|take out|get rid of|don'?t mention)\b", re.I)
PLAN = re.compile(rf"(?:schedule|post|publish|put) {_IT}(?: out| up)? (?:for |on |at |in )?(?P<when>.+)", re.I)
CORRECT = re.compile(
    r"(?:(?:sorry|no|oops|wait|actually|correction|i meant)[\s,:-]*)+(?:it was |there were |we had |make (?:it|"
    r"that) )?(?P<n>\d{1,4})"
    r"\s*(?:kids|students|children|bachche|bacche|people)?(?:[\s,]*(?:not|instead of) \d{1,4})?(?:\s*(?:kids|"
    r"students|children))?|"
    r"(?:it was|there were|make (?:it|that)|change (?:it|that) to) (?P<n2>\d{1,4})\s*(?:kids|students|children|"
    r"bachche|bacche)?"
    r"(?:[\s,]*(?:not|instead of) \d{1,4})?|"
    r"(?P<n3>\d{1,4}) (?:kids|students|children)?\s*,? ?not \d{1,4}(?: (?:kids|students|children))?", re.I)
AGAIN = re.compile(r"(?:can you |please )*(?:repeat (?:that|it)?|say (?:that|it) again|what did you (?:just )?say|"
                   r"come again|pardon|"
                   r"repeat|once more|phir se (?:bolo|batao)|kya bola)(?: please)?")
ENOUGH = re.compile(r"(?:no|nope|nah|nahi+|never ?mind|forget (?:it|that|about it)|leave it|stop|wait|hold on|"
                    r"cancel|ruko|"
                    r"rehne do|chhodo|not now|no thanks|nothing|that'?s all|that'?s it)(?: thanks| please)?")
PRAISE = re.compile(r"(?:good|great|nice|excellent|amazing|awesome|perfect|brilliant|well done|love it|shabash|"
                    r"badhiya|mast|"
                    r"good (?:job|work|one)|great (?:job|work)|nice (?:job|work|one)|you'?re the best|sahi hai)"
                    r"(?: (?:job|work|arthur|man|bro|yaar))?")
BYE = re.compile(r"(?:good ?night|bye|goodbye|see you|see ya|talk later|gn|shubh ratri)(?: arthur)?")
HELP = re.compile(r"(?:can you |please )?help(?: me)?(?: out)?|i need help|madad karo")
JOB = re.compile(r"^(?P<verb>ask|tell|get|have)\s+(?P<who>[A-Za-z][\w'-]*(?: "
                 r"[A-Z][\w'-]*)?)\s+to\s+(?P<what>.{3,300})$|"
                 r"^(?:assign|give|hand)\s+(?P<what2>.{3,200}?)\s+to\s+(?P<who2>[A-Za-z][\w'-]*(?: [A-Z][\w'-]*)?)"
                 r"(?P<rest2>\s+(?:by|before|on)\s+.+)?$", re.I)
OUTSIDE = re.compile(
    r"^(?:(?:please|can you|could you)\s+)*(?:(?P<call>call|phone|ring|dial)\s+(?P<who>.{2,60})|"
    r"(?:send|drop)\s+(?:an?\s+)?(?:whats ?app|text|sms|message|msg)(?:\s+message)?\s+to\s+(?P<who2>.{2,40}?)"
    r"(?:\s+(?:saying|that|about|to say)\s+(?P<text>.+))?|"
    r"(?:whats ?app|text|message|msg)\s+(?P<who3>.{2,40}?)(?:\s+(?:saying|that|about|to say)\s+(?P<text3>.+))?)$", re.I)
NOT_PEOPLE = {"me", "us", "you", "them", "him", "her", "everyone", "everybody", "it", "this", "that", "people", "the",
              "my", "our", "a", "an", "someone", "somebody", "all", "arthur"}
RECENT = timedelta(hours=48)


def attach_everyday(org) -> None:
    d = org.dispatcher

    def member(name: str) -> str | None:
        """The person on the team with this name, if exactly one fits."""
        want = name.lower().replace(" ", "_")
        people = set(d.team.values())
        if want in people:
            return want
        hits = [p for p in people if p.split("_")[0] == want.split("_")[0]]
        return hits[0] if len(hits) == 1 else None

    def newest(person: str, *, waiting: bool = True, kinds: tuple[str, ...] = ("post", "email")):
        """The draft "it" means: the one our conversation last referred to, if it still fits, else the newest one
        this person can decide on, from the last two days."""
        since = datetime.now(timezone.utc) - RECENT
        ok = (ApprovalStatus.PENDING,) if waiting else (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)
        fits = [r for r in org.desk.requests.values() if r.status in ok and r.action.kind in kinds
                and r.created_at >= since and org.access.can(person, r.needs)
                and r.id not in org.publisher.published]
        conversation = getattr(org, "conversation", None)
        ref = conversation.last_ref(person, "approval") if conversation is not None else None
        talked = next((r for r in fits if ref is not None and r.id == ref["id"]), None)
        return talked or max(fits, key=lambda r: r.created_at, default=None)

    def bring_up(person: str) -> str:
        if not any(org.access.can(person, r.needs) for r in org.desk.pending()):
            return "Nothing is waiting for your approval."
        return ("I need your tap on the card itself, so nothing goes out by mistake. " + org.show_waiting(person))

    def change(person: str, text: str) -> str | None:
        r = newest(person)
        if r is None:
            return ("Which draft? None from the last two days is waiting for you."
                    if re.search(r"\b(hashtag|caption|tone|wording|post|draft|short|long|"
                    r"formal)", text, re.I) else None)
        reply = org.desk.request_changes(r.id, person, text)
        head = " ".join(r.draft.split())[:60]
        return f"On it, for the {action_label(r.action).lower()} (\"{head}...\"). {reply or ''}".strip()

    def plan(person: str, when: str) -> str | None:
        got = understand(when, datetime.now(timezone.utc))
        if got is None or re.search(r"\w{4,}", got.what):
            return None
        r = newest(person, waiting=False, kinds=("post",))
        if r is None:
            return "Which post? I have no draft of yours from the last two days."
        before, org.planner.schedule[r.id] = org.planner.schedule.get(r.id), got.at.isoformat()
        org.undo.did(person, "plan", f"{action_label(r.action).lower()} given a time", request=r.id, before=before,
                     after=got.at.isoformat())
        org.save_state()
        at = f"{got.at.astimezone(IST):%a %d %b at %H:%M}"
        return (f"The {action_label(r.action).lower()} is set for {at}." if r.status is ApprovalStatus.APPROVED else
                f"Set for {at}. It still needs your approval on the card before then, or it stays where it is.")

    def correct(k: str, person: str, n: int) -> str | None:
        """'Actually it was 45' after a report was confirmed."""
        if k not in d.recent_session:
            return None
        aid, at = d.recent_session[k]
        if datetime.now(timezone.utc) - at > RECENT:
            return None
        old = org.facts.current(f"activity:{aid}", "participant_count")
        if old is not None and int(old.value) != n:
            org.undo.did(person, "count", f"number of students changed from {old.value} to {n}", activity=aid,
                         old=int(old.value), new=n)
        return correct_count(aid, person, n)

    def correct_count(aid: str, person: str, n: int) -> str | None:
        """Fix the number, and any draft that used the old one."""
        subject = f"activity:{aid}"
        old = org.facts.current(subject, "participant_count")
        if old is None:
            return None
        if int(old.value) == n:
            return f"That's what I have: {n} students."
        org.facts.correct(old.id, n, by=person)
        stale = [r for r in org.desk.pending() if old.id in r.action.fact_claims]
        for r in stale:
            r.status, r.decided_by, r.note = ApprovalStatus.REJECTED, person, "the number was corrected"
            org.audit.record(person, "approval.replaced", r.id, "rejected", r.note)
        out = [r for r in org.desk.requests.values() if r.status is ApprovalStatus.APPROVED
               and old.id in r.action.fact_claims]
        if stale:
            org.social.on_activity_confirmed(Event(type="activity.confirmed", source="pa", subjects=(subject,),
                                                   payload={"by": person}))
        org.save_state()
        return (f"Corrected: {n} students, not {old.value}." + (" The draft with the old number is withdrawn and a new "
                                                               "one is on its way." if stale else "")
                + (f" Careful: {len(out)} post(s) with {old.value} were already approved, so check "
                r"those." if out else ""))

    org.correct_count = correct_count

    def job(person: str, m: re.Match) -> str | None:
        """Pass a job on to someone on the team, because this person asked for it."""
        name = (m.group("who") or m.group("who2")).strip()
        what = ((m.group("what") or m.group("what2")) + (m.group("rest2") or "")).strip(" .")
        if name.lower().split()[0] in NOT_PEOPLE:
            return None
        to = member(name)
        if to is None:
            if not (name[0].isupper() or m.group("verb")):
                return None
            if m.group("verb") and m.group("verb").lower() in ("get", "have"):
                return None
            return (f"{name} isn't on the team here, so I can't pass that on. Add them with 'new account: {name} | "
            r"role', "
                    f"or say 'remind me to ask {name.split()[0]} tomorrow'.")
        if to == person:
            return None
        if not (org.access.can(person, "decisions.founder") or org.access.can(person, "people.manage")):
            return "Only the founder, or someone who manages people, can give jobs to others."
        found = find_date(what, datetime.now(IST).date())
        due = found[0] if found and found[0] >= datetime.now(IST).date() else None
        who = org.address(person) if org.address(person) not in ("sir", "ma'am") else person.capitalize()
        h, _ = org.handoffs.create(Handoff(
            title=what[0].upper() + what[1:], why=f"{who} asked for this.",
            steps=["Do it, then tap Done.", "If something is in the way, tap Can't and say what."],
            needs="", source=f"asked:{person}", owner=to, due=due, status=HandoffStatus.CLAIMED))
        org.message(to, card_text(h), card_buttons(h))
        org.undo.did(person, "job", f"job passed to {to}: {h.title}", id=h.id)
        org.save_state()
        reach = "" if org.chat_ids(to) else " They have no chat linked, so they'll see it when they sign in."
        return f"Passed on to {to}: {h.title}" + (f" (by "
        rf"{due:%a %d %b})" if due else "") + f". I'll tell you when it's done.{reach}"

    def on_job(e: Event) -> None:
        src = str(e.payload.get("source", ""))
        if src.startswith("asked:"):
            h = org.handoffs.items.get(e.payload.get("id"))
            by, person = e.payload.get("by"), src.split(":", 1)[1]
            if h is not None and by != person:
                org.message(person, f"{by} finished: {h.title}" if e.type == "handoff.done" else
                            f"{by} can't do this: {h.title}. They said: {h.note}")

    org.events.subscribe("handoff.done", on_job)
    org.events.subscribe("handoff.cant", on_job)

    def outside(person: str, m: re.Match) -> str | None:
        who = (m.group("who") or m.group("who2") or m.group("who3")).strip(" .")
        if who.lower().split()[0] in NOT_PEOPLE - {"me", "the", "my", "our"} or re.search(r"\b(meeting|vote|"
        r"it)\b", who, re.I):
            return None
        said = m.group("text") or m.group("text3")
        if m.group("call"):
            return (f"I can't make phone calls. I can remind you ('remind me to call "
            rf"{who if who != 'me' else 'back'} at 5pm') "
                    "or write an email ('write an email to ...').")
        to = member(who)
        if to and said:
            org.message(to, said)
            org.undo.did(person, "", f"message sent to {to}: {said}", how=f"they have it. Send {to} a new message to "
                         "correct it.")
            return f"Sent to {to}: {said}" if org.chat_ids(to) else f"{to} has no chat linked; it's on their screen."
        return (f"I can only message people on the team, and {who} isn't one of them. I can write them an email if "
        r"you give "
                f"me the address: 'write an email to {who} about ...'.") if not to else f"What should I tell {to}?"

    def handler(person: str, msg, text: str) -> str | None:
        if msg.button_reply or msg.has_media or not text:
            return None
        k = d.key(msg)
        raw = re.sub(r"\s+", " ", text).strip(" .!?")
        low = raw.lower().replace("’", "'")
        open_question = k in d.pending or k in d.pending_intake or k in d.pending_upcoming or k in d.maybe_report
        m = CORRECT.fullmatch(low)
        if m and k not in d.pending_intake:
            reply = correct(k, person, int(m.group("n") or m.group("n2") or m.group("n3")))
            if reply is not None:
                return reply
        if AGAIN.fullmatch(low):
            return d.last_reply.get(person) or "I haven't said anything yet."
        if not open_question:
            if ENOUGH.fullmatch(low):
                return ("Okay. (To stop everything going out, say 'pause everything'.)" if low.startswith("stop") else
                        "Okay.")
            if DECIDE.fullmatch(low):
                return bring_up(person)
        if PRAISE.fullmatch(low):
            return f"Thank you, {org.address(person)}."
        if BYE.fullmatch(low):
            return f"Good night, {org.address(person)}. I'll keep watch." if re.search(r"night|gn|ratri", low) else \
                f"Until later, {org.address(person)}."
        if HELP.fullmatch(low):
            from app.pa.brain import HELP as HELP_TEXT
            return HELP_TEXT
        m = PLAN.fullmatch(raw)
        if m:
            reply = plan(person, m.group("when"))
            if reply is not None:
                return reply
        if CHANGE.fullmatch(raw):
            reply = change(person, raw)
            if reply is not None:
                return reply
        r = newest(person, kinds=("post",))
        if r is not None and EXACT.match(raw):
            e = edits.edit(caption_of(r.draft), raw)
            if e.exact and e.did and not e.left:             # it names words that are really in the draft
                return change(person, raw)
        reply = answers.answer(org, person, text)
        if reply is not None:
            return reply
        m = JOB.match(raw)
        if m:
            reply = job(person, m)
            if reply is not None:
                return reply
        m = OUTSIDE.match(raw)
        if m:
            return outside(person, m)
        english = hinglish.to_english(raw)                  # the same request again, in the words the rules know
        if english is None:
            return None
        for h in list(d.handlers):
            reply = h(person, replace(msg, text=english), english)
            if reply is not None:
                return reply
        return None

    d.handlers.append(handler)
