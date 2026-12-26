"""Away mode: what counts as urgent while the founder is away, and the phrases that start and end it.

Plain rules, no AI: an urgent item must never wait on a model's free allowance, and the same text must always
get the same answer. The founder's list (2 Dec handoff, task F): money, legal or registration, anything about
children, press, a lead asking for a call within 48 hours, and system failures.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from app.pa.reminders import WEEKDAYS, parse_new_date

MONEY = re.compile(r"\b(payments?|paid|unpaid|invoices?|refunds?|bank|upi|cheques?|reimburs\w*|chargebacks?|"
                   r"overdue|donation received|inr|rs\.?\s?\d[\d,]*|fees?)\b|₹", re.I)
LEGAL = re.compile(r"\b(legal|lawyers?|advocate|court|summons|police|fir|notice from|registration|registrar|"
                   r"register(ed)? (as|the)|compliance|tax|gst|tds|80g|12a|fcra|csr-1|ca|chartered accountant|"
                   r"roc|mca|trust deed|contracts?|agreements?|copyright|takedown|dmca)\b", re.I)
# Children: Anantam's posts mention children all the time, so a plain mention isn't enough. Words that are
# always about a child's welfare or their family count alone; a word for a child counts next to a concern.
CHILD_ALONE = re.compile(r"\b(safeguarding|parents?|guardians?|consent forms?|participant data)\b", re.I)
CHILD = re.compile(r"\b(child|children|kids?|minors?|students?|participants?|boys?|girls?)\b", re.I)
CONCERN = re.compile(r"\b(safety|injur\w*|hurt|unwell|sick|ill|missing|abuse\w*|harass\w*|bull(y|ied|ying)|"
                     r"complain\w*|incident|accident|emergency|medical|hospital|allerg\w*|consent|"
                     r"pick ?up|upset|crying)\b", re.I)
PRESS = re.compile(r"\b(press|journalists?|reporters?|newspapers?|media (en|in)quir\w*|interviews?|tv channel)\b",
                   re.I)
SYSTEM = re.compile(r"(something needs a look|system note|\b(failed|failures?|errors?|crash(ed)?|outage|"
                    r"is down|went down|not delivered|can't reach|cannot reach|token expired|expired token|"
                    r"out of (disk|space)|stopped working)\b)", re.I)
CALL = re.compile(r"\b(call|meet|meeting|zoom|google meet|teams|speak|talk|catch up|hop on)\b", re.I)
SOON = re.compile(r"\b(today|tonight|tomorrow|asap|urgent(ly)?|right away|this (morning|afternoon|evening)|"
                  r"within (24|48) ?h(ou)?rs?|in the next (day|two days|48 hours))\b", re.I)
DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b")

REASONS = ("money", "legal or registration", "children", "press", "a lead wants a call soon", "system failure")

AWAY = re.compile(r"^(?:arthur,?\s*)?(?:i'?m|i am|im|i'll be|ill be|i will be)\s+(?:away|travell?ing|on (?:a )?trip|"
                  r"on leave|off|out)\b(?P<rest>.*)$|^away mode(?: on)?\b(?P<rest2>.*)$|^going away\b(?P<rest3>.*)$|"
                  r"^away\s+(?P<rest4>(?:until|till|til|for)\b.*)$",
                  re.I)
BACK = re.compile(r"^(?:arthur,?\s*)?(?:i'?m back|i am back|im back|back now|i'?m home|away mode off|"
                  r"end away mode|stop away mode)\b", re.I)
UNTIL = re.compile(r"\b(?:until|till|til|through)\b(?P<when>.+)$", re.I)
FOR_DAYS = re.compile(r"\bfor (?P<n>\d{1,2}|a|one|two|three|four|five|six|seven) (?P<unit>days?|weeks?)\b", re.I)
WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def _call_soon(text: str, today: date) -> bool:
    """A lead asking for a call within 48 hours: a call word plus 'tomorrow', a weekday or a date close by."""
    if not CALL.search(text):
        return False
    if SOON.search(text):
        return True
    low = text.lower()
    for i, name in enumerate(WEEKDAYS):
        if re.search(rf"\b{name}\b", low) and (i - today.weekday()) % 7 <= 2:
            return True
    for m in DATE.finditer(text):
        d, mth, y = int(m.group(1)), int(m.group(2)), m.group(3)
        year = (int(y) + (2000 if len(y) == 2 else 0)) if y else today.year
        try:
            when = date(year, mth, d)
        except ValueError:
            continue
        if 0 <= (when - today).days <= 2:
            return True
    return False


def urgent_reason(text: str, today: date) -> str | None:
    """Why a message must reach the founder even while they're away, or None when it can wait for the digest."""
    if SYSTEM.search(text):
        return "system failure"
    if CHILD_ALONE.search(text) or (CHILD.search(text) and CONCERN.search(text)):
        return "children"
    if MONEY.search(text):
        return "money"
    if LEGAL.search(text):
        return "legal or registration"
    if PRESS.search(text):
        return "press"
    if _call_soon(text, today):
        return "a lead wants a call soon"
    return None


def is_back(text: str) -> bool:
    return bool(BACK.match(text.strip()))


def parse_away(text: str, today: date) -> tuple[bool, date | None, str | None]:
    """'I'm away until Sunday' -> (True, the Sunday, None). The date is the day they're back.

    Returns (matched, back_on, problem). back_on None with no problem means away until they say "I'm back".
    """
    m = AWAY.match(text.strip())
    if not m:
        return False, None, None
    rest = (m.group("rest") or m.group("rest2") or m.group("rest3") or m.group("rest4") or "").strip(" .!,")
    until = UNTIL.search(rest)
    if until:
        back_on = parse_new_date(until.group("when").lower().strip(), today)
        if back_on is not None and (today - back_on).days > 30:
            back_on = back_on.replace(year=back_on.year + 1)      # "until 3/1" said in December
        if back_on is None:
            return True, None, ("I didn't catch the date. Say, for example, \"I'm away until Sunday\" "
                                "or \"until 15/12\".")
    else:
        days = FOR_DAYS.search(rest)
        if days:
            n = int(days.group("n")) if days.group("n").isdigit() else WORDS[days.group("n").lower()]
            n *= 7 if days.group("unit").lower().startswith("week") else 1
            back_on = today + timedelta(days=n)
        elif rest and not re.fullmatch(r"(now|for now|from now|from today|for a while|for some time)", rest, re.I):
            return False, None, None          # "I'm off to the market": not away mode
        else:
            back_on = None
    if back_on is not None and back_on <= today:
        return True, None, "That day has already started. Give me the day you're back, for example \"until Sunday\"."
    return True, back_on, None
