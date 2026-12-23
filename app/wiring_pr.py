"""Wires PR and publicity (app/departments/pr.py): a blog story and press note after confirmed sessions."""
from __future__ import annotations

from dataclasses import asdict
from datetime import time

from app.departments.pr import PRDepartment, Story
from app.workflows.scheduler import Job


def attach_pr(org) -> None:
    from app.wiring_growth import org_context

    def note(subject: str) -> str:
        f = org.facts.current(subject, "founder_note")
        return str(f.value) if f is not None else ""
    org.pr = PRDepartment(lane=org.lane, desk=org.desk, handoffs=org.handoffs, verified=org.social.verified,
                          context=lambda: org_context(org), notify_card=org.notify_card,
                          notify_handoff=org.notify_handoff, org=org.settings.org_name, note=note)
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
        if t in ("pr status", "stories", "blog status"):
            return org.pr.summary()
        return None
    org.dispatcher.handlers.append(handler)
    org.scheduler.add(Job("pr_story", time(18, 7), lambda now: (org.pr.daily(now), org.save_state())))
