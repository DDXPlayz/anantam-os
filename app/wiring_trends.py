"""Wires the trend scout: weekly research by Claude, context for posts and plans, sounds for reels."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, time

from app.departments.trends import IST, Trend, TrendScout
from app.workflows.scheduler import Job


def attach_trends(org, base_context):
    """Returns the context function for social work: what Anantam may say, plus this week's trends and dates."""
    org.trends = TrendScout(org.lane, org.settings.org_name, org.settings.about)
    if org.journal is not None:
        for d in org.journal.records("trends"):
            org.trends.items = [Trend(**t) for t in d.get("items", [])]
    org.savers.append(lambda journal: journal.put_record("trends", "state",
                                                         {"items": [asdict(t) for t in org.trends.items]}))

    def today():
        return datetime.now(IST).date()

    org.publisher.suggest_sounds = lambda: org.trends.sounds(today())

    def social_context() -> str:
        extra = org.trends.context(today())
        return base_context() + ("\n\n" + extra if extra else "")

    def handler(person: str, msg, text: str) -> str | None:
        if text.lower().strip(" ?/") in ("trends", "trending", "what's trending", "whats trending"):
            return org.trends.summary(today())
        return None

    org.dispatcher.handlers.append(handler)
    # Saturday evening, so Sunday's content plan uses fresh trends.
    org.scheduler.add(Job("trend_scout", time(19, 7), lambda now: (org.trends.weekly(now), org.save_state()),
                          weekday=5))
    return social_context
