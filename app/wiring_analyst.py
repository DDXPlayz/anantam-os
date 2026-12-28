"""Wires the social analyst and page-look manager. Its numbers go to the results store (app/departments/results.py,
ADR-0031), so the report, the best posting hour and every post's performance survive a restart."""
from __future__ import annotations

from datetime import datetime, time, timezone

import httpx

from app.departments.analyst import GridProfile, InstagramReader, best_hour, look_of, profile_from_bytes, \
    profile_from_paths, weekly_report
from app.departments.results import Results
from app.media.faces import read_image
from app.workflows.scheduler import Job


def attach_analyst(org, env: dict[str, str]) -> None:
    org.ig_reader = InstagramReader(env.get("IG_USER_ID"), env.get("IG_ACCESS_TOKEN"),
                                    login=(env.get("IG_LOGIN") or "instagram").lower())
    org.grid = GridProfile([])
    org.latest_social_report = None
    org.results = Results()
    if org.journal is not None:
        for d in org.journal.records("results"):
            org.results = Results.from_dict(d)
    if org.results.analyst.get("report"):
        org.latest_social_report = org.results.analyst["report"]
    if org.results.analyst.get("best_hour") is not None:
        org.best_post_hour = org.results.analyst["best_hour"]
    org.savers.append(lambda journal: journal.put_record("results", "all", org.results.to_dict()))

    def refresh_grid(now: datetime | None = None) -> GridProfile:
        if org.ig_reader.configured:
            try:
                posts = org.ig_reader.recent(9)
                blobs = []
                for p in posts:
                    if p.media_url and p.media_url.startswith("https://"):
                        r = org.ig_reader.http.get(p.media_url)
                        if r.status_code == 200:
                            blobs.append(r.content)
                org.grid = profile_from_bytes(blobs)
                return org.grid
            except httpx.HTTPError:
                pass
        # Not connected yet: our own approved posts stand in for the grid, newest first.
        approved = sorted((r for r in org.desk.requests.values()
                           if r.status.value == "approved" and r.action.kind == "post" and r.media),
                          key=lambda r: r.created_at, reverse=True)
        paths = [org.media.assets[r.media[0]].postable_path for r in approved[:9] if r.media[0] in org.media.assets]
        org.grid = profile_from_paths([p for p in paths if p])
        return org.grid

    org.refresh_grid = refresh_grid

    # The cover (first photo) of a photo dump is the one that sits best in the grid.
    base_media_for = org.social.media_for

    def media_for(activity: str):
        picks = base_media_for(activity) if base_media_for else []
        if len(picks) < 2 or not org.grid.looks:
            return picks
        def fit(asset) -> float:
            # Only a ranking for the card, so the version approvers see is the one to judge: before the face check
            # (ADR-0026) a photo has no postable file yet. Nothing is posted from here; that still waits for the check.
            path = asset.review_path
            img = read_image(path) if path else None
            return org.grid.fit(look_of(img)) if img is not None else 0.0
        top = picks[:5]
        cover = max(top, key=fit)
        return [cover] + [p for p in picks if p is not cover]

    org.social.media_for = media_for

    def weekly(now: datetime) -> None:
        try:
            posts = org.ig_reader.recent(25)
        except httpx.HTTPError:
            posts = []
        refresh_grid(now)
        hour = best_hour(posts)
        if hour is not None:
            org.best_post_hour = hour
        report = weekly_report(posts, now) if org.ig_reader.configured else \
            "Instagram report: not connected yet, so no reach numbers. Posts are still going out by hand."
        report += "\n" + org.grid.advice()
        org.latest_social_report = report
        org.results.record_posts(posts)
        org.results.set_analyst(report, hour, now)
        people = set(org.founders()) | set(org.access.holders("social.publish_manual"))
        for person in sorted(people):
            org.message(person, report)
        org.deliver()

    org.social_weekly = weekly
    org.scheduler.add(Job("social_report", time(9, 13), weekly, weekday=0))

    # -- weekly founder report: email (if the outreach mailbox is set up) and chat ------------------
    from app.channels.email import EmailError, OutboundEmail
    from app.departments.reports import weekly_digest

    def founder_report(now: datetime) -> str:
        subject, body = weekly_digest(org, now)
        to = env.get("FOUNDER_EMAIL")
        smtp = org.outreach.smtp if org.outreach is not None else None
        if to and smtp is not None and smtp.configured:
            try:
                smtp.send(OutboundEmail(to, subject, body))
            except EmailError as exc:
                org.outreach.errors.append(str(exc))
        for person in org.founders():
            org.message(person, subject + "\n\n" + body)
        org.deliver()
        return body

    org.founder_report = founder_report
    org.scheduler.add(Job("weekly_report", time(18, 29), founder_report, weekday=6))
    org.scheduler.add(Job("grid_refresh", time(6, 51), lambda now: refresh_grid(now)))
    if not org.ig_reader.configured:
        refresh_grid(datetime.now(timezone.utc))          # cheap and local; the API version runs on schedule
