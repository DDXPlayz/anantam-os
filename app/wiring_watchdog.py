"""Wires the self-check: every two hours, problems are told once (quietly at night unless serious)."""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.core.events import Event
from app.workflows.scheduler import Job
from app.workflows.watchdog import (IST, Watchdog, approvals_check, bounce_check, lane_check, outbox_check,
                                    publisher_check, scheduler_check)


def not_connected(org) -> list[str]:
    """What was never set up. Not a fault, but "all good" would be wrong while posts and emails can't leave."""
    out = []
    if not any(r.available and not r.paid and r.provider not in ("core_cpu", "worker", "claude_lane")
               for r in (org.router.routes.values() if org.router is not None else ())):
        out.append("No free AI is set up: replies and drafts come from fixed templates.")
    if not any(ch in org.senders for ch in ("telegram", "whatsapp")):
        out.append("No chat app is set up: I can only talk on this screen.")
    gap = getattr(org, "setup_gap", None)
    if gap is not None:
        out += [g for g in dict.fromkeys(gap(d) for d in ("opportunities", "social", "outreach", "pr", "analyst")) if g]
    return out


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
        out = ("\n\n".join(f"- {i.text}\n  Fix: {i.fix}" for i in issues) if issues else
               "Nothing is broken in what I'm running (Claude lane, delivery, jobs, posting, email).")
        gaps = not_connected(org)
        return out + ("\n\nNot connected yet, so these don't work:\n" + "\n".join(f"- "
        rf"{g}" for g in gaps) if gaps else "")

    org.dispatcher.handlers.append(handler)
    org.scheduler.add(Job("watchdog", time(0, 0), run, every=timedelta(hours=2)))
