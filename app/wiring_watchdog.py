"""Wires the self-check: every two hours, problems are told once (quietly at night unless serious)."""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.core.events import Event
from app.workflows.scheduler import Job
from app.workflows.watchdog import (IST, Watchdog, approvals_check, bounce_check, lane_check, outbox_check,
                                    publisher_check, scheduler_check)


def attach_watchdog(org, env: dict[str, str]) -> None:
    def pause(switch: str) -> None:
        org.gate.kill_switches.add(switch)
        org.audit.record("watchdog", "system.paused", switch, "ok", "automatic: bounce rate")
        org.events.publish(Event(type="system.paused", source="watchdog", payload={"switch": switch}))

    dog = Watchdog(checks=[
        lane_check(org.lane, bool(env.get("LANE_TOKEN"))),
        approvals_check(org.desk),
        outbox_check(org),
        scheduler_check(org.scheduler, {}),
        publisher_check(org.publisher, {}),
        bounce_check(org, pause),
    ])
    org.watchdog = dog

    def run(now: datetime) -> int:
        tell, resolved = dog.run(now)
        night = not 8 <= now.astimezone(IST).hour < 22
        told = 0
        for issue in tell:
            if night and not issue.serious:
                dog.open.pop(issue.key, None)              # tell it in the morning instead
                continue
            org.tell_founders(f"Something needs a look: {issue.text}\nFix: {issue.fix}")
            told += 1
        for text in resolved:
            org.tell_founders(f"Sorted: {text[:120]}")
        if told or resolved:
            org.deliver()
        return told

    org.run_watchdog = run

    def handler(person: str, msg, text: str) -> str | None:
        if text.lower().strip(" ?/") not in ("health", "issues", "problems", "is everything ok", "system"):
            return None
        issues = dog.current(datetime.now(IST))
        if not issues:
            return "All good: no problems found in my own checks (Claude lane, delivery, jobs, posting, email)."
        return "\n\n".join(f"- {i.text}\n  Fix: {i.fix}" for i in issues)

    org.dispatcher.handlers.append(handler)
    org.scheduler.add(Job("watchdog", time(0, 0), run, every=timedelta(hours=2)))
