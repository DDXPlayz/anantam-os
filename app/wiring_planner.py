"""Wires the weekly content plan: planned posts, archive photos, publishing on time."""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.core.facts import Status
from app.departments.analyst import look_of
from app.departments.planner import Planner
from app.media.faces import read_image
from app.workflows.scheduler import Job


def attach_planner(org, context) -> None:
    def allowed_numbers() -> set[int]:
        counts = [int(f.value) for f in org.facts.all() if f.kind == "participant_count"
                  and f.status is Status.VERIFIED and org.facts.is_current(f.id)]
        return set(counts) | ({sum(counts), len(counts)} if counts else set())

    def busy_days(start, end) -> set:
        return {a.on for a in org.dispatcher.activities if start <= a.on <= end
                and a.status.value in ("expected", "postponed")}

    def archive_photo() -> str | None:
        used = {m for r in org.desk.requests.values() for m in r.media}
        options = [a for a in org.media.assets.values()      # unchecked too: the card is where faces are checked
                   if a.kind == "image" and a.review_path and a.source != "studio" and a.id not in used]
        if not options:
            return None
        if org.grid.looks:
            def fit(a) -> float:
                img = read_image(a.review_path)
                return org.grid.fit(look_of(img)) if img is not None else 0.0
            return max(options[:30], key=fit).id
        return min(options, key=lambda a: a.created_at).id          # the oldest: a real throwback

    org.planner = Planner(lane=org.lane, desk=org.desk, notify_card=org.notify_card, context=context,
                          allowed_numbers=allowed_numbers, busy_days=busy_days, archive_photo=archive_photo,
                          org=org.settings.org_name)
    org.lane.on_result("social.plan", lambda job: (org.planner.on_plan(job), org.deliver()))
    def post_time() -> time:
        hour = getattr(org, "best_post_hour", None)          # learned by the analyst from real engagement
        return time(hour, 0) if hour is not None else time(18, 30)

    org.planner.post_time = post_time

    def hold(rid: str):
        at = org.planner.schedule.get(rid)
        return datetime.fromisoformat(at) if at else None

    org.publisher.hold_until = hold

    def publish_due(now: datetime) -> int:
        n = org.publisher.finish()                # what a crash interrupted
        n += org.publisher.retry_waiting()        # what the gate held at send time (a daily cap, a permission)
        for rid in org.planner.due(now):
            r = org.desk.requests.get(rid)
            if r is None or r.status.value in ("rejected", "blocked"):
                org.planner.schedule.pop(rid, None)
            elif r.status.value == "approved":
                if rid not in org.publisher.published:
                    org.publisher.publish(r)
                    n += 1
                org.planner.schedule.pop(rid, None)
        if n:
            org.deliver()
        return n

    org.publish_planned = publish_due
    if org.journal is not None:
        for d in org.journal.records("planner"):
            org.planner.schedule.update(d.get("schedule", {}))
    org.savers.append(lambda journal: journal.put_record("planner", "state", {"schedule": org.planner.schedule}))
    org.scheduler.add(Job("content_plan", time(20, 13), lambda now: (org.planner.weekly(now), org.save_state()),
                          weekday=6))
    org.scheduler.add(Job("planned_posts", time(0, 0), publish_due, every=timedelta(minutes=10)))
