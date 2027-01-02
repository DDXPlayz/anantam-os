"""Undo, action by action (ADR-0023). The book itself is app/pa/undo.py.

  undo, take that back        -> the last thing this person did
  undo the reminder, undo W12 -> the newest thing that matches, after a "yes"
  what can you undo           -> the last few, newest first

What has already left (an email, a post that is up) stays out: the reply says so and says what still helps.
"""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from app.core.events import Event
from app.departments.opportunities import OppStatus
from app.departments.outreach import CampaignStatus, Stage
from app.identity.assurance import NeedsConfirm, need_strong
from app.pa.dispatcher import NO, YES
from app.pa.reminders import ActivityStatus
from app.pa.undo import CantUndo
from app.workflows.approvals import ApprovalStatus, action_label
from app.workflows.autonomy import lane_of
from app.workflows.handoffs import HandoffStatus
from app.workflows.work import WorkStatus

IST = timezone(timedelta(hours=5, minutes=30))
SHOWN = 5
_START = r"(?:(?:please|oops|sorry|no|wait|arthur|can you|could you)[\s,]+)*"
UNDO = re.compile(_START + r"(?:undo|revert|take (?:that|it|this) back|take back)(?:\s+(?:it|that|this|"
                  r"(?:the |my )?last (?:one|thing|step|action|message)|what (?:i|you) just did))?(?: please)?", re.I)
UNDO_WHICH = re.compile(_START + r"(?:undo|revert)\s+(?:the |my |that )?(?P<what>.{2,80})", re.I)
LIST = re.compile(r"(?:what (?:can|could) (?:you|i) undo|show (?:me )?undo|undo list)", re.I)


def attach_undo(org) -> None:
    book, d = org.undo, org.dispatcher
    if org.journal is not None:
        for saved in org.journal.records("undo"):
            book.load(saved)
    org.savers.append(lambda journal: journal.put_record("undo", "state", book.dump()))
    d.preprocessors.insert(0, lambda person, msg: book.heard(person))
    d.did = book.did

    def undoer(kind: str):
        def keep(fn):
            book.undoers[kind] = fn
            return fn
        return keep

    # -- reminders and the to-do list: rows put back as they were -------------------------------------
    @undoer("rows")
    def rows(person: str, data: dict) -> str:
        store = {"reminder": org.personal_reminders, "todo": org.todos, "follow_up": org.follow_ups}[data["store"]]
        for rid, after in data["after"].items():
            if store.get(rid) != after:
                raise CantUndo("it has changed since. Say 'reminders' or 'my list' to see where it is.")
        for rid, before in data["before"].items():
            if before is None:
                store[rid]["done"] = True
            else:
                store[rid] = dict(before)
        return ""

    # -- approvals ------------------------------------------------------------------------------------
    def note_decision(e: Event) -> None:
        r = org.desk.requests.get(e.payload.get("request"))
        if r is None or e.payload.get("auto") or not e.payload.get("by"):
            return
        verb = e.type.partition(".")[2]
        head = " ".join(r.draft.split())[:50]
        book.did(e.payload["by"], "approval", f"{verb} {action_label(r.action).lower()} (\"{head}...\")",
                 request=r.id, verb=verb)

    org.events.subscribe("approval.approved", note_decision)
    org.events.subscribe("approval.rejected", note_decision)

    def pull_back_post(r) -> None:
        out, pub = org.publisher.published.get(r.id), org.publisher
        if r.id in pub.going:
            raise CantUndo("it is going out at this moment. Delete it on the platform if it must come down.")
        if pub.may_be_up(r.id):
            raise CantUndo("it may already be up: I was cut off while posting it. Look on the platform, and delete it "
                           "there if it must come down.")
        if out == "manual":
            job = next((h for h in org.handoffs.items.values() if h.source == f"post:{r.id}"), None)
            if job is not None and job.status is HandoffStatus.DONE:
                raise CantUndo(f"{job.done_by} has already posted it. Delete it on the platform if it must come down.")
            if job is not None and job.active:
                job.status, job.note = HandoffStatus.CANT, "the approval was taken back"
                told = [job.owner] if job.owner else org.access.holders(job.needs)
                for p in told:
                    org.message(p, f"Please don't post this one after all, the approval was taken back: {job.title}.")
            pub.published.pop(r.id)
        elif out:
            raise CantUndo("it is already posted. Delete it on the platform if it must come down.")
        if r.id in pub.held:
            pub.held.remove(r.id)
        pub.waiting.pop(r.id, None)

    def pull_back_campaign(r) -> str:
        o = org.outreach
        c = next((c for c in o.campaigns.values() if c.request_id == r.id), None)
        if c is None:
            raise CantUndo("the email has already left. A short follow-up is the way to correct it.")
        mandate = next((m for m in org.mandates.values() if c.id in m.campaign_ids), None)
        if mandate is not None and len(mandate.campaign_ids) > 1:
            raise CantUndo("it has replaced an earlier pitch and leads moved over to it. Say 'pause outreach' to hold "
                           "every email instead.")
        c.status = CampaignStatus.PENDING
        org.gate.approved_campaigns.discard(c.id)
        gone = 0
        for lead in o.leads.values():
            if lead.campaign_id == c.id:
                if lead.stage is Stage.QUEUED:
                    lead.campaign_id, lead.stage = None, Stage.FOUND
                elif any(t["kind"] == "email" for t in lead.touches):
                    gone += 1
        return f" {gone} email(s) had already gone out; no follow-ups go to them unless you approve it again." \
            if gone else ""

    def pull_back_batch(r) -> str:
        keys = [i["key"] for i in org.email_batches.get(r.id, [])]
        gone = sum(org.outreach.ledger.get(k) is not None for k in keys)
        if keys and gone == len(keys):
            raise CantUndo("all of those emails have already left.")
        org.outreach.unclear(keys)
        return f" {gone} of {len(keys)} had already gone out; the rest are held." if gone else ""

    @undoer("approval")
    def approval(person: str, data: dict) -> str:
        r = org.desk.requests.get(data["request"])
        was = ApprovalStatus.APPROVED if data["verb"] == "approved" else ApprovalStatus.REJECTED
        if r is None or r.status is not was or r.decided_by != person \
                or any(x.replaces == r.id for x in org.desk.requests.values()):
            raise CantUndo("it has been decided again or rewritten since. Say 'show me what's waiting'.")
        kind, more = r.action.kind, ""
        if was is ApprovalStatus.APPROVED:
            if kind == "post" and r.action.channel != "blog":
                pull_back_post(r)
            elif kind == "email":
                more = pull_back_campaign(r)
            elif kind == "email_batch":
                more = pull_back_batch(r)
            else:
                raise CantUndo({"autonomy": "say 'manual' and everything comes back to you for approval.",
                                "mandate": "work on it has started. Say 'pause mandate ...' or 'pause outreach'.",
                                "campaign": "the departments have started on it. Say 'goals', then 'stop G...'.",
                                }.get(kind, "work on it has started. Say 'work' to see it and cancel a step."))
            lane = lane_of(r.action)
            if lane and org.autonomy.streak.get(lane, 0):
                org.autonomy.streak[lane] -= 1              # an approval taken back earns no trust
        elif kind == "application":
            o = next((o for o in org.opportunities.items.values() if o.request_id == r.id), None)
            if o is not None and o.status is OppStatus.SKIPPED:
                o.status = OppStatus.SUGGESTED
        elif kind not in ("post", "email", "email_batch") or r.action.channel == "blog":
            raise CantUndo("that proposal was closed when you said no. Ask for it again and I'll bring a new one.")
        r.status, r.decided_by, r.note = ApprovalStatus.PENDING, None, ""
        r.action = replace(r.action, approver=None)
        for w in org.work.items.values():                   # the work that ended with a "no" waits again
            if w.status is WorkStatus.CANCELLED and w.refs.get("request") == r.id and w.note.startswith("rejected"):
                w.status, w.note = WorkStatus.NEEDS_APPROVAL, "waiting on the approval desk"
        org.audit.record(person, "approval.undone", r.id, "pending", data["verb"])
        return f"It's waiting for approval again.{more}"

    # -- sessions and records ---------------------------------------------------------------------------
    @undoer("count")
    def count(person: str, data: dict) -> str:
        now = org.facts.current(f"activity:{data['activity']}", "participant_count")
        if now is None or int(now.value) != data["new"]:
            raise CantUndo("the number has changed again since.")
        return org.correct_count(data["activity"], person, data["old"])

    @undoer("activity")
    def activity(person: str, data: dict) -> str:
        a = next((a for a in d.activities if a.id == data["id"]), None)
        if a is None or [a.status.value, a.on.isoformat(), a.muted] != data["after"]:
            raise CantUndo("that session has changed since.")
        if data["before"] is None:
            a.status = ActivityStatus.CANCELLED
            return "I won't check in about it."
        status, on, a.muted = data["before"]
        a.status, a.on = ActivityStatus(status), date.fromisoformat(on)
        return f"It's down for {a.on:%a %d %b} again."

    @undoer("fact")
    def fact(person: str, data: dict) -> str:
        if not org.facts.is_current(data["id"]):
            raise CantUndo("that record has changed since.")
        f = org.facts.retract(data["id"], by=person)
        for r in org.personal_reminders.values():           # a commitment's own reminder goes with it
            if r["person"] == person and not r["done"] and r["what"].startswith("Commitment due") \
                    and r["what"].endswith(str(f.value)[:160]):
                r["done"] = True
        if data.get("instead"):
            from app.pa.recall import remember
            remember(org, person, data["instead"])
            return f"Back to: {data['instead']}"
        return "It's off the record."

    @undoer("forgotten")
    def forgotten(person: str, data: dict) -> str:
        from app.pa.recall import remember
        remember(org, person, data["value"])
        return "I remember it again."

    # -- people and work ----------------------------------------------------------------------------------
    @undoer("job")
    def job(person: str, data: dict) -> str:
        h = org.handoffs.items.get(data["id"])
        if h is None or not h.active:
            raise CantUndo(f"{h.owner if h else 'someone'} has already finished with it.")
        h.status, h.note = HandoffStatus.CANT, f"taken back by {person}"
        org.message(h.owner, f"Not needed after all: {h.title}.")
        return f"I've told {h.owner}."

    @undoer("work")
    def work(person: str, data: dict) -> str:
        """Items and goals as they were; or, for something just started, stopped."""
        board = org.work
        if data.get("start"):
            sid = data["start"]
            # a step of a goal is skipped, so the rest of the goal goes on without it
            stopped = (board.stop_goal(sid, person) if sid.startswith("G") else
                       board.items[sid].open and board.cancel(sid, person, skip=bool(board.items[sid].goal)))
            if not stopped:
                raise CantUndo(f"{sid} has already finished. Nothing goes out without your approval.")
            left = [r for w in board.items.values() if sid in (w.id, w.goal)
                    if (r := org.desk.requests.get(w.refs.get("request", ""))) and r.status is ApprovalStatus.PENDING]
            return f"{sid} is stopped." + (" Its draft is still on the approval desk: reject it there." if left else "")
        for wid, before in data["items"].items():
            w = board.items.get(wid)
            if w is None or w.status is not WorkStatus.CANCELLED:
                continue
            w.status, w.note, w.skipped = WorkStatus(before["status"]), before["note"], before["skipped"]
        g = board.goals.get(data.get("goal") or "")
        if g is not None:
            g.status, g.finished_at = "active", None
        board.advance()
        return f"{data.get('goal') or ', '.join(data['items'])} carries on."

    # -- switches -----------------------------------------------------------------------------------------
    @undoer("switches")
    def switches(person: str, data: dict) -> str:
        now, before = org.gate.kill_switches, set(data["before"])
        if now != set(data["after"]):
            raise CantUndo("the switches have changed since. Say 'pause ...' or 'resume'.")
        if now - before:
            need_strong("let things go out again")
        now.clear()
        now.update(before)
        org.events.publish(Event(type="system.paused" if before else "system.resumed", source="team",
                                 payload={"switch": ", ".join(sorted(before))} if before else {}))
        return f"Paused now: {', '.join(sorted(before))}. Anything that went out in between stays out." if before \
            else "Nothing is paused."

    @undoer("away")
    def away(person: str, data: dict) -> str:
        if data["before"] is None:
            if person not in org.away:
                raise CantUndo("away mode is already off.")
            return org.end_away(person, "Away mode is off again. Since then:")
        org.away[person] = dict(data["before"], held=[], urgent=0)
        return "Away mode is on again."

    @undoer("plan")
    def plan(person: str, data: dict) -> str:
        if data["request"] in org.publisher.published or data["request"] in org.publisher.going:
            raise CantUndo("the post is already out.")
        if org.planner.schedule.get(data["request"]) != data["after"]:
            raise CantUndo("its time has changed since.")
        if data["before"] is None:
            r = org.desk.requests.get(data["request"])
            if r is not None and r.status is ApprovalStatus.APPROVED:
                raise CantUndo("it is approved, so without a time it would go out now. Give it another time instead, "
                               "like 'post it on Friday at 6pm'.")
            org.planner.schedule.pop(data["request"])
            return "It has no set time now."
        org.planner.schedule[data["request"]] = data["before"]
        return f"Back to {datetime.fromisoformat(data['before']).astimezone(IST):%a %d %b at %H:%M}."

    # -- leads and ideas ---------------------------------------------------------------------------------
    @undoer("lead")
    def lead(person: str, data: dict) -> str:
        ld = org.outreach.leads.get(data["id"])
        if ld is None:
            raise CantUndo("that lead is gone.")
        if data.get("added"):
            if ld.touches:
                raise CantUndo(f"an email to {ld.org} has already gone out. Say 'lost: {ld.org}' to stop there.")
            org.outreach.leads.pop(ld.id)
            if org.journal is not None:
                org.journal.delete_record("lead", ld.id)
            return f"{ld.org} is off the list."
        if len(ld.touches) != data["touches"]:
            raise CantUndo(f"something else has happened with {ld.org} since.")
        ld.touches.pop()
        ld.stage, ld.owner = Stage(data["stage"]), data["owner"]
        if data.get("fact") and org.facts.is_current(data["fact"]):
            org.facts.retract(data["fact"], by=person)
        return f"{ld.org} is back to {ld.stage.value.replace('_', ' ')}."

    @undoer("idea")
    def idea(person: str, data: dict) -> str:
        b = org.backlog.get(data["id"])
        if b is None or b.status != "open":
            raise CantUndo("someone has already picked it up. Say 'work' to see it.")
        b.status = "dropped"
        return "It's off the list."

    # -- the words ------------------------------------------------------------------------------------------
    asked: dict[str, str] = {}                              # person -> the step a "yes" would undo

    def when(step: dict) -> str:
        return f"{datetime.fromisoformat(step['at']).astimezone(IST):%H:%M}"

    def carry_out(step: dict) -> str:
        try:
            now = book.undo(step)
        except NeedsConfirm:
            book.turn[step["person"]] -= 1                  # the same "undo" comes again once they have confirmed
            raise
        except CantUndo as exc:
            book.drop(step)
            return f"I can't take that back ({step['words']}): {exc}"
        org.audit.record(step["person"], "undo", step["kind"], "ok", step["words"])
        org.save_state()
        return f"Undone: {step['words']}. {now}".strip()

    def ask(person: str, step: dict) -> str:
        asked[person] = step["id"]
        d.expect(person, "undo")
        return f"The last thing I can undo is from {when(step)}: {step['words']}. Undo that? Yes or no."

    def handler(person: str, msg, text: str) -> str | None:
        if msg.button_reply or msg.has_media or not text:
            return None
        clean = re.sub(r"\s+", " ", text).strip(" .!?")
        if person in asked and d.expecting(person, "undo", hours=1):
            step = book.get(asked[person])
            if YES.match(clean) and step is not None:
                reply = carry_out(step)                     # raises if a passkey is needed first
                asked.pop(person)
                d.last_question.pop(person, None)
                return reply
            if NO.match(clean):
                asked.pop(person)
                d.last_question.pop(person, None)
                return "Okay, it stays."
        mine = book.of(person)
        if LIST.fullmatch(clean):
            if not mine:
                return "Nothing from the last 24 hours."
            return "\n".join(f"- {when(s)} {s['words']}" + ("" if s["kind"] else " (can't be undone)")
                             for s in mine[:SHOWN]) + "\n\n'undo' takes back the newest."
        if UNDO.fullmatch(clean):
            if not mine:
                return ("I have nothing of yours from the last 24 hours to undo. To put something right, say it, for "
                        "example 'actually it was 45 students' or 'cancel reminder 1'.")
            return carry_out(mine[0]) if book.just_now(mine[0]) else ask(person, mine[0])
        m = UNDO_WHICH.fullmatch(clean)
        if m:
            words = set(re.findall(r"\w{2,}", m.group("what").lower())) - {"last", "the", "one"}
            hits = [(len(words & set(re.findall(r"\w{2,}", s["words"].lower()))), s) for s in mine]
            best = max((n for n, _ in hits), default=0)
            if not best:
                return "I don't have that among the things I can undo. Say 'what can you undo' for the list."
            return ask(person, next(s for n, s in hits if n == best))
        return None

    d.handlers.insert(0, handler)
