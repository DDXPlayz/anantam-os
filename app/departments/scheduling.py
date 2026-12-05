"""Calls with leads, from the founder's own availability (task E).

"I'm free Thursday after 5" becomes two concrete 45-minute slots, a drafted reply to the lead proposing them (sent only
after the founder approves it), and, when the lead picks one, a recorded meeting with a calendar invite.

This is only ever about calls with leads that asked for one. The founder's programme sessions are never planned here.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone

from app.pa.reminders import parse_new_date

IST = timezone(timedelta(hours=5, minutes=30))
CALL_MINUTES = 45

WINDOWS = {"morning": (10, 11), "afternoon": (14, 15), "evening": (17, 18), "noon": (12, 13)}
HOUR = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?"
BETWEEN = re.compile(rf"\b(?:between\s+)?{HOUR}\s*(?:-|to|and)\s*{HOUR}\b", re.I)
AFTER = re.compile(rf"\b(?:after|from)\s+{HOUR}\b", re.I)
BEFORE = re.compile(rf"\b(?:before|till|until)\s+{HOUR}\b", re.I)
AT = re.compile(rf"\b(?:at\s+{HOUR}|(\d{{1,2}})(?::(\d{{2}}))?\s*(am|pm))\b", re.I)
WEEKDAY_SHORT = re.compile(r"\b(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b", re.I)
SHORT_TO_LONG = {"mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday", "thu": "thursday",
                 "thur": "thursday", "thurs": "thursday", "fri": "friday", "sat": "saturday", "sun": "sunday"}

AGREE = re.compile(r"\b(works|work for (me|us)|confirm(ed)?|sounds good|see you|perfect|great|fine|okay|ok|yes|"
                   r"suits|let'?s do|booked|that'?s good)\b", re.I)
DISAGREE = re.compile(r"\b(doesn'?t work|does not work|don'?t work|can'?t|cannot|won'?t|neither|not available|"
                      r"another (time|day)|other (time|day)|next week|reschedule|busy|clash)\b", re.I)


def _hour(h: str, m: str | None, ap: str | None) -> time | None:
    hh, mm = int(h), int(m or 0)
    ap = (ap or "").lower()
    if ap == "pm" and hh < 12:
        hh += 12
    elif ap == "am" and hh == 12:
        hh = 0
    elif not ap and 1 <= hh <= 7:          # "after 5" means 5 pm: nobody proposes a 5 am call
        hh += 12
    if not (0 <= hh < 24 and 0 <= mm < 60):
        return None
    return time(hh, mm)


def _day(low: str, today: date) -> date | None:
    low = WEEKDAY_SHORT.sub(lambda mt: SHORT_TO_LONG[mt.group(1).lower()], low)
    if re.search(r"\btoday\b|\btonight\b", low):
        return today
    return parse_new_date(low, today)


def parse_availability(text: str, now: datetime) -> list[datetime]:
    """Up to two call slots (IST, in the future) from 'Thursday after 5', 'tomorrow at 4pm', 'Mon morning'."""
    low = text.lower()
    local = now.astimezone(IST)
    day = _day(low, local.date())
    if day is None:
        return []
    starts: list[time] = []
    if mt := BETWEEN.search(low):
        a, b = _hour(*mt.group(1, 2, 3)), _hour(*mt.group(4, 5, 6))
        if a and b and mt.group(3) is None and mt.group(6):           # "3 to 5pm": the first takes the second's pm
            a = _hour(mt.group(1), mt.group(2), mt.group(6)) or a
        if a and b and b > a:
            starts = [a] + ([time(a.hour + 1, a.minute)] if (b.hour - a.hour) * 60 + b.minute - a.minute >= 105
                            else [])
    elif mt := AFTER.search(low):
        a = _hour(*mt.group(1, 2, 3))
        if a and a.hour <= 22:
            starts = [a, time(a.hour + 1, a.minute)] if a.hour < 22 else [a]
    elif mt := BEFORE.search(low):
        b = _hour(*mt.group(1, 2, 3))
        if b and b.hour >= 11:
            starts = [time(b.hour - 2, b.minute), time(b.hour - 1, b.minute)]
    elif mt := AT.search(low):
        a = _hour(mt.group(1) or mt.group(4), mt.group(2) or mt.group(5), mt.group(3) or mt.group(6))
        starts = [a] if a else []
    else:
        for word, (h1, h2) in WINDOWS.items():
            if word in low:
                starts = [time(h1), time(h2)]
                break
    slots = [datetime.combine(day, t, IST) for t in starts]
    return [s for s in slots if s > local + timedelta(hours=1)]


def slot_words(s: datetime) -> str:
    """'Thu 10 Dec, 5:00 PM IST'."""
    s = s.astimezone(IST)
    hour = s.strftime("%I:%M %p").lstrip("0")
    return f"{s:%a %d %b}, {hour} IST"


def pick_slot(reply: str, slots: list[datetime]) -> datetime | None:
    """The slot the lead agreed to, or None if they declined the times or it isn't clear which one."""
    if not slots or DISAGREE.search(reply):
        return None
    low = reply.lower()
    named = []
    for s in slots:
        local = s.astimezone(IST)
        h12 = local.hour % 12 or 12
        forms = [rf"\b{h12}(:{local.minute:02d})?\s*(pm|am|o'?clock)?\b", rf"\b{local.hour}:{local.minute:02d}\b"]
        if any(re.search(f, low) for f in forms):
            named.append(s)
    if len(named) == 1:
        return named[0]
    if AGREE.search(reply) and len(slots) == 1:
        return slots[0]
    if re.search(r"\b(first|earlier) (one|slot|time|option)\b", low) and AGREE.search(reply):
        return slots[0]
    if re.search(r"\b(second|later) (one|slot|time|option)\b", low) and AGREE.search(reply) and len(slots) > 1:
        return slots[1]
    return None


def proposal_template(first_name: str, slots: list[datetime], org_name: str = "Anantam") -> str:
    times = "\n".join(f"- {slot_words(s)}" for s in slots)
    return (f"Hi {first_name or 'there'},\n\nThank you, we'd love to talk. Would one of these times work for a "
            f"{CALL_MINUTES}-minute call?\n\n{times}\n\nIf neither suits you, tell us a time that does and we'll "
            f"make it work.\n\nWarm regards,\nTeam {org_name}")
