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


MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
NUMERIC_DATE = re.compile(r"\b(?!24/7\b)(?P<d>\d{1,2})[/-](?P<m>\d{1,2})(?:[/-](?P<y>\d{2,4}))?\b")
NAMED_DATES = (re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? {_MONTH}\b(?:,? (?P<y>20\d\d))?", re.I),
               re.compile(rf"\b{_MONTH} (?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?!:)(?:,? (?P<y>20\d\d))?", re.I))
IN_DAYS = re.compile(r"\b(?:in|after) (?P<n>\d{1,3}|an?|one|two|three|four|five|six|seven|ten) (?P<u>day|week)s?\b|"
                     r"\b(?P<n2>\d{1,3}) (?P<u2>din|hafte) (?:baad|mein|me)\b", re.I)
NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10}
DAY_AFTER = re.compile(r"\b(?:the )?day after tomorrow\b|\bparso(?:n)?\b", re.I)
TOMORROW = re.compile(r"\b(?:tomorrow|tmrw|tomo|kal)\b", re.I)          # whole words: Kalkaji is a place
# Weekday names, their short forms only after a word that makes them a day ("on wed", "by fri"), and Hindi names.
WEEKDAY = re.compile(
    r"\b(?P<full>mon|tues|wednes|thurs|fri|satur|sun)day\b|"
    r"\b(?:on|by|till|until|this|next|every) (?P<short>mon|tues?|wed|thur?s?|fri|sat|sun)\b|"
    r"\b(?P<hindi>somvaa?r|mangalvaa?r|budhvaa?r|guruvaa?r|shukra?vaa?r|shanivaa?r|raviv?aa?r|itvaa?r)\b", re.I)
WEEKDAY_STARTS = (("mon", "som"), ("tue", "man"), ("wed", "bud"), ("thu", "gur"), ("fri", "shu"), ("sat", "sha"),
                  ("sun", "rav", "itv"))


def _weekday_of(m: re.Match) -> int:
    word = (m.group("full") or m.group("short") or m.group("hindi")).lower()[:3]
    return next(i for i, starts in enumerate(WEEKDAY_STARTS) if word in starts)


def _calendar_day(d: int, month: int, year: str | None, today: date) -> date | None:
    try:
        full = (int(year) + (2000 if len(year) == 2 else 0)) if year else today.year
        day = date(full, month, d)
        # "on 5/1" said in late December is next January, not one already gone. A recent date stays in the past.
        return day if year or (today - day).days < 180 else date(full + 1, month, d)
    except ValueError:                                 # 31/2: not a date
        return None


def find_date(text: str, today: date) -> tuple[date, tuple[int, int]] | None:
    """The day a sentence names and where it says so: 5/12, 5 Jan, January 5th, in 3 days, Friday, kal, parso."""
    m = NUMERIC_DATE.search(text)
    if m:
        day = _calendar_day(int(m.group("d")), int(m.group("m")), m.group("y"), today)
        return (day, m.span()) if day else None
    for pattern in NAMED_DATES:
        m = pattern.search(text)
        if m:
            day = _calendar_day(int(m.group("d")), MONTHS.index(m.group("mon").lower()[:3]) + 1, m.group("y"), today)
            if day:
                return day, m.span()
    m = IN_DAYS.search(text)
    if m:
        n, unit = (m.group("n") or m.group("n2")).lower(), (m.group("u") or m.group("u2")).lower()
        days = (int(n) if n.isdigit() else NUMBER_WORDS[n]) * (7 if unit in ("week", "hafte") else 1)
        return today + timedelta(days=days), m.span()
    m = WEEKDAY.search(text)
    if m:
        return today + timedelta(days=(_weekday_of(m) - today.weekday()) % 7 or 7), m.span()
    m = DAY_AFTER.search(text)
    if m:
        return today + timedelta(days=2), m.span()
    m = TOMORROW.search(text)
    return (today + timedelta(days=1), m.span()) if m else None


def parse_new_date(text: str, today: date) -> date | None:
    found = find_date(text, today)
    return found[0] if found else None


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
