"""Self-check: A.R.T.H.U.R. notices its own problems and says so once, with the fix.

Each check returns Issues. The watchdog tells the founder about a new issue once, reminds after a day if it's
still there, and says when it's resolved. One protective action is automatic: if too many cold emails bounce,
outreach pauses itself to protect the domain ("resume" restarts it). Everything else is only reported.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

LANE_STALE_HOURS = 36
APPROVALS_OLD_DAYS = 3
BOUNCE_PAUSE = 0.08        # 8% bounces in a week pauses outreach (providers flag domains around 5-10%)
BOUNCE_MIN_SENT = 40
OUTBOX_STUCK = 15
REMIND_HOURS = 24


@dataclass
class Issue:
    key: str
    text: str
    fix: str
    serious: bool = False


@dataclass
class Watchdog:
    checks: list[Callable[[datetime], list[Issue]]] = field(default_factory=list)
    open: dict[str, str] = field(default_factory=dict)        # issue key -> ISO time last told
    known: dict[str, Issue] = field(default_factory=dict)     # issue key -> the open issue

    def run(self, now: datetime) -> tuple[list[Issue], list[str]]:
        """(issues to tell now, texts of issues that resolved since the last run)."""
        found: dict[str, Issue] = {}
        for check in self.checks:
            for i in check(now):
                found[i.key] = i
        tell = []
        for key, issue in found.items():
            self.known[key] = issue
            last = self.open.get(key)
            if last is None or now - datetime.fromisoformat(last) >= timedelta(hours=REMIND_HOURS):
                tell.append(issue)
                self.open[key] = now.isoformat()
        gone = [k for k in self.known if k not in found]
        resolved = [self.known.pop(k).text for k in gone]
        for k in gone:
            self.open.pop(k, None)
        return tell, resolved

    def current(self, now: datetime) -> list[Issue]:
        """Run the checks for someone asking; everything open counts as told."""
        tell, _ = self.run(now)
        for i in tell:
            self.open[i.key] = now.isoformat()
        return list(self.known.values())


# -- the checks, built from the org --------------------------------------------------------------
def lane_check(lane, active: bool) -> Callable[[datetime], list[Issue]]:
    def check(now: datetime) -> list[Issue]:
        if not active or lane.paused:
            return []
        waiting = lane.queued()
        if not waiting:
            return []
        oldest = min(j.created_at for j in waiting)
        hours = (now - oldest).total_seconds() / 3600
        if hours < LANE_STALE_HOURS:
            return []
        return [Issue("lane", f"Claude hasn't picked up work for {int(hours)} hours ({len(waiting)} job(s) "
                              "waiting: posts, pitches or research).",
                      "Turn your PC on, or run tools\\run_lane.ps1 once. If it fails, check that Claude Code "
                      "is signed in and the 'anantam-lane' connector is listed in 'claude mcp list'.")]
    return check


def approvals_check(desk) -> Callable[[datetime], list[Issue]]:
    def check(now: datetime) -> list[Issue]:
        old = [r for r in desk.pending() if now - r.created_at > timedelta(days=APPROVALS_OLD_DAYS)]
        if len(old) < 3:
            return []
        return [Issue("approvals", f"{len(old)} approvals have waited more than {APPROVALS_OLD_DAYS} days.",
                      "Open the dashboard ('dashboard') and clear them, or reject what's no longer useful.")]
    return check


def outbox_check(org) -> Callable[[datetime], list[Issue]]:
    def check(now: datetime) -> list[Issue]:
        n = len(org.outbox.messages)
        if n < OUTBOX_STUCK:
            return []
        why = (org.delivery_errors[-1][:160] if org.delivery_errors else "no chat channel is connected")
        return [Issue("outbox", f"{n} messages to the team couldn't be delivered ({why}).",
                      "Check the bot token in the secret file and that the team has messaged the bot once.",
                      serious=True)]
    return check


def scheduler_check(scheduler, seen: dict) -> Callable[[datetime], list[Issue]]:
    def check(now: datetime) -> list[Issue]:
        errs = scheduler.errors
        new = errs[seen.get("n", 0):]
        seen["n"] = len(errs)
        if not new:
            return []
        return [Issue(f"jobs:{len(errs)}", f"{len(new)} scheduled job(s) failed, latest: {new[-1][:160]}",
                      "Usually temporary. If it repeats, send this message to whoever maintains the system.")]
    return check


def publisher_check(publisher, seen: dict) -> Callable[[datetime], list[Issue]]:
    def check(now: datetime) -> list[Issue]:
        errs = publisher.errors
        new = errs[seen.get("n", 0):]
        seen["n"] = len(errs)
        if not new:
            return []
        token = any("token" in e.lower() or "oauth" in e.lower() or "190" in e for e in new)
        fix = ("The Instagram access token has probably expired: make a new long-lived token in the Meta app "
               "and put it in IG_ACCESS_TOKEN." if token else
               "Posts fell back to guided jobs for the social media lead, so nothing is lost.")
        return [Issue("publisher", f"Automatic posting failed {len(new)} time(s): {new[-1][:160]}", fix)]
    return check


def bounce_rate(leads, today: date) -> tuple[int, int]:
    """(emails first sent in the last 7 days, how many of those leads bounced)."""
    since = (today - timedelta(days=7)).isoformat()
    recent = [ld for ld in leads if any(t["kind"] == "email" and t.get("on", "") >= since for t in ld.touches)]
    return len(recent), sum(1 for ld in recent if ld.stage.value == "bad_email")


def bounce_check(org, pause: Callable[[str], None]) -> Callable[[datetime], list[Issue]]:
    def check(now: datetime) -> list[Issue]:
        sent, bounced = bounce_rate(org.outreach.leads.values(), now.date())
        if sent < BOUNCE_MIN_SENT or bounced / sent < BOUNCE_PAUSE:
            return []
        if "outreach" not in org.gate.kill_switches:
            pause("outreach")
        return [Issue("bounces", f"{bounced} of {sent} cold emails this week bounced ({bounced * 100 // sent}%). "
                                 "I've paused outreach to protect the domain's reputation.",
                      "Usually it's stale addresses on old pages. Bounced addresses are never emailed again. Say "
                      "'resume' when you're ready to send again.", serious=True)]
    return check


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
