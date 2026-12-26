"""Weekly content plan: about a post a day, so the page keeps moving between sessions.

Claude (the lane) proposes posts for the coming week's empty days: behind the scenes, throwbacks from archive
photos, partner thanks, STEM curiosities, calls to action. Every number must be one Anantam has verified.
Each post is approved on its own card and goes out at its planned time.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from app.core.facts import Sensitivity
from app.departments.social import grounded
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.lane import ClaudeLane, LaneJob, lane_author

IST = timezone(timedelta(hours=5, minutes=30))
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
POST_TIME = time(18, 30)                       # local; the analyst's best time can override it

PLAN_INSTRUCTIONS = """Plan {n} Instagram posts for {org} for these days next week: {days}.
Mix: behind the scenes, a throwback to a past session (a photo will be attached), a STEM curiosity linked to
what students build, thanks to a partner only if one is named in the context, one clear call to action.
Rules: use ONLY facts in the context; any number must appear in the context; never name or describe a child;
40 to 100 words each, 2 to 4 hashtags; varied openings. This is communication only: never plan sessions.
Format exactly, one block per post:
DAY: <MON|TUE|WED|THU|FRI|SAT|SUN>
TYPE: <behind-the-scenes|throwback|curiosity|thanks|call-to-action>
POST:
<the caption>
---"""

BLOCK = re.compile(r"DAY:\s*(\w+)\s*\nTYPE:\s*([\w-]+)\s*\nPOST:\s*\n(.*?)(?=\n---|\Z)", re.S)


@dataclass
class PlannedPost:
    day: date
    kind: str
    text: str


def parse_plan(text: str, week_start: date) -> list[PlannedPost]:
    out = []
    for day, kind, body in BLOCK.findall(text):
        d = day.strip().upper()[:3]
        if d in DAYS and body.strip():
            out.append(PlannedPost(week_start + timedelta(days=DAYS.index(d)), kind.lower(), body.strip()))
    return out


class Planner:
    def __init__(self, *, lane: ClaudeLane, desk: ApprovalDesk, notify_card: Callable[[ApprovalRequest, list[str]],
                 None], context: Callable[[], str], allowed_numbers: Callable[[], set[int]],
                 busy_days: Callable[[date, date], set[date]], archive_photo: Callable[[], str | None],
                 org: str = "Anantam") -> None:
        self.lane, self.desk, self.notify_card, self.context = lane, desk, notify_card, context
        self.allowed_numbers, self.busy_days, self.archive_photo = allowed_numbers, busy_days, archive_photo
        self.org = org
        self.schedule: dict[str, str] = {}            # approval request id -> ISO publish time (UTC)
        self.post_time: Callable[[], time] | None = None   # the analyst's best hour, when known
        self.rejected: list[str] = []
        self.made: dict[str, dict] = {}               # lane job -> {"requests": [ids], "rejected": [why]}
        self.upcoming: datetime | None = None         # planned time of the post being submitted right now
        lane.on_result("social.plan", self.on_plan)

    def next_week(self, now: datetime) -> tuple[date, list[date]]:
        local = now.astimezone(IST).date()
        start = local + timedelta(days=(7 - local.weekday()) % 7 or 7)       # next Monday
        busy = self.busy_days(start, start + timedelta(days=6))
        return start, [start + timedelta(days=i) for i in range(7) if start + timedelta(days=i) not in busy]

    def weekly(self, now: datetime) -> LaneJob | None:
        start, free = self.next_week(now)
        if not free:
            return None
        days = ", ".join(DAYS[d.weekday()] for d in free)
        return self.lane.submit("social.plan", PLAN_INSTRUCTIONS.format(n=len(free), org=self.org, days=days),
                                f"WEEK_START: {start.isoformat()}\n{self.context()}", Sensitivity.INTERNAL)

    def on_plan(self, job: LaneJob) -> None:
        m = re.search(r"WEEK_START: (\S+)", job.context)
        if not m:
            return
        start = date.fromisoformat(m.group(1))
        allowed, before = self.allowed_numbers(), len(self.rejected)
        made = self.made[job.id] = {"requests": [], "rejected": []}
        for p in parse_plan(job.result or "", start):
            if not grounded(p.text, allowed):
                self.rejected.append(f"{p.day}: ungrounded number")
                continue
            photo = self.archive_photo()
            if photo is None:
                self.rejected.append(f"{p.day}: no face-safe archive photo")
                continue
            at = self.post_time() if self.post_time else POST_TIME
            when = datetime.combine(p.day, at, IST).astimezone(timezone.utc)
            card = f"Planned for {p.day:%a %d %b}, {at:%H:%M} ({p.kind.replace('-', ' ')})\n\n{p.text}"
            self.upcoming = when                      # a standing approval keeps the planned time
            try:
                out = self.desk.submit(OutboundAction("post", "instagram", tier=1), card,
                                       f"ai:social planner ({lane_author(job)})", media=[photo])
            finally:
                self.upcoming = None
            if out.request is not None:
                held = self.schedule.get(out.request.id)
                if held is None or datetime.fromisoformat(held) < when:
                    self.schedule[out.request.id] = when.isoformat()
                made["requests"].append(out.request.id)
                if out.notify:
                    self.notify_card(out.request, out.notify)
        made["rejected"] = self.rejected[before:]

    def due(self, now: datetime) -> list[str]:
        return [rid for rid, at in self.schedule.items() if datetime.fromisoformat(at) <= now]
