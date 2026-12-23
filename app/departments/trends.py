"""Trend scout: what's working on Instagram this week, trending reel sounds, and awareness days coming up.

Claude researches the trends in the lane with web search once a week. Only items with a source link are kept,
and they expire after 14 days. Nothing is posted from here. The trends feed the content plan, Claude's
captions and the reel hand-off ("search this sound").

Instagram has no API for trending audio and its library music can't be added by apps. That's why sounds are
suggested by name for the person posting the reel.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from app.config import settings
from app.core.facts import Sensitivity
from app.workflows.lane import ClaudeLane, LaneJob

IST = timezone(timedelta(hours=5, minutes=30))
KEEP_DAYS = 14

# Days a student-led STEM nonprofit in India can mark with a post (month, day, name).
AWARENESS_DAYS = [
    (1, 12, "National Youth Day (India)"),
    (1, 24, "International Day of Education"),
    (2, 11, "International Day of Women and Girls in Science"),
    (2, 28, "National Science Day (India)"),
    (5, 11, "National Technology Day (India)"),
    (6, 5, "World Environment Day"),
    (7, 15, "World Youth Skills Day"),
    (9, 5, "Teachers' Day (India)"),
    (9, 8, "International Literacy Day"),
    (9, 15, "Engineers' Day (India)"),
    (10, 4, "World Space Week begins"),
    (11, 11, "National Education Day (India)"),
    (11, 14, "Children's Day (India)"),
    (12, 22, "National Mathematics Day (India)"),
]

TRENDS_INSTRUCTIONS = """Use web search to find what is working on Instagram right now for education nonprofits,
STEM and maker pages, and student clubs, in India first. Only use pages published in the last 30 days, and give
the link. Return up to 6 post or reel formats and up to 5 trending reel sounds that would suit {org},
{about}. Never invent a sound name: copy it exactly as the source writes it. Skip anything
risky for a page about children's education (mocking, suggestive, political). One per line, exactly:
TREND: <format or idea> | <how {org} could use it, one sentence> | <https link>
AUDIO: <sound name - artist> | <what kind of reel it suits> | <https link>"""

LINE = re.compile(r"^(TREND|AUDIO):\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(https://\S+)\s*$", re.M)


@dataclass
class Trend:
    kind: str           # "trend" | "audio"
    name: str
    use: str
    source: str
    found: str = field(default_factory=lambda: datetime.now(IST).date().isoformat())


def upcoming_days(today: date, within: int = 21) -> list[tuple[date, str]]:
    out = []
    for month, day, name in AWARENESS_DAYS:
        for year in (today.year, today.year + 1):
            d = date(year, month, day)
            if today <= d <= today + timedelta(days=within):
                out.append((d, name))
    return sorted(out)


class TrendScout:
    def __init__(self, lane: ClaudeLane | None, org: str = "Anantam", about: str = settings.about) -> None:
        self.lane, self.org, self.about = lane, org, about
        self.items: list[Trend] = []
        if lane is not None:
            lane.on_result("social.trends", self.on_result)

    def weekly(self, now: datetime) -> LaneJob | None:
        if self.lane is None:
            return None
        return self.lane.submit("social.trends", TRENDS_INSTRUCTIONS.format(org=self.org, about=self.about),
                                f"TODAY: {now.astimezone(IST).date().isoformat()}", Sensitivity.PUBLIC)

    def on_result(self, job: LaneJob) -> None:
        found = [Trend(k.lower(), n[:120], u[:240], s[:300]) for k, n, u, s in LINE.findall(job.result or "")]
        if found:
            self.items = found[:11]

    def current(self, today: date) -> list[Trend]:
        cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
        return [t for t in self.items if t.found >= cutoff]

    def sounds(self, today: date) -> list[str]:
        return [t.name for t in self.current(today) if t.kind == "audio"]

    def context(self, today: date) -> str:
        lines = []
        trends = [t for t in self.current(today) if t.kind == "trend"]
        if trends:
            lines.append("Formats working on Instagram this week (from web research; use where they fit):")
            lines += [f"- {t.name}: {t.use}" for t in trends]
        days = upcoming_days(today)
        if days:
            lines.append("Awareness days coming up (a post may mark one, only with Anantam's real work):")
            lines += [f"- {d:%a %d %b}: {name}" for d, name in days]
        return "\n".join(lines)

    def summary(self, today: date) -> str:
        cur = self.current(today)
        days = upcoming_days(today)
        if not cur and not days:
            return ("No trend research yet: Claude looks every Saturday once the lane is set up. "
                    "No awareness days in the next 3 weeks.")
        out = []
        for t in cur:
            out.append(f"- {'Sound' if t.kind == 'audio' else 'Format'}: {t.name}. {t.use} ({t.source})")
        out += [f"- {d:%d %b}: {name}" for d, name in days]
        return "Trends and dates for the page:\n" + "\n".join(out)
