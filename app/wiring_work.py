"""Connects every department to the work board (app/workflows/work.py, ADR-0019).

A capability starts the department's existing pipeline (the same one its scheduled job uses) and then reads the item's
state from the AI job, approval card or hand-off job behind it. Nothing here sends anything, and nothing here is a
second way round the gate, the desk or the router.

Chat:
  work / what are we working on      what is under way, and what each thing waits for
  W12                                one item: its result, or what is in its way
  retry W12, skip W12, cancel W12
  goals, G3, stop G3                 something bigger that several departments share (app/wiring_goals.py)
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone

from app.channels.senders import Button
from app.core.events import Event
from app.core.facts import Sensitivity
from app.departments import plans
from app.departments.growth import Mandate, parse_leads
from app.departments.opportunities import OPP_LINE
from app.departments.outreach import EMAIL_RE, CampaignStatus, funnel_words
from app.departments.social import grounded, numbers_in
from app.gate.outbound import OutboundAction
from app.pa import intents, recall
from app.wiring_goals import attach_goals
from app.workflows.approvals import ApprovalStatus
from app.workflows.handoffs import Handoff
from app.workflows.lane import JobStatus, LaneJob, credit, lane_author
from app.workflows.scheduler import Job
from app.workflows.work import Capability, Goal, Step, WorkBoard, WorkItem, WorkStatus, done, failed

IST = timezone(timedelta(hours=5, minutes=30))
S = WorkStatus
PLAN_WAIT = timedelta(hours=6)  # the same patience as a post waiting for Claude
# A session named by when it was, not by what it was about.
SESSION_SAID = re.compile(r"(?:(?:the|our|my|your)\s+)?(?P<when>last|latest|most recent|recent|yesterday(?:'?s)?|"
                          r"today(?:'?s)?|this (?:morning|afternoon|evening)(?:'?s)?)"
                          r"(?:\s+(?:sessions?|workshops?|class(?:es)?|events?|activity|visit|day|photos?|pictures?))?",
                          re.I)

# The departments people see, and what each is for. "support" ones do their work inside the others.
DEPARTMENTS = {
    "strategist": "Turns a goal into a plan the other departments carry out",
    "social": "Writes posts and the weekly content plan",
    "pr": "Stories, press notes and publicity ideas",
    "partnerships": "Finds partners and keeps in touch with them",
    "sponsorship": "Companies and foundations that could fund the work",
    "opportunities": "Grants, competitions and events, and their applications",
    "outreach": "Emails to organisations, follow-ups and replies",
    "developer": "Builds new pipelines you approve",
    "analyst": "Counts what happened",
    "critic": "Honest feedback on how the work comes across",
}
STATE_WORDS = {
    S.WAITING: "waiting",
    S.QUEUED: "about to start",
    S.WITH_AI: "with the AI",
    S.NEEDS_APPROVAL: "needs your approval",
    S.SCHEDULED: "approved, waiting for its time",
    S.NEEDS_PERSON: "needs a person",
    S.DONE: "done",
    S.FAILED: "failed",
    S.CANCELLED: "cancelled",
}


def attach_work(org, context) -> None:
    board = org.work = WorkBoard(org.events, org.audit)
    if org.journal is not None:
        board.load(org.journal.records("work"), org.journal.records("goal"))
    saved: dict[str, tuple] = {}

    def save(journal) -> None:
        for kind, group in (("work", board.items), ("goal", board.goals)):
            for rid, x in group.items():
                mark = (getattr(x, "updated_at", None), x.status, getattr(x, "note", ""), getattr(x, "summary", ""))
                if saved.get(rid) != mark:  # only what moved: the board can hold months of work
                    journal.put_record(kind, rid, x)
                    saved[rid] = mark

    org.savers.append(save)

    def may_ask(person: str, action: str) -> bool:
        cap = board.capabilities.get(action)
        return cap is not None and any(org.access.can(person, p) for p in cap.needs)

    org.may_ask = may_ask

    # -- reading what is behind an item -----------------------------------------------------------
    def lane_note(job: LaneJob) -> str:
        """Why an AI job hasn't finished, in words, from the worker's real state."""
        worker = getattr(org, "lane_worker", None)
        if job.status is JobStatus.CLAIMED:
            return "being written now"
        if worker is None or not worker.enabled:
            return "waiting for Claude: the lane worker is off, so your Claude Code has to pick it up"
        if worker.clock() < worker.resting_until:
            return "waiting for Claude, who is resting at the plan's limit"
        if not worker.claude_ready() and not worker.free_allowed(job):
            return "waiting for Claude: this needs Claude itself, and it isn't signed in on this computer"
        last = next((r for r in reversed(worker.recent) if r["kind"] == job.kind and not r["by"]), None)
        if job.id in worker.retry_at and last is not None:
            return f"no AI could do it just now, trying again within 30 minutes ({str(last.get('why', ''))[:120]})"
        return "in the queue for the next free AI"

    def with_job(w: WorkItem, finished) -> Step | None:
        job = org.lane.jobs.get(w.refs.get("lane", ""))
        if job is None:
            return failed("its AI job is gone", again=True)
        if job.status is JobStatus.DONE:
            return finished(job)
        return Step(S.WITH_AI, lane_note(job))

    def ai(job: LaneJob | None, **refs: str) -> Step:
        if job is None:
            return failed("the AI job could not be made")
        return Step(S.WITH_AI, lane_note(job), {"lane": job.id, **refs})

    def with_request(rid: str, approved) -> Step:
        """Where an approval card is. A rewritten draft is a new card that says which one it replaces."""
        r = org.desk.requests.get(rid)
        for _ in range(20):
            newer = next((x for x in org.desk.requests.values() if r is not None and x.replaces == r.id), None)
            if newer is None:
                break
            r = newer
        if r is None:
            return failed("its approval card is gone")
        if r.status is ApprovalStatus.APPROVED:
            return approved(r)
        if r.status is ApprovalStatus.PENDING:
            return Step(S.NEEDS_APPROVAL, "waiting on the approval desk", {"request": r.id})
        if r.status is ApprovalStatus.REJECTED:
            return Step(S.CANCELLED, f"rejected by {r.decided_by or 'someone'}" + (f": {r.note}" if r.note else ""))
        if r.status is ApprovalStatus.CHANGES:
            return Step(S.WITH_AI, f"being rewritten: {r.note[:160]}")
        return failed("approved, but the safety gate stopped it: " + (r.note or "a fact or a permission changed"))

    def with_handoff(source: str, title: str) -> Step | None:
        h = next((x for x in org.handoffs.items.values() if x.source == source), None)
        if h is None:
            return None
        if h.status.value == "done":
            return done(f"{title}: done by {h.done_by}")
        if h.status.value == "cant":
            return failed(f"{h.owner or 'someone'} couldn't do it: {h.note}")
        return Step(
            S.NEEDS_PERSON, f"a job for {h.owner or 'someone on the team'}: {h.title}. {h.why}", {"handoff": h.id}
        )

    def known_numbers(*texts: str) -> set[int]:
        out: set[int] = set()
        for t in texts:
            out |= numbers_in(t)
        return out

    def ctx() -> str:
        return context()

    # -- social -----------------------------------------------------------------------------------
    def going_out(r) -> Step:
        """An approved post, until it is out."""
        out = org.publisher.published.get(r.id)
        if r.id in org.publisher.queued:
            return Step(S.SCHEDULED, f"in Buffer's queue for {r.action.channel}: Buffer posts it at the next slot")
        if out == "manual":
            return with_handoff(f"post:{r.id}", "Posted by hand") or Step(S.NEEDS_PERSON, "to be posted by hand")
        if out:
            return done(f"Posted on {r.action.channel}", post=str(out))
        at = org.planner.schedule.get(r.id)
        if at:
            return Step(S.SCHEDULED, f"goes out {datetime.fromisoformat(at).astimezone(IST):%a %d %b %H:%M}")
        return Step(S.SCHEDULED, "posting is paused: say 'resume'" if org.publisher.paused() else "about to be posted")

    def session_said(topic: str) -> Callable[[date], bool] | None:
        """ "the last session", "yesterday's workshop": which days that can be. None when a real topic was given."""
        m = SESSION_SAID.fullmatch(topic.strip())
        if m is None:
            return None
        today, said = board.clock().astimezone(IST).date(), m.group("when").lower()
        if said.startswith("yesterday"):
            return lambda d: d == today - timedelta(days=1)
        if said.startswith(("today", "this")):
            return lambda d: d == today
        return lambda d: d <= today

    def photos_start(w: WorkItem, inputs: dict) -> Step:
        """A reel or a photo dump from the photo library. It waits in the studio to be looked at before it is sent."""
        from app.studio.service import StudioError
        studio, topic = getattr(org, "studio", None), w.params.get("topic") or "the last session"
        if studio is None:
            return failed("the photo library isn't set up on this computer")
        kind = "reel" if w.params.get("kind") == "reel" else "dump"
        when, event = session_said(topic), ""
        if when is not None:
            held = [e for e in studio.lib.events()
                    if e["photos"] and e["day"] and when(date.fromisoformat(e["day"][:10]))]
            if not held:
                return failed(f"there are no photos from {topic} in the photo library. Add them in the Social Studio, "
                              "under Photos, then ask again")
            event, topic = held[0]["id"], held[0]["name"]                # the newest comes first
        try:
            d = studio.studio.create(w.by or org.founders()[0], brief=topic, kind=kind, event=event)
        except StudioError as exc:
            return failed(str(exc))
        what = "reel" if kind == "reel" else "photo dump"
        return Step(S.WITH_AI, "being made in the Social Studio", {"draft": d["id"]},
                    {"reply": f"I'm making a {what} from {topic}. It will be in the Social Studio, under Posts, for "
                              "you to look at. It isn't sent for approval until you say so there."})

    def photos_follow(w: WorkItem) -> Step:
        d = org.studio.studio.draft(w.refs.get("draft", "")) if getattr(org, "studio", None) else None
        if d is None:
            return Step(S.CANCELLED, "deleted in the Social Studio")
        if d["request"]:
            return with_request(d["request"], going_out)
        if d["status"] == "making":
            return Step(S.WITH_AI, "being made in the Social Studio")
        if d["status"] == "failed":
            return failed(d["problem"] or "it could not be made")
        return Step(S.NEEDS_PERSON, "ready in the Social Studio, under Posts: look at it, then send it for approval")

    def post_start(w: WorkItem, inputs: dict) -> Step:
        plan = inputs.get("plan") or {}
        topic = w.params.get("topic") or plan.get("first_post") or w.params.get("about") or ""
        if plan and not grounded(topic, known_numbers(ctx(), w.title, w.params.get("about", ""))):
            topic = plan.get("message") or w.params.get("about") or w.title  # a made-up number never gets out
        if not topic:
            return failed("I don't know what the post is about")
        when = session_said(topic)
        if when is not None:
            held = [a for a in org.dispatcher.activities
                    if when(a.on) and a.status.value not in ("cancelled", "postponed")]
            if not held:
                return failed(f"I have no record of {topic}. Say what it was about, for example: make a post about "
                              "the robotics day at Sector 15")
            topic = max(held, key=lambda a: a.on).description
        rid, reply = org.start_post(w.by or org.founders()[0], topic, w.params.get("channel") or "instagram")
        return post_follow(w, rid, reply)

    def post_follow(w: WorkItem, rid: str = "", reply: str = "") -> Step:
        rid = rid or w.refs.get("post", "")
        p = org.post_requests.get(rid)
        if p is None:
            return failed("the post request is gone", again=True)
        refs = {"post": rid}
        if p.get("open") and p.get("draft"):
            return Step(S.WITH_AI, "being drawn in the Social Studio", refs, {"reply": reply} if reply else {})
        if p.get("open"):
            job = org.lane.jobs.get(p.get("job", ""))
            note = lane_note(job) if job is not None and job.status is not JobStatus.DONE else "being written"
            return Step(S.WITH_AI, note, refs, {"reply": reply} if reply else {})
        if not p.get("request"):
            return failed(p.get("error") or "no draft came back")

        step = with_request(p["request"], going_out)
        step.refs.update(refs)
        if reply:
            step.result.setdefault("reply", reply)
        return step

    def plan_follow(w: WorkItem) -> Step | None:
        def finished(job: LaneJob) -> Step:
            made = org.planner.made.get(job.id)
            if made is None:
                return done("The plan came back; its posts are on the approval desk")
            if not made["requests"]:
                return failed(
                    "no post could be used: " + ("; ".join(made["rejected"][:4]) or "the plan was unreadable"),
                    again=not made["rejected"],
                )
            left = len(made["rejected"])
            return done(
                f"{len(made['requests'])} posts planned and waiting for approval"
                + (f"; {left} left out ({made['rejected'][0]})" if left else ""),
                requests=made["requests"],
            )

        return with_job(w, finished)

    def plan_start(w: WorkItem, inputs: dict) -> Step:
        job = org.planner.weekly(board.clock())
        return (
            ai(job) if job is not None else done("Every day next week already has a session, so no posts were planned")
        )

    # -- the strategist ---------------------------------------------------------------------------
    def strategy_start(w: WorkItem, inputs: dict) -> Step:
        s = org.settings
        return ai(
            org.lane.submit(
                "strategy.plan",
                plans.PLAN.format(org=s.org_name, about=s.about, audiences=", ".join(plans.PLAN_AUDIENCES))
                + org.steps_menu(w.goal),
                f"THE FOUNDER'S GOAL: {w.params.get('goal') or w.title}\n\n{ctx()}",
                Sensitivity.INTERNAL,
            )
        )

    def strategy_follow(w: WorkItem) -> Step | None:
        job = org.lane.jobs.get(w.refs.get("lane", ""))
        if (
            w.goal
            and job is not None
            and job.status is JobStatus.QUEUED
            and board.clock() - job.created_at > PLAN_WAIT
        ):  # no AI took it: the steps chosen from the goal's own words go on without it
            job.status, job.result = JobStatus.DONE, "(timed out: the goal went on without a plan)"
            return done("No AI was there to write a plan, so the steps go on from your own words")

        def finished(job: LaneJob) -> Step:
            p = plans.parse_plan(job.result or "")
            if p is None:
                return failed("the plan came back without all its parts", again=True)
            org.reshape_goal(w.goal, p)
            note = credit(job)
            return done(p["message"], plans.plan_text(p) + (f"\n\n{note}" if note else ""), **p, by=lane_author(job))

        return with_job(w, finished)

    # -- PR ---------------------------------------------------------------------------------------
    def story_start(w: WorkItem, inputs: dict) -> Step:
        """A story about something on record; anything else becomes press ideas with gaps for a person to fill in."""
        about = w.params.get("about", "")
        subject = org.track_record.find_activity(about) if about else None
        if subject is not None:
            org.pr.ask_past(subject, about)
            story = org.pr.stories.get(subject)
            if story is not None:
                return story_follow(w, subject)
        return angles_start(w, inputs)

    def story_follow(w: WorkItem, subject: str = "") -> Step | None:
        subject = subject or w.refs.get("story", "")
        if not subject:
            return angles_follow(w)
        story = org.pr.stories.get(subject)
        if story is None:
            return failed("the story is gone")
        refs = {"story": subject}
        if story.status == "writing":
            job = org.lane.jobs.get(story.job_id or "")
            return Step(S.WITH_AI, lane_note(job) if job is not None else "being written", refs)
        if story.status == "unusable":
            return failed(org.pr.errors[-1] if org.pr.errors else "the story could not be used", again=True)
        step = with_request(
            story.request_id or "",
            lambda r: with_handoff(f"pr:{r.id}", "Published by hand")
            or Step(S.NEEDS_PERSON, "to be published by hand"),
        )
        step.refs.update(refs)
        return step

    def angles_start(w: WorkItem, inputs: dict) -> Step:
        plan = inputs.get("plan") or {}
        topic = plan.get("press_angle") or w.params.get("about") or w.params.get("topic") or w.title
        s = org.settings
        return ai(
            org.lane.submit(
                "pr.angles",
                plans.ANGLES.format(org=s.org_name, about=s.about),
                f"TOPIC (from {'the plan' if plan.get('press_angle') else 'the founder'}): {topic}\n\n{ctx()}",
                Sensitivity.INTERNAL,
            )
        )

    def angles_follow(w: WorkItem) -> Step | None:
        def finished(job: LaneJob) -> Step:
            a = plans.parse_angles(job.result or "")
            if a is None:
                return failed("the press ideas came back unreadable", again=True)
            text = plans.angles_text(a)
            loose = numbers_in(re.sub(r"\[[^\]]*\]|^\d\. ", "", text, flags=re.M)) - known_numbers(job.context)
            loose = {n for n in loose if not 1990 <= n <= 2100}
            if loose:
                return failed(f"the press ideas used a number that isn't on record ({min(loose)})", again=True)
            note = credit(job)
            return done(a["angles"][0]["headline"], text + (f"\n\n{note}" if note else ""), **a)

        return with_job(w, finished)

    # -- finding organisations --------------------------------------------------------------------
    def find_start(w: WorkItem, inputs: dict) -> Step:
        from app.departments.growth import AUDIENCE_DESC, LEADS_INSTRUCTIONS

        plan = inputs.get("plan") or {}
        kind = plan.get("write_to") or w.params.get("audience") or "school"
        focus = w.params.get("focus") or plan.get("audience") or ""
        known = ", ".join(sorted({ld.org for ld in org.outreach.leads.values()})[:80]) or "none"
        job = org.lane.submit(
            "growth.leads",
            LEADS_INSTRUCTIONS.format(
                n=15, org=org.settings.org_name, kind=kind, audience_desc=AUDIENCE_DESC.get(kind, kind), known=known
            ),
            f"What the founder asked for: {focus or w.title}",
            Sensitivity.INTERNAL,
            priority=1,                    # a step of an approved goal, ahead of background scouting
        )
        return ai(job, audience=kind)

    def find_follow(w: WorkItem) -> Step | None:
        def finished(job: LaneJob) -> Step:
            leads = [ld for item in parse_leads(job.result or "") if (ld := org.outreach.by_email(item["email"]))]
            if not leads:
                return failed("no organisation came back with a published email address", again=True)
            rows = [{"org": ld.org, "kind": ld.kind, "why": ld.why_fit, "source": ld.source} for ld in leads]
            return done(
                f"{len(leads)} organisations found",
                "\n".join(f"- {r['org']} ({r['kind']}): {r['why'][:120]}\n  {r['source']}" for r in rows[:12])
                + "\n\nNobody has been written to. That needs a campaign you approve.",
                audience=w.refs.get("audience", ""),
                leads=rows,
            )

        return with_job(w, finished)

    def mandate_start(department: str):
        """Sponsors and partners need volume, so the ask is one standing approval (ADR-0004), as the engine does it."""

        def start(w: WorkItem, inputs: dict) -> Step:
            kind = w.params.get("audience") or ("csr" if department == "sponsorship" else "school")
            same = [m for m in org.mandates.values() if (m.department, m.audience) == (department, kind)]
            m = next((m for m in same if m.status in ("proposed", "active", "paused")), None)
            if m is None:
                m = org.propose_mandate(
                    Mandate(
                        department,
                        kind,
                        w.params.get("goal") or w.title,
                        30,
                        "You asked for this. A few warm conversations need many careful emails, "
                        "so it starts small and grows as the mailbox warms up.",
                    )
                )
            if m is None or not m.request_id:
                return failed("the request for a standing approval was refused")
            return mandate_follow(w, m.id)

        return start

    def mandate_follow(w: WorkItem, mid: str = "") -> Step:
        mid = mid or w.refs.get("mandate", "")
        m, refs = org.mandates.get(mid), {"mandate": mid}
        if m is None:
            return failed("the standing approval is gone")
        if m.status == "proposed":
            return Step(
                S.NEEDS_APPROVAL, "one standing approval to say yes to", {**refs, "request": m.request_id or ""}
            )
        if m.status == "declined":
            return Step(S.CANCELLED, "you said no to the standing approval", refs)
        c = org.outreach.campaigns.get(m.campaign_ids[-1]) if m.campaign_ids else None
        if c is not None and c.status is CampaignStatus.WRITING:
            job = next(
                (
                    j
                    for j in org.lane.jobs.values()
                    if j.kind == "outreach.campaign"
                    and f"CAMPAIGN_ID: {c.id}" in j.context
                    and j.status is not JobStatus.DONE
                ),
                None,
            )
            if job is None:
                return failed("the pitch came back unusable")
            return Step(S.WITH_AI, "the pitch: " + lane_note(job), refs)
        if c is not None and c.status is CampaignStatus.PENDING:
            return Step(S.NEEDS_APPROVAL, "the pitch is on the approval desk", {**refs, "request": c.request_id or ""})
        if not org.outreach.smtp.configured:
            return Step(S.NEEDS_PERSON, "approved, but no email account is connected, so nothing can be sent", refs)
        return done(
            f"Running, up to {m.daily} emails a day: {funnel_words(org.outreach.funnel(m.department))}", mandate=mid
        )

    # -- outreach ---------------------------------------------------------------------------------
    def campaign_start(w: WorkItem, inputs: dict) -> Step:
        plan, found = inputs.get("plan") or {}, inputs.get("partners") or {}
        kind = found.get("audience") or plan.get("write_to") or w.params.get("audience") or "csr"
        goal = plan.get("ask") or w.params.get("goal") or w.title
        extra = ""
        if plan.get("message"):
            extra += f"The plan this belongs to. Message: {plan['message']} Audience: {plan['audience']}\n"
        if found.get("leads"):
            extra += "Who it goes to first:\n" + "\n".join(
                f"- {x['org']}: {x['why'][:140]}" for x in found["leads"][:8]
            )
        who = w.params.get("who") or f"{kind} contacts"
        c = org.outreach.propose_campaign(f"{who}: {goal}"[:90], goal, kind, f"{extra}\n\n{ctx()}")
        job = next((j for j in reversed(list(org.lane.jobs.values())) if f"CAMPAIGN_ID: {c.id}" in j.context), None)
        return ai(job, campaign=c.id)

    def campaign_follow(w: WorkItem) -> Step | None:
        c = org.outreach.campaigns.get(w.refs.get("campaign", ""))
        if c is None:
            return failed("the campaign is gone")
        if c.status is CampaignStatus.WRITING:
            job = next(
                (
                    j
                    for j in org.lane.jobs.values()
                    if j.kind == "outreach.campaign"
                    and f"CAMPAIGN_ID: {c.id}" in j.context
                    and j.status is not JobStatus.DONE
                ),
                None,
            )
            if job is not None:
                return Step(S.WITH_AI, lane_note(job))
            org.outreach.campaigns.pop(c.id)
            if org.journal is not None:
                org.journal.delete_record("campaign", c.id)
            return failed("the email came back in a form that can't be sent", again=True)

        def approved(r) -> Step:
            ready = sum(1 for ld in org.outreach.leads.values() if ld.campaign_id == c.id)
            if not org.outreach.smtp.configured:
                return Step(
                    S.NEEDS_PERSON,
                    f"approved for {ready} contact(s), but no email account is connected, so nothing can be sent",
                )
            return done(
                f"Approved for {ready} contact(s), up to {c.daily_cap} a day"
                + ("" if ready else ". It has nobody to write to yet"),
                campaign=c.id,
                audience=c.audience,
            )

        return with_request(c.request_id or "", approved)

    def letter_job(w: WorkItem, note: str = "") -> LaneJob:
        s = org.settings
        before = (
            f"\n\nThe founder asked for changes: {note}\nThe version before:\n{w.result.get('body', '')}"
            if note
            else ""
        )
        return org.lane.submit(
            "outreach.letter",
            plans.LETTER.format(
                org=s.org_name, about=s.about, to=w.params["to"], purpose=w.params["purpose"], signoff=s.signoff
            ),
            f"TO: {w.params['to']}\nPURPOSE: {w.params['purpose']}{before}\n\n{ctx()}",
            Sensitivity.INTERNAL,
        )

    def contact_for(to: str):
        """The lead or partner it is for, by address or by a name only one of them has."""
        address = next((x.strip(".,()<>") for x in to.split() if EMAIL_RE.match(x.strip(".,()<>"))), "")
        if address:
            return address.lower(), org.outreach.by_email(address)
        hits = [
            ld for ld in org.outreach.leads.values() if ld.org.lower() in to.lower() or to.lower() in ld.org.lower()
        ]
        if len(hits) == 1:
            return hits[0].email, hits[0]
        p = org.partnerships.find(to)
        return (p.email, org.outreach.by_email(p.email)) if p is not None and p.email else ("", None)

    def letter_follow(w: WorkItem) -> Step | None:
        if not w.refs.get("request"):

            def finished(job: LaneJob) -> Step:
                got = plans.parse_letter(job.result or "")
                if got is None:
                    return failed("the email came back unreadable", again=True)
                if not grounded(re.sub(r"\[[^\]]*\]", "", got["subject"] + got["body"]), known_numbers(job.context)):
                    return failed("the email used a number that isn't on record", again=True)
                address, _ = contact_for(w.params["to"])
                card = (
                    f"To: {w.params['to']}"
                    + (f" ({address})" if address and address not in w.params["to"] else "")
                    + f"\nSubject: {got['subject']}\n\n{got['body']}"
                )
                out = org.desk.submit(
                    OutboundAction("email", "email", tier=2, recipient=address or None),
                    card,
                    f"ai:outreach ({lane_author(job)})",
                )
                if out.request is None:
                    return failed("the safety gate refused it: " + "; ".join(out.decision.reasons))
                org.notify_card(out.request, out.notify)
                return Step(
                    S.NEEDS_APPROVAL,
                    "the email is on the approval desk",
                    {"request": out.request.id},
                    {**got, "email": address},
                )

            return with_job(w, finished)
        r = org.desk.requests.get(w.refs["request"])
        if r is not None and r.status is ApprovalStatus.CHANGES:
            job = letter_job(w, r.note)
            w.refs.pop("request")
            return Step(S.WITH_AI, "being rewritten: " + r.note[:160], {"lane": job.id})

        def approved(r) -> Step:
            made = with_handoff(f"letter:{w.id}", "Sent by hand")
            if made is not None:
                return made
            address, lead = w.result.get("email", ""), None
            if address:
                lead = org.outreach.by_email(address)
            gaps = "[" in w.result["body"] or "[" in w.result["subject"]
            if (
                lead is not None
                and org.outreach.smtp.configured
                and not gaps
                and org.outreach.send_reply(
                    lead, w.result["subject"], w.result["body"], board.clock().date(), r.decided_by or "",
                    kind="letter", key=f"letter:{r.id}",
                )
            ):
                return done(f"Sent to {lead.org}")
            why = (
                "It has [gaps] only a person can fill."
                if gaps
                else "No email account is connected."
                if not org.outreach.smtp.configured
                else "They aren't in the contact list, or sending is paused."
            )
            h = Handoff(
                title=f"Send the email to {w.params['to']}"[:90],
                why=f"Approved by {r.decided_by}. {why}",
                steps=["Fill in anything in [brackets]."] * gaps
                + [
                    "Paste the subject and the text into a new email.",
                    f"Send it to {address or 'their address'}, then tap Done.",
                ],
                needs="leads.handle",
                source=f"letter:{w.id}",
                copy=[["Subject", w.result["subject"]], ["Email", w.result["body"]]],
            )
            h, people = org.handoffs.create(h)
            org.notify_handoff(h, people)
            return Step(S.NEEDS_PERSON, f"approved; to be sent by hand. {why}", {"handoff": h.id})

        return with_request(w.refs["request"], approved)

    # -- opportunities, the developer, the critic -------------------------------------------------
    def opp_start(w: WorkItem, inputs: dict) -> Step:
        job = org.opportunities.research(board.clock()) or next(
            (j for j in org.lane.jobs.values() if j.kind == "opportunity.research" and j.status is not JobStatus.DONE),
            None,
        )
        return ai(job)

    def opp_follow(w: WorkItem) -> Step | None:
        def finished(job: LaneJob) -> Step:
            mine = [o for o in org.opportunities.items.values() if o.source == f"lane:{job.id}"]
            if not mine and not OPP_LINE.search(job.result or ""):
                return failed("no opportunity came back with an official page", again=True)
            if not mine:
                return done("Nothing new: everything found is already on the list")
            mine.sort(key=lambda o: -o.fit)
            return done(
                f"{len(mine)} new opportunities",
                "\n".join(
                    f"- {o.name} ({o.kind}, "
                    f"{'closes ' + format(o.deadline, '%d %b %Y') if o.deadline else 'no deadline'}, "
                    f"fit {o.fit}/10): {o.why}\n  {o.url}"
                    for o in mine[:8]
                )
                + "\n\nThe best ones are on the approval desk.",
                opportunities=[o.id for o in mine],
            )

        return with_job(w, finished)

    def dev_start(w: WorkItem, inputs: dict) -> Step:
        c = org.developer.propose(w.params["name"], w.params.get("department") or "growth", w.params["goal"])
        return dev_follow(w, c.id) or failed("the proposal could not be made")

    def dev_follow(w: WorkItem, cid: str = "") -> Step | None:
        cid = cid or w.refs.get("pipeline", "")
        c, refs = org.developer.cards.get(cid), {"pipeline": cid}
        if c is None:
            return failed("the pipeline card is gone")
        if c.status == "proposed":
            return Step(S.NEEDS_APPROVAL, "approve it and it gets built", {**refs, "request": c.request_id or ""})
        if c.status == "declined":
            return Step(S.CANCELLED, "you said no", refs)
        if c.status in ("approved", "building"):
            return Step(
                S.WITH_AI, "waiting for a development session with your Claude Code: the server never writes code", refs
            )
        if c.status == "built":
            return Step(S.NEEDS_PERSON, f"built on branch {c.branch or '(unnamed)'}: review it and put it live", refs)
        return done(f"{c.name} is live")

    def critic_start(w: WorkItem, inputs: dict) -> Step:
        return ai(org.critic.request(w.params.get("about", "")))

    def critic_follow(w: WorkItem) -> Step | None:
        def finished(job: LaneJob) -> Step:
            text = (job.result or "").strip()
            verdict = re.search(r"VERDICT:\s*(.+)", text)
            # The critic has already sent its notes to the founder (Critic.on_result): not told twice.
            return (
                done(verdict.group(1)[:200] if verdict else "Feedback written", text[:4000], told=True)
                if text
                else failed("the critic's answer was empty", again=True)
            )

        return with_job(w, finished)

    # -- the analyst: counted from records, never by a model --------------------------------------
    def numbers() -> dict[str, int]:
        reqs = [r for r in org.desk.requests.values() if r.action.kind == "post"]
        by_hand = {
            h.source.split(":", 1)[1]
            for h in org.handoffs.items.values()
            if h.source.startswith("post:") and h.status.value == "done"
        }
        out = sum(1 for r in reqs if (org.publisher.published.get(r.id) not in (None, "manual")
                                      and r.id not in org.publisher.queued) or r.id in by_hand)
        f = org.outreach.funnel()
        return {
            "posts drafted": len(reqs),
            "posts out": out,
            "organisations found": len(org.outreach.leads),
            "emails sent": f["sent"],
            "replies": f["replied"],
            "meetings": f["meetings"],
            "partners": len(org.partnerships.active()),
            "opportunities": len(org.opportunities.items),
        }

    org.work_numbers = numbers

    def report_start(w: WorkItem, inputs: dict) -> Step:
        now = numbers()
        lines = [f"- {k.capitalize()}: {v}" for k, v in now.items()]
        social = getattr(org, "latest_social_report", None)
        if org.ig_reader.configured and social:
            lines += ["", social]
        else:
            lines += [
                "",
                "Instagram isn't connected, so I have no reach, likes or follower numbers. These are only "
                "counts of our own work.",
            ]
        return done(
            "; ".join(f"{v} {k}" for k, v in now.items() if v) or "Nothing to count yet", "\n".join(lines), numbers=now
        )

    def measure_start(w: WorkItem, inputs: dict) -> Step:
        """Results first (reach, replies, meetings, wins since the goal started), then our own activity (ADR-0031)."""
        goal = board.goals.get(w.goal)
        start, now = (goal.data.get("numbers") if goal else None) or {}, numbers()
        moved = {k: v - start.get(k, 0) for k, v in now.items() if v != start.get(k, 0)}
        got: dict[str, int] = {}
        store = getattr(org, "results", None)
        if store is not None and goal is not None:
            got = {k: v for k, v in store.measure(list(org.outreach.leads.values()), goal.created_at,
                                                   datetime.now(timezone.utc) + timedelta(minutes=1)).items() if v}
        said = ", ".join(f"{k} {v:+d}" for k, v in moved.items()) or "nothing has changed in the numbers yet"
        if got:
            said = "Results since it started: " + ", ".join(f"{k} {v}" for k, v in got.items()) + \
                f". Our own work: {said}"
        return done(said, numbers=now, change=moved, results=got)

    boss, posts = ("decisions.founder",), ("posts.draft", "decisions.founder")
    emails = ("outreach.approve_campaign", "decisions.founder")
    for cap in (
        Capability(
            "strategist.plan",
            "strategist",
            "make a strategy or plan for one goal",
            boss,
            strategy_start,
            strategy_follow,
            {"goal": "what the founder wants to achieve"},
        ),
        Capability(
            "social.post",
            "social",
            "write ONE social media post",
            posts,
            post_start,
            post_follow,
            {"topic": "what the post is about", "channel": "optional: instagram, linkedin or x"},
        ),
        Capability(
            "social.photos",
            "social",
            "make a reel or a photo dump from photos in the library",
            posts,
            photos_start,
            photos_follow,
            {"kind": "reel or dump", "topic": "the event or what it is about"},
        ),
        Capability("social.plan", "social", "plan next week's posts", posts, plan_start, plan_follow),
        Capability(
            "pr.story",
            "pr",
            "write a blog story or press note about something Anantam did",
            boss,
            story_start,
            story_follow,
            {"about": "the activity"},
        ),
        Capability(
            "pr.angles",
            "pr",
            "find press and publicity ideas",
            boss,
            angles_start,
            angles_follow,
            {"topic": "what the publicity is for"},
        ),
        Capability(
            "partnerships.find",
            "partnerships",
            "research organisations, without writing to them",
            ("partners.manage", "leads.handle"),
            find_start,
            find_follow,
            {"audience": "one of csr, foundation, brand, school, institute, media, ngo", "focus": "optional: detail"},
        ),
        Capability(
            "partnerships.start",
            "partnerships",
            "start bringing in partners by email",
            emails,
            mandate_start("partnerships"),
            mandate_follow,
            {"audience": "one of school, institute, ngo, brand", "goal": "what the founder wants"},
        ),
        Capability(
            "sponsorship.start",
            "sponsorship",
            "start bringing in sponsors or funding by email",
            emails,
            mandate_start("sponsorship"),
            mandate_follow,
            {"audience": "csr or foundation", "goal": "what the founder wants"},
        ),
        Capability(
            "opportunities.find",
            "opportunities",
            "find grants, competitions, awards or events",
            ("opportunities.view",),
            opp_start,
            opp_follow,
            {"focus": "what to look for"},
        ),
        Capability(
            "outreach.campaign",
            "outreach",
            "write an email campaign to a kind of organisation",
            emails,
            campaign_start,
            campaign_follow,
            {"audience": "one of csr, foundation, brand, school, institute, media, ngo", "goal": "what we ask for"},
        ),
        Capability(
            "outreach.email",
            "outreach",
            "write one email to one named person or organisation",
            ("leads.handle", "decisions.founder"),
            lambda w, i: ai(letter_job(w)),
            letter_follow,
            {"to": "who it is to", "purpose": "what it should say"},
        ),
        Capability(
            "developer.pipeline",
            "developer",
            "build a new pipeline or automation",
            boss,
            dev_start,
            dev_follow,
            {"name": "its name", "goal": "what it should do"},
        ),
        Capability("analyst.report", "analyst", "report the numbers", ("posts.view",), report_start),
        Capability(
            "analyst.measure", "analyst", "compare the numbers with when a goal started", ("posts.view",), measure_start
        ),
        Capability(
            "critic.review",
            "critic",
            "give honest feedback",
            boss,
            critic_start,
            critic_follow,
            {"about": "what to look at"},
        ),
    ):
        board.register(cap)

    # -- goals that need several departments ------------------------------------------------------
    attach_goals(org, board, numbers)

    def goal_summary(g: Goal) -> str:
        items = [w for w in board.of_goal(g.id) if not w.refs.get("left_out")]
        lines = [f"{g.id} · {g.title} ({'finished' if g.status == 'done' else g.status})"]
        for w in items:
            what = w.result.get("summary") if w.status is S.DONE else (w.error or w.note)
            lines.append(f"- {w.id} {w.department}: {w.title}: {STATE_WORDS[w.status]}" + (f". {what}" if what else ""))
        out = [w for w in board.of_goal(g.id) if w.refs.get("left_out")]
        if out:
            lines.append("Left out by the strategist: " + ", ".join(f"{w.id} {w.title.lower()}" for w in out))
        return "\n".join(lines)

    org.goal_summary = goal_summary

    def on_goal_done(g: Goal) -> None:
        g.summary = goal_summary(g)
        org.message(g.by or org.founders()[0], "All the work on this is finished:\n\n" + g.summary)

    board.on_goal_done = on_goal_done

    # An approved strategist campaign used to be written down and then nothing happened. Now they start on it.
    def on_campaign_approved(e: Event) -> None:
        r = org.desk.requests.get(e.payload.get("request"))
        if r is None or r.action.kind != "campaign" or r.action.channel != "strategy":
            return
        if any(g.source == f"approval:{r.id}" for g in board.goals.values()):
            return
        title = re.search(r"^Campaign: (.+)$", r.draft, re.M)
        org.start_goal(
            title.group(1) if title else r.draft.splitlines()[0][:100],
            e.payload.get("by") or org.founders()[0],
            source=f"approval:{r.id}",
            plan={"brief": r.draft[:1500]},
        )

    org.events.subscribe("approval.approved", on_campaign_approved)

    # -- telling people ---------------------------------------------------------------------------
    quiet: set[str] = set()  # items being answered in the chat right now

    def on_change(w: WorkItem) -> None:
        if w.id in quiet or (w.goal and w.status is not S.FAILED) or w.result.get("told"):
            return
        person = w.by or next(iter(org.founders()), "")
        if not person:
            return
        if w.status is S.DONE and w.result.get("text"):
            org.message(person, f"{w.id} · {w.title}\n\n{w.result['text']}")
        elif w.status is S.FAILED:
            org.message(person, f"{w.id} · {w.title} didn't work: {w.error}\nSay 'retry {w.id}' to try again.")

    board.on_change = on_change

    def answer(w: WorkItem) -> str:
        """What to say straight after starting something: what is really happening, not a promise."""
        if w.result.get("reply"):
            return str(w.result["reply"])
        if w.status is S.DONE:
            return str(w.result.get("text") or w.result.get("summary") or "Done.")
        if w.status is S.FAILED:
            return f"That didn't work: {w.error}. Say 'retry {w.id}' to try again."
        after = {
            S.WITH_AI: "You'll get the result here.",
            S.NEEDS_APPROVAL: "Nothing happens until you say yes.",
            S.NEEDS_PERSON: "",
        }.get(w.status, "")
        return (
            f"{w.department.capitalize() if w.department != 'pr' else 'PR'} has it ({w.id}): {w.note or w.title}. "
            f"{after}".strip()
        )

    def begin(intent: intents.Intent, person: str) -> str:
        """Start one request and say what is true now."""
        if intent.action == "goal":
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can start something that involves every department."
            g = org.start_goal(intent.params.get("goal") or intent.title, person)
            org.undo.did(person, "work", f"goal {g.id} started: {g.title}", start=g.id)
            return org.goal_started(g)
        if not may_ask(person, intent.action):
            return "You don't have permission to ask for that. The founder can give it to you."
        same = board.same_open(intent.action, intent.params)
        if same is not None:
            return f"That's already under way as {same.id}: {STATE_WORDS[same.status]}. {same.note}".strip()
        w = board.add(intent.action, intent.title, intent.params, by=person)
        org.undo.did(person, "work", f"{w.id} started: {w.title}", start=w.id)
        quiet.add(w.id)
        try:
            board.advance()
            if org.write_plain():              # an email no Claude will come for: drafted by rules, ready now
                board.advance()
        finally:
            quiet.discard(w.id)
        org.save_state()
        return answer(w)

    org.begin_work = begin

    # -- the department view, for chat and the screens --------------------------------------------
    def setup_gap(dept: str) -> str:
        """What is missing before this department can finish its work by itself. Empty when nothing is."""
        worker = getattr(org, "lane_worker", None)
        claude = worker is not None and worker.enabled and worker.runner is not None
        if dept == "social":
            return (
                ""
                if org.publisher.instagram.configured
                else "No social account is connected: approved posts are posted by hand."
            )
        if dept in ("outreach", "sponsorship"):
            return "" if org.outreach.smtp.configured else "No email account is connected: nothing can be sent."
        if dept in ("opportunities", "partnerships"):
            return "" if claude else "Research needs Claude signed in on this computer."
        if dept == "pr":
            return "No blog or press account is connected: approved stories are published by hand."
        if dept == "analyst":
            return "" if org.ig_reader.configured else "Instagram isn't connected: no reach or follower numbers."
        if dept == "developer":
            return "Building happens in a development session, never on the server."
        return ""

    org.setup_gap = setup_gap

    def department_status(person: str) -> list[dict]:
        out = []
        for dept, purpose in DEPARTMENTS.items():
            caps = [c for c in board.capabilities.values() if c.department == dept]
            allowed = [c for c in caps if may_ask(person, c.key)]
            mine = board.open_items(dept) if allowed else []
            last = board.last_finished(dept) if allowed else None
            counts = {s.value: sum(w.status is s for w in mine) for s in S if any(w.status is s for w in mine)}
            state = (
                "failed"
                if last is not None and last.status is S.FAILED and not mine
                else "needs_you"
                if counts.get("needs_approval") or counts.get("needs_person")
                else "working"
                if counts.get("with_ai") or counts.get("queued") or counts.get("scheduled")
                else "waiting"
                if mine
                else "idle"
            )
            out.append(
                {
                    "id": dept,
                    "purpose": purpose,
                    "state": state,
                    "counts": counts,
                    "setup": setup_gap(dept),
                    "can": [c.label for c in allowed if c.key != "analyst.measure"],
                    "items": [item_view(w) for w in sorted(mine, key=lambda w: w.created_at)[:12]],
                    "last": item_view(last) if last is not None else None,
                }
            )
        return out

    org.department_status = department_status

    def item_view(w: WorkItem) -> dict:
        return {
            "id": w.id,
            "department": w.department,
            "title": w.title,
            "status": w.status.value,
            "words": STATE_WORDS[w.status],
            "note": w.error or w.note,
            "summary": w.result.get("summary", ""),
            "text": str(w.result.get("text", ""))[:4000],
            "goal": w.goal,
            "by": w.by,
            "request": w.refs.get("request", ""),
            "updated_at": w.updated_at.isoformat(),
            "created_at": w.created_at.isoformat(),
        }

    def work_view(person: str) -> dict:
        see = [w for w in board.items.values() if may_ask(person, w.action)]
        recent = sorted((w for w in see if not w.open), key=lambda w: w.updated_at, reverse=True)[:15]
        goals = (
            sorted(board.goals.values(), key=lambda g: g.created_at, reverse=True)[:10]
            if org.access.can(person, "decisions.founder")
            else []
        )
        return {
            "open": [item_view(w) for w in see if w.open],
            "recent": [item_view(w) for w in recent],
            "goals": [
                {
                    "id": g.id,
                    "title": g.title,
                    "status": g.status,
                    "created_at": g.created_at.isoformat(),
                    "items": [item_view(w) for w in board.of_goal(g.id) if not w.refs.get("left_out")],
                }
                for g in goals
            ],
        }

    org.work_view = work_view

    # -- questions the records answer -------------------------------------------------------------
    def ask(intent: intents.Intent, person: str) -> str | None:
        what, can = intent.action.split(".", 1)[1], org.access.can
        founder = can(person, "decisions.founder")
        if what == "waiting":
            return org.show_waiting(person)
        if what == "work":
            return work_words(person)
        if what == "departments":
            return "\n".join(
                f"- {d['id'] if d['id'] != 'pr' else 'PR'}: "
                + (
                    ", ".join(f"{i['id']} {i['title'][:50]} ({i['words']})" for i in d["items"][:3])
                    or "nothing under way"
                )
                + (f". {d['setup']}" if d["setup"] else "")
                for d in department_status(person)
            )
        if what == "decisions":
            days = 8 if "week" in intent.params["about"] else 32 if "month" in intent.params["about"] else None
            about = re.sub(r"\b(last|this|past|week|month|about|on|so far)\b", " ", intent.params["about"])
            got = recall.decisions(org, about, days)[-10:] if founder else []
            return (
                "\n".join(
                    f"- {f.value} ({f.recorded_at.astimezone(IST):%d %b %Y}, {recall.where_from(f.source)})"
                    for f in got
                )
                or "I have no decision on record for that. Say 'decided: ...' and I'll keep it."
            )
        if what == "strategy" and founder:
            w = max(
                (w for w in board.items.values() if w.action == "strategist.plan" and w.status is S.DONE),
                key=lambda w: w.updated_at,
                default=None,
            )
            f = [
                f
                for f in org.facts.all()
                if f.kind == "strategy" and f.status.value == "verified" and org.facts.is_current(f.id)
            ][-3:]
            parts = (
                [
                    f"Newest plan ({w.updated_at.astimezone(IST):%d %b}), for {w.params.get('goal', w.title)[:120]}:\n"
                    f"{w.result['text']}"
                ]
                if w is not None
                else []
            )
            parts += ["You approved:\n" + "\n".join(f"- {str(x.value).splitlines()[0]}" for x in f)] if f else []
            return (
                "\n\n".join(parts)
                or "There's no strategy on record yet. Tell me the goal, for example 'make a strategy "
                "to reach more schools'."
            )
        if what == "mailbox":
            return next((r for h in org.dispatcher.handlers if (r := h(person, _Typed(), "mailbox")) is not None), None)
        if what == "trends":
            return org.trends.summary(datetime.now(IST).date())
        if what == "followups" and (can(person, "leads.view") or can(person, "outreach.view")):
            today = datetime.now(IST).date()
            due = [ld for ld in org.outreach.leads.values() if ld.stage.value == "contacted"]
            if not due:
                return "Nobody is waiting for a follow-up: no lead has been emailed without a reply."
            soon = sorted(due, key=lambda ld: str(ld.next_on or "9"))[:8]
            return (
                f"{len(due)} lead(s) haven't replied. Follow-ups go out by themselves, two at most, inside the "
                f"campaign you "
                "approved:\n"
                + "\n".join(
                    f"- {ld.org}: "
                    + (
                        f"next {ld.next_on:%d %b}"
                        if ld.next_on and ld.next_on >= today
                        else "due now"
                        if ld.next_on
                        else "no more follow-ups"
                    )
                    for ld in soon
                )
                + ("" if org.outreach.smtp.configured else "\nNo email account is connected, so none can be sent now.")
            )
        if what == "meeting":
            f = org.facts.current("org:meetings", "meeting_note") if founder else None
            return (
                f"From {f.recorded_at.astimezone(IST):%d %b %Y}:\n{f.value}"
                if f is not None
                else "I have no meeting notes on record. Send them as 'notes: ...' or as the transcript file."
            )
        if what == "about":
            got = recall.search(org, person, intent.params["about"])
            return f"What I have on {intent.params['about']}:\n" + "\n".join(x.line() for x in got) if got else None
        return None

    def work_words(person: str) -> str:
        v = work_view(person)
        if not v["open"]:
            last = v["recent"][0] if v["recent"] else None
            return "Nothing is under way." + (
                f" Last finished: {last['id']} {last['title']} ({last['words']})." if last else ""
            )
        lines = [
            f"- {i['id']} {i['title'][:70]}: {i['words']}" + (f" ({i['note'][:140]})" if i["note"] else "")
            for i in v["open"]
            if not i["goal"]
        ][:12]
        for g in v["goals"]:
            if g["status"] == "active":
                left = [i for i in g["items"] if i["status"] not in ("done", "cancelled")]
                lines.append(
                    f"- {g['id']} {g['title'][:70]}: {len(g['items']) - len(left)} of {len(g['items'])} steps done"
                    + (f"; now {left[0]['department']}: {left[0]['words']}" if left else "")
                )
        return "\n".join(lines)

    def kept(w: WorkItem) -> dict:
        return {"status": w.status.value, "note": w.note, "skipped": w.skipped}

    ID = re.compile(r"^(?P<verb>retry|skip|cancel|stop|show|start)?\s*(?P<id>[wg]\d{1,6})$", re.I)

    def handler(person: str, msg, text: str) -> str | None:
        if msg.button_reply:
            if not msg.button_reply.startswith("work_do:"):
                return None
            b = org.backlog.get(msg.button_reply.split(":", 1)[1])
            intent = intents.recognise(b.text) if b is not None and b.status == "open" else None
            if intent is None or intent.action.startswith("ask."):
                return "That item was already handled."
            b.status = "used"
            return begin(intent, person)
        low = text.lower().strip(" .!?/")
        if low in ("work", "tasks", "work board", "progress"):
            return work_words(person)
        if low == "goals":
            gs = work_view(person)["goals"]
            return "\n".join(f"- {g['id']} {g['title']} ({g['status']})" for g in gs) or "No goals yet."
        m = ID.match(low)
        if m:
            verb, wid = m.group("verb") or "show", m.group("id").upper()
            if wid.startswith("G"):
                g = board.goals.get(wid)
                if g is None or not org.access.can(person, "decisions.founder"):
                    return f"There's no {wid}."
                if verb in ("stop", "cancel"):
                    was = {w.id: kept(w) for w in board.of_goal(wid) if w.open}
                    n = board.stop_goal(wid, person)
                    if was:
                        org.undo.did(person, "work", f"goal {wid} stopped: {g.title}", items=was, goal=wid)
                    org.save_state()
                    return (
                        f"{wid} stopped; {n} step(s) cancelled. Cards already on the approval desk stay there "
                        f"until you "
                        "decide."
                        if g.status == "stopped"
                        else f"{wid} is already {g.status}."
                    )
                return goal_summary(g)
            w = board.items.get(wid)
            if w is None or not may_ask(person, w.action):
                return f"There's no {wid}."
            if verb == "show":
                return (
                    f"{w.id} · {w.title}: {STATE_WORDS[w.status]}"
                    + (f". {w.error or w.note}" if w.error or w.note else "")
                    + (f"\n\n{w.result['text']}" if w.result.get("text") else "")
                )
            was = {wid: kept(w)}
            ok = (
                board.retry(wid, person)
                if verb in ("retry", "start")
                else board.cancel(wid, person, skip=verb == "skip")
            )
            if ok and verb not in ("retry", "start"):
                org.undo.did(person, "work", f"{wid} {'skipped' if verb == 'skip' else 'cancelled'}: {w.title}",
                             items=was)
            if not ok:
                return f"{wid} is {STATE_WORDS[w.status]}, so there's nothing to {verb}."
            quiet.add(wid)
            try:
                board.advance()
            finally:
                quiet.discard(wid)
            org.save_state()
            return answer(w) if verb in ("retry", "start") else f"{wid} {STATE_WORDS[w.status]}."
        intent = intents.recognise(text)
        if intent is None:
            return None
        return ask(intent, person) if intent.action.startswith("ask.") else begin(intent, person)

    org.dispatcher.handlers.append(handler)

    def route_instruction(person: str, text: str) -> str | None:
        """An instruction no rule knows: a free model may name the capability that fits. None when none does."""
        mine = {k: c for k, c in board.capabilities.items() if may_ask(person, k)}
        intent = intents.ask_model(org.router, text, mine, org.settings.org_name)
        return begin(intent, person) if intent is not None else None

    org.route_instruction = route_instruction

    def offer_items(person: str, items: list) -> int:
        """Meeting items a department can do now, each with a button. A person starts them (nothing starts itself)."""
        n = 0
        for b in items:
            intent = intents.recognise(b.text)
            if (
                intent is not None
                and not intent.action.startswith("ask.")
                and n < 5
                and (intent.action == "goal" or may_ask(person, intent.action))
            ):
                org.message(
                    person, f"From the notes, for {b.department}: {b.text}", [Button(f"work_do:{b.id}", "Start it")]
                )
                n += 1
        return n

    org.offer_items = offer_items

    def tick(now: datetime) -> None:
        if board.advance():
            org.deliver()

    org.scheduler.add(Job("work_board", time(0, 0), tick, every=timedelta(minutes=2)))

    def tidy(now: datetime) -> None:
        for wid in board.tidy():
            saved.pop(wid, None)
            if org.journal is not None:
                org.journal.delete_record("work", wid)

    org.scheduler.add(Job("work_tidy", time(4, 10), tidy))


class _Typed:
    """A typed command, for asking an existing handler on someone's behalf."""

    button_reply = None
    has_media = False
