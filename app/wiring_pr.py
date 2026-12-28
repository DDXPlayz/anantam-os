"""Wires PR and publicity (app/departments/pr.py): a blog story and press note after confirmed sessions."""
from __future__ import annotations

from dataclasses import asdict
from datetime import time

from app.departments.pr import PRDepartment, Story
from app.departments.track_record import SUBJECT as PAST
from app.workflows.scheduler import Job


def attach_pr(org) -> None:
    from app.wiring_growth import pitch_context

    def note(subject: str) -> str:
        f = org.facts.current(subject, "founder_note")
        return str(f.value) if f is not None else ""

    def verified(subject: str):
        """Past work: only what the founder confirmed for public text. Sessions: every verified fact."""
        return org.track_record.quotable(subject) if subject.startswith(PAST) else org.social.verified(subject)
    org.pr = PRDepartment(lane=org.lane, desk=org.desk, handoffs=org.handoffs, verified=verified,
                          context=lambda: pitch_context(org, "pr"), notify_card=org.notify_card,
                          notify_handoff=org.notify_handoff, org=org.settings.org_name, note=note,
                          cite=org.track_record.cite)
    if org.journal is not None:
        for d in org.journal.records("pr"):
            org.pr.stories = {k: Story(**v) for k, v in d.get("stories", {}).items()}
            org.pr.recent_subjects = list(d.get("recent", []))
    org.savers.append(lambda journal: journal.put_record("pr", "state", {
        "stories": {k: asdict(v) for k, v in org.pr.stories.items()}, "recent": org.pr.recent_subjects}))
    org.events.subscribe("activity.confirmed", org.pr.on_activity_confirmed)
    org.events.subscribe("approval.approved", org.pr.on_approved)
    org.events.subscribe("approval.rejected", org.pr.on_rejected)

    def handler(person: str, msg, text: str) -> str | None:
        t = text.lower().strip(" ?/.!")
        if t in ("blog", "pr story", "write a blog", "write a blog post", "press note", "pr"):
            return org.pr.ask()
        if t.startswith(("blog:", "blog about ", "pr story:")):
            name = text.split(":", 1)[1] if ":" in text else text[len("blog about "):]
            subject = org.track_record.find_activity(name)
            if subject is None:
                return ("Which past activity? Use a word from its name in 'track record'. Just 'blog' writes about "
                        "your latest session.")
            title = next(g.title for g in org.track_record.groups() if g.key == subject)
            out = org.pr.ask_past(subject, title.split(":")[0])
            org.save_state()
            return out
        if t in ("pr status", "stories", "blog status"):
            return org.pr.summary()
        return None
    org.dispatcher.handlers.append(handler)
    org.scheduler.add(Job("pr_story", time(18, 7), lambda now: (org.pr.daily(now), org.save_state())))
