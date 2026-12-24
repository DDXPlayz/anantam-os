"""When a personal reminder should go off, from an ordinary sentence. Plain rules, no AI.

"in 20 minutes", "tomorrow at 5pm", "friday 10am", "5 Jan in the evening", "every monday at 9", "kal 5 baje",
"20 minute baad". A sentence that names no time at all gives nothing back, so the person is asked instead of guessed at.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from app.pa.reminders import NUMBER_WORDS, WEEKDAY, _weekday_of, find_date

IST = timezone(timedelta(hours=5, minutes=30))
MORNING = time(9, 0)

_N = r"\d{1,3}|an?|one|two|three|four|five|six|seven|ten|half an?"
RELATIVE = re.compile(
    rf"\b(?:in|after)\s+(?:about\s+)?(?P<n>{_N})\s*(?P<u>min(?:ute)?s?|h(?:ou)?rs?)\b(?:\s+from now)?|"
    rf"\b(?P<n2>\d{{1,3}}|ek|do|teen|aadhe)\s*(?P<u2>min(?:ute)?s?|ghante?|ghanta)\s+(?:baad|mein|me|ka)\b", re.I)
HINDI_NUMBERS = {"ek": 1, "do": 2, "teen": 3, "aadhe": 0.5}
CLOCK = re.compile(r"\b(?P<at>at\s+)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\b\.?|p\.?m\b\.?|baje\b|"
                   r"o'?clock\b)?",
                   re.I)
PARTS = ((re.compile(r"\b(?:at |by )?(?:noon|midday)\b", re.I), time(12, 0)),
         (re.compile(r"\b(?:in the |this )?(?:morning|subah)\b(?: ko)?", re.I), MORNING),
         (re.compile(r"\b(?:in the |this )?(?:afternoon|dopahar)\b(?: ko| mein)?", re.I), time(15, 0)),
         (re.compile(r"\b(?:in the |this )?(?:evening|shaa?m)\b(?: ko| mein)?", re.I), time(18, 0)),
         (re.compile(r"\b(?:at night|tonight|raat)\b(?: ko| mein)?", re.I), time(20, 0)))
TODAY = re.compile(r"\b(?:today|aaj)\b", re.I)
EVERY = re.compile(
    r"\b(?:every\s?day|daily|each day|every (?P<part>morning|evening|night)|roz(?:aana|ana)?|har din)\b|"
    r"\b(?P<work>every weekday|on weekdays|weekdays)\b|"
    r"\b(?:every|each|har) (?P<day>(?:mon|tues|wednes|thurs|fri|satur|sun)day|mon|tues?|wed|thur?s?|fri|sat|sun|"
    r"somvaa?r|mangalvaa?r|budhvaa?r|guruvaa?r|shukra?vaa?r|shanivaa?r|raviv?aa?r|itvaa?r)s?\b|"
    r"\b(?P<week>every week|weekly|har hafte)\b|"
    r"\b(?P<month>every month|monthly|har mahine)\b(?: on the (?P<dom>\d{1,2})(?:st|nd|rd|th)?)?|"
    r"\bevery (?P<hn>\d{1,2}) (?P<hu>hours?|minutes?)\b", re.I)


@dataclass
class When:
    at: datetime                     # UTC
    what: str                        # the sentence without the words about time
    every: str = ""                  # "", "daily", "weekdays", "weekly:0", "monthly:5", "minutes:90"


def _clock(text: str) -> tuple[time, tuple[int, int]] | None:
    """The last time of day named. A bare number counts only after "at" or with minutes, am, pm or baje."""
    found = None
    for m in CLOCK.finditer(text):
        ap = (m.group("ap") or "").lower().replace(".", "").replace("'", "")
        if not (m.group("at") or m.group("m") or ap):
            continue
        h, mm = int(m.group("h")), int(m.group("m") or 0)
        if ap.startswith("p") and h < 12:
            h += 12
        elif ap.startswith("a") and h == 12:
            h = 0
        elif not ap.startswith(("a", "p")) and h < 8 and not (m.group("h").startswith("0")) and not re.search(
                r"\b(morning|subah)\b", text, re.I):
            h += 12                                  # "at 5", "5 baje": nobody means 5 in the morning without saying so
        elif not ap.startswith(("a", "p")) and 8 <= h < 12 and re.search(r"\b(tonight|night|evening|raat|shaa?m)\b",
                                                                         text, re.I):
            h += 12
        if h < 24 and mm < 60:
            found = time(h, mm), m.span()
    return found


def _cut(text: str, spans: list[tuple[int, int]]) -> str:
    for a, b in sorted(spans, reverse=True):
        text = text[:a] + " " + text[b:]
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\b(?:on|at|by|for|ko|in the)\s*(?=$|[,.])", "", text.strip(" ,.-"), flags=re.I)
    return re.sub(r"^\s*(?:on|at|to|that|about|ki|ko|for)\s+", "", re.sub(r"\s+", " ", text), flags=re.I).strip(" ,.-")


def next_time(every: str, after: datetime, at: time) -> datetime:
    """The first moment later than `after` that a repeating reminder falls on (UTC in and out, India time inside)."""
    kind, _, arg = every.partition(":")
    if kind == "minutes":
        return after + timedelta(minutes=int(arg))
    local = after.astimezone(IST)
    for ahead in range(0, 70):
        day = local.date() + timedelta(days=ahead)
        last = calendar.monthrange(day.year, day.month)[1]
        fits = (kind == "daily" or (kind == "weekdays" and day.weekday() < 5)
                or (kind == "weekly" and day.weekday() == int(arg))
                or (kind == "monthly" and day.day == min(int(arg), last)))
        when = datetime.combine(day, at, IST)
        if fits and when > local:
            return when.astimezone(timezone.utc)
    raise ValueError(f"not a repeat: {every}")


def understand(text: str, now: datetime) -> When | None:
    """The time in a reminder and what is left of the sentence. None when it names no time that can still come."""
    local, spans = now.astimezone(IST), []
    rep = EVERY.search(text)
    if rep is None:
        rel = RELATIVE.search(text)
        if rel:
            n, unit = (rel.group("n") or rel.group("n2")).lower(), (rel.group("u") or rel.group("u2")).lower()
            size = (0.5 if n.startswith("half") else float(n) if n.isdigit()
                    else HINDI_NUMBERS.get(n) if rel.group("n2") else NUMBER_WORDS[n])
            if not size:
                return None
            return When((now + timedelta(minutes=size * (60 if unit[0] in "hg" else 1))).astimezone(timezone.utc),
                        _cut(text, [rel.span()]))
    clock = _clock(text)
    if clock:
        spans.append(clock[1])
    part = next(((t, m.span()) for p, t in PARTS if (m := p.search(text))), None)
    if part and (rep is None or not (rep.start() <= part[1][0] < rep.end())):
        spans.append(part[1])
    at = clock[0] if clock else part[0] if part else None

    if rep is not None:
        spans.append(rep.span())
        if rep.group("hn"):
            minutes = int(rep.group("hn")) * (60 if rep.group("hu").lower().startswith("h") else 1)
            if minutes < 5:
                return None
            every = f"minutes:{minutes}"
        elif rep.group("work"):
            every = "weekdays"
        elif rep.group("day"):
            every = f"weekly:{_weekday_of(WEEKDAY.search('every ' + rep.group('day')))}"
        elif rep.group("week"):
            named = WEEKDAY.search(text)
            if named:
                spans.append(named.span())
            every = f"weekly:{_weekday_of(named) if named else local.weekday()}"
        elif rep.group("month"):
            every = f"monthly:{max(1, min(31, int(rep.group('dom') or local.day)))}"
        else:
            every = "daily"
            at = at or {"evening": time(18, 0), "night": time(20, 0)}.get((rep.group("part") or "").lower())
        return When(next_time(every, now, at or MORNING), _cut(text, spans), every)

    found = find_date(text, local.date())
    today = TODAY.search(text)
    if found:
        spans.append(found[1])
        day: date | None = found[0]
        if (at and WEEKDAY.match(text[found[1][0]:]) and (day - local.date()).days == 7
                and not re.search(r"\bnext\s+$", text[:found[1][0]], re.I)
                and datetime.combine(local.date(), at, IST) > local):
            day = local.date()                               # "friday 10am" said early on Friday is today
        before = re.search(r"\b(?:on|by|next|this)\s+$", text[:found[1][0]], re.I)
        if before:
            spans.append(before.span())
    elif today:
        spans.append(today.span())
        day = local.date()
    else:
        day = None
    if day is None and at is None:
        return None
    when = datetime.combine(day or local.date(), at or MORNING, IST)
    if when <= local and day is None:
        when += timedelta(days=1)                            # "at 9am" said at eleven: tomorrow
    if when <= local:
        return None
    return When(when.astimezone(timezone.utc), _cut(text, spans))


def words_for(every: str, at: datetime) -> str:
    """'every Monday at 09:00', or the date and time of a reminder that comes once."""
    local = at.astimezone(IST)
    kind, _, arg = every.partition(":")
    clock = f"{local:%H:%M}"
    if kind == "minutes":
        n = int(arg)
        return f"every {n // 60} hour(s)" if n % 60 == 0 else f"every {n} minutes"
    return {"daily": f"every day at {clock}", "weekdays": f"every weekday at {clock}",
            "weekly": f"every {local:%A} at {clock}",
            "monthly": f"every month on day {arg} at {clock}"}.get(kind, f"{local:%a %d %b at %H:%M}")
