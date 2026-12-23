"""Post-activity reminders (Final Architecture, section 5.2).

The AOS records activities the founder mentions; it never plans them. After the date it asks once
(plus one follow-up) for photos and a voice note, and accepts "cancelled" or "postponed".
"""
from __future__ import annotations

import enum
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class ActivityStatus(str, enum.Enum):
    EXPECTED = "expected"
    HELD = "held"
    CANCELLED = "cancelled"
    POSTPONED = "postponed"


@dataclass
class Activity:
    description: str
    on: date
    status: ActivityStatus = ActivityStatus.EXPECTED
    reminders_sent: int = 0
    muted: bool = False
    history: list[str] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


MAX_REMINDERS = 2  # one reminder, one follow-up


def due_reminders(activities: list[Activity], today: date) -> list[Activity]:
    return [a for a in activities
            if a.status in (ActivityStatus.EXPECTED, ActivityStatus.POSTPONED)
            and not a.muted and a.on < today and a.reminders_sent < MAX_REMINDERS]


def reminder_text(a: Activity) -> str:
    if a.reminders_sent == 0:
        return (f"Did \"{a.description}\" happen? Send photos and a quick voice note when you can, "
                "or reply \"cancelled\" / \"postponed to <day>\".")
    return f"Last nudge about \"{a.description}\": photos or a one-line update whenever you're free."


def parse_new_date(text: str, today: date) -> date | None:
    m = re.search(r"\b(?!24/7\b)(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?", text)
    if m:
        d, mth, y = int(m.group(1)), int(m.group(2)), m.group(3)
        year = int(y) + (2000 if len(y) == 2 else 0) if y else today.year
        try:
            day = date(year, mth, d)
            # "on 5/1" said in late December is next January, not one already gone. A recent date stays in the past.
            return day if y or (today - day).days < 180 else date(year + 1, mth, d)
        except ValueError:                             # 31/2, or 24/7: not a date
            return None
    for i, name in enumerate(WEEKDAYS):
        if name in text:
            ahead = (i - today.weekday()) % 7 or 7
            return today + timedelta(days=ahead)
    if "tomorrow" in text or "kal" in text:
        return today + timedelta(days=1)
    return None


def handle_reply(a: Activity, text: str, today: date, has_media: bool = False) -> str:
    t = text.lower()
    if re.search(r"\b(cancel(led)?|nahi hua|cancel ho gaya|didn'?t happen)\b", t):
        a.status = ActivityStatus.CANCELLED
        a.history.append(f"{today}: cancelled")
        return "Noted as cancelled. No more reminders for this one."
    if re.search(r"\b(postpone(d)?|moved|shift(ed)?|aage)\b", t):
        new = parse_new_date(t, today)
        if new:
            a.on, a.status, a.reminders_sent = new, ActivityStatus.POSTPONED, 0
            a.history.append(f"{today}: postponed to {new}")
            return f"Updated: now expected on {new:%a %d %b}."
        return "Got it, postponed. Which day is it now?"
    if re.search(r"\b(mute|stop reminding|band karo)\b", t):
        a.muted = True
        return "Okay, no reminders for this activity."
    if has_media or re.search(r"\b(done|ho gaya|hogaya|happened|went well)\b", t):
        a.status = ActivityStatus.HELD
        a.history.append(f"{today}: held")
        return "Great. I'll record it and send you the key facts to confirm."
    return "Thanks. Is that an update for this session, or something else?"


_parse_new_date = parse_new_date   # old name, kept for existing callers
