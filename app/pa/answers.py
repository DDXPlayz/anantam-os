"""Everyday questions the records answer by themselves: no AI, no waiting, always the same facts.

"What do I have today", "list my leads", "how many students this year", "did anyone reply", "who is on the team".
These used to need a free model; without one the whole status was read out whatever the question was.
"""
from __future__ import annotations

import ast
import operator
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

from app.core.facts import Status

IST = timezone(timedelta(hours=5, minutes=30))
_OUR = r"(?:my |our |the |all |any |your )*"

AGENDA = re.compile(
    r"(?:what(?:'s| is| do i have| have i got)?|anything|show me|tell me|give me|whats) ?(?:on |for |up )*"
    r"(?:my (?:plate|day|agenda|schedule|calendar)|today|tomorrow|this week)(?: (?:for )?(?:today|tomorrow|look "
    r"like))?|"
    r"(?:my )?(?:agenda|day|schedule)(?: (?:for )?(?:today|tomorrow))?|"
    r"what (?:should|do|must) i (?:need to |have to )?(?:focus on|do|work on|get done)(?: (?:today|tomorrow|now|"
    r"next|first))?|"
    r"what(?:'s| is) (?:next|important|urgent)(?: (?:for me|today))?|what needs me|"
    r"(?:aaj|kal) (?:mujhe )?kya(?: kya)? (?:karna )?(?:hai|h)|(?:give me )?(?:the |my )?(?:morning )?brief(?:ing)?")
CLOCK = re.compile(r"(?:what(?:'s| is)? )?(?:the )?(?:current )?time(?: is it)?(?: now)?|kitne baje(?: hain?)?|time "
                   r"kya hu?a(?: hai)?")
DATE = re.compile(r"what(?:'s| is)? (?:the |today'?s )?(?:date|day)(?: is it)?(?: today)?|today'?s date|which day is it"
                  r"|what day is it|aaj kaun ?sa din hai|aaj (?:ki )?(?:date|tarikh)(?: kya hai)?")
NAME = re.compile(r"who are you|what(?:'s| is) your name|what are you|tum kaun ho|aap kaun ho|introduce yourself")
MOOD = re.compile(r"how are (?:you|things)(?: doing)?(?: today)?|how(?:'s| is) it going|kaise ho|kaisa hai|you "
                  r"there|are you there"
                  r"|can you hear me")
SESSIONS = re.compile(r"(?:what|which|any|show me|list|when(?:'s| is| are)?|do we have(?: any)?|show)?\s*(?:are |is "
                      r"|the |our |my )*"
                      r"(?:upcoming |next |planned )*(?:sessions?|workshops?|visits?|events?)"
                      r"(?: (?:are |is )?(?:coming up|planned|next|upcoming|this week|this month|ahead|scheduled|do "
                      r"we have"
                      r"|do i have))*")
REACHED = re.compile(r"(?:how many|total|number of) (?P<who>students?|kids|children|sessions?|workshops?)\b.*")
LEADS = re.compile(rf"(?:list|show(?: me)?|what|which|tell me|see|open) {_OUR}(?:open |new |hot |promising |warm "
                   r")*leads?"
                   r"(?: (?:do we have|have we got|we have|are there|list))?|lead list|(?:kitne|kaun se) leads? "
                   r"(?:hai|hain)")
REPLIES = re.compile(r"(?:did|has|have) (?:anyone|anybody|someone|any(?: of (?:the|our))? leads?) (?:repl(?:y|ied)|"
                     r"answer(?:ed)?|respond(?:ed)?)"
                     r"(?: .*)?|(?:any|new) (?:new )?(?:replies|responses|answers)(?: .*)?|koi reply aaya(?: kya)?")
TEAM = re.compile(r"who(?:'s| is| are)(?: (?:on|in))? (?:the |our |my )?team(?: members?)?|(?:list|show(?: me)?) "
                  r"(?:the |our |my )?team"
                  r"(?: members?)?")
AWAY = re.compile(r"am i (?:in )?away(?: mode)?(?: on)?|is away mode on")
NEWS = re.compile(r"how(?:'s| is| are) (?:everything|things|it all|we)(?: going| doing| looking)?(?: for me| today)?|"
                  r"(?:any|what(?:'s| is)(?: the)?) (?:news|new|updates?|latest)(?: today| for me)?|what(?:'s| "
                  r"has)? happened"
                  r"(?: today| yesterday| while i was (?:away|gone))?|(?:bhai |yaar )?kya (?:chal|ho) ?raha hai|"
                  r"kya (?:status|haal|update) hai|catch me up|fill me in")
CANT_LOOK = re.compile(r".*\b(?:weather|temperature|mausam|cricket|score|stock price|traffic)\b.*")
SUM = re.compile(r"(?:what(?:'s| is)|calculate|how much "
                 r"is)?\s*(?P<sum>[\d(][\d\s.,+\-*/x×÷()%]*(?:of\s+[\d.,]+)?)\s*=?")

_OPS: dict[type, Callable] = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
                              ast.Div: operator.truediv, ast.USub: operator.neg}


def calculate(text: str) -> str | None:
    """'15% of 2000' -> '300'. Plus, minus, times, divided by and percent only; None when it isn't a sum."""
    if not re.search(r"\d\s*(?:[+*/x×÷]|-\s*\d|%\s*of)", text) or len(text) > 60:
        return None
    if re.fullmatch(r"\s*\d{1,4}\s*[-/]\s*\d{1,4}(?:\s*[-/]\s*\d{1,4})?\s*", text):
        return None                                                # 5/12 on its own is a date
    expr = re.sub(r"(\d)\s*%\s*of\s*", r"\1/100*", text.replace(",", ""))
    expr = expr.replace("x", "*").replace("×", "*").replace("÷", "/")

    def value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](value(node.left), value(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -value(node.operand)
        raise ValueError
    try:
        got = value(ast.parse(expr.strip(), mode="eval").body)
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError):
        return None
    return f"{got:,.4f}".rstrip("0").rstrip(".") if isinstance(got, float) else f"{got:,}"


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip(" .!?,")
    return re.sub(r"^(?:(?:hey|so|ok|okay|and|please|can you tell me|do you know|tell me)[\s,]+)+(?=\w)", "", text)


def agenda(org, person: str, day: date) -> str:
    """One day for one person: what they asked for and what waits for them. It never suggests a session."""
    now = datetime.now(IST)
    today, can = now.date(), org.access.can
    name = "Today" if day == today else "Tomorrow" if day == today + timedelta(days=1) else f"{day:%a %d %b}"
    lines = []
    for a in sorted(org.dispatcher.activities, key=lambda a: a.on):
        if a.on == day and a.status.value in ("expected", "postponed"):
            lines.append(f"- Session: {a.description[:90]}")
    if org.outreach is not None and can(person, "leads.handle"):
        for ld in org.outreach.leads.values():
            at = datetime.fromisoformat(ld.meeting_at).astimezone(IST) if ld.meeting_at else None
            if at is not None and at.date() == day:
                lines.append(f"- {at:%H:%M} Call with {ld.org}")
    for r in org.reminders_of(person):
        at = datetime.fromisoformat(r["at"]).astimezone(IST)
        if at.date() == day:
            lines.append(f"- {at:%H:%M} {r['what']}")
    if org.opportunities is not None and can(person, "opportunities.view"):
        for o in org.opportunities.items.values():
            if o.deadline and day <= o.deadline <= day + timedelta(days=3) and o.status.value in (
                    "suggested", "preparing", "with_person"):
                lines.append(f"- {o.name} closes {'that day' if o.deadline == day else f'{o.deadline:%a %d %b}'}")
    out = [f"{name}, {day:%a %d %b}:"] + (lines or ["- nothing with a date on it"])
    if day == today:
        todos = org.todos_of(person)
        if todos:
            out.append("On your list: " + "; ".join(t["what"] for t in todos[:6]) + ".")
        waiting = [r for r in org.desk.pending() if can(person, r.needs)]
        jobs = org.handoffs.for_person(person) if org.handoffs is not None else []
        if waiting or jobs:
            out.append(f"Waiting for you: {len(waiting)} approval(s) and {len(jobs)} job(s). Shall I bring them up?")
            org.dispatcher.expect(person, "show_waiting")
    return "\n".join(out)


def _reached(org, who: str, text: str) -> str:
    counts = [f for f in org.facts.all() if f.kind == "participant_count" and f.status is Status.VERIFIED
              and org.facts.is_current(f.id)]
    days = {f"activity:{a.id}": a.on for a in org.dispatcher.activities}
    today, span = datetime.now(IST).date(), ""
    if re.search(r"\bthis year\b", text):
        first, span = today.replace(month=1, day=1), " this year"
    elif re.search(r"\bthis month\b", text):
        first, span = today.replace(day=1), " this month"
    elif re.search(r"\b(?:this|last|past) week\b", text):
        first, span = today - timedelta(days=7), " in the last 7 days"
    else:
        first = None
    held = [(f, days.get(f.subject) or f.recorded_at.astimezone(IST).date()) for f in counts]
    held = [(f, on) for f, on in held if first is None or on >= first]
    if not held:
        return f"No confirmed sessions{span} in my records yet."
    total = sum(int(f.value) for f, _ in held)
    loose = sum(1 for f in org.facts.all() if f.kind == "participant_count" and f.status is Status.ASSERTED
                and org.facts.is_current(f.id))
    held_words = f"{len(held)} session{'' if len(held) == 1 else 's'}"
    first_part = (held_words if who.startswith(("session", "workshop")) else f"{total:,} students")
    second = f"{total:,} students" if who.startswith(("session", "workshop")) else held_words
    return (f"{first_part}{span}, over {second}, counting only what you confirmed to me."
            + (f" Not counted: {loose} you haven't confirmed yet." if loose else "")
            + " Someone who came twice is counted twice.")


def _leads(org, person: str, text: str) -> str | None:
    if org.outreach is None or not (org.access.can(person, "leads.view") or org.access.can(person, "outreach.view")):
        return None
    leads = list(org.outreach.leads.values())
    if re.search(r"\b(hot|promising|warm)\b", text):
        leads = org.outreach.promising_leads()
    if not leads:
        return "No leads yet. Add one with 'lead: Org | email | kind | why they fit | name', or ask me to find some."
    order = {s: i for i, s in enumerate(("replied", "with_human", "meeting", "contacted", "queued", "found", "won"))}
    leads.sort(key=lambda ld: (order.get(ld.stage.value, 9), ld.org.lower()))
    rows = [f"- {ld.org} ({ld.kind}): {ld.stage.value.replace('_', ' ')}" + (f", next "
    rf"{ld.next_on:%d %b}" if ld.next_on else "")
            for ld in leads[:15]]
    return f"{len(leads)} lead(s):\n" + "\n".join(rows) + (f"\n...and {len(leads) - 15} more on the "
    r"dashboard." if len(leads) > 15 else "")


def _replies(org, person: str) -> str | None:
    if org.outreach is None or not (org.access.can(person, "leads.view") or org.access.can(person, "outreach.view")):
        return None
    if not org.outreach.imap.configured:
        return "I can't tell: no email account is connected, so I can't see replies."
    since = (datetime.now(IST).date() - timedelta(days=7)).isoformat()
    got = [(t["on"], ld, t) for ld in org.outreach.leads.values() for t in ld.touches
           if t["kind"] == "reply" and t["on"] >= since]
    if not got:
        return "No replies from leads in the last 7 days."
    got.sort(key=lambda x: x[0], reverse=True)
    return f"{len(got)} repl{'y' if len(got) == 1 else 'ies'} in the last 7 days:\n" + "\n".join(
        f"- {ld.org} ({(t.get('sorted') or 'not sorted').replace('_', ' ')}, {on[8:]}/{on[5:7]}): "
        + " ".join(str(t.get("note", "")).split())[:110] for on, ld, t in got[:8])


def _news(org, person: str) -> str | None:
    if not org.access.can(person, "decisions.founder"):
        return None
    data = org.brief_data(person, datetime.now(timezone.utc))
    lines = [f"- {x}" for x in (data.published + data.moved)[:8]] or ["- nothing new in the last day"]
    lines += [f"- coming up: {x}" for x in data.deadlines[:4]]
    if data.worry:
        lines.append(f"- {data.worry}")
    if data.decisions:
        org.dispatcher.expect(person, "show_waiting")
        lines.append(f"{len(data.decisions)} approval(s) waiting. Shall I bring them up?")
    return "Since yesterday:\n" + "\n".join(lines)


def _sessions(org) -> str:
    today = datetime.now(IST).date()
    ahead = sorted((a for a in org.dispatcher.activities
                    if a.on >= today and a.status.value in ("expected", "postponed")),
                   key=lambda a: a.on)
    return ("Sessions you've told me about:\n" + "\n".join(f"- {a.on:%a %d %b}: "
    rf"{a.description[:90]}" for a in ahead[:10])
            if ahead else "None that you've told me about. Say 'workshop at X on 5/1' and I'll note it.")


def answer(org, person: str, text: str) -> str | None:
    """The answer from the records, or None when this isn't one of these questions (the AI may know then)."""
    low, now = _clean(text), datetime.now(IST)
    who = org.address(person)
    if not low or len(low) > 140:
        return None
    if CLOCK.fullmatch(low):
        return f"It's {now:%I:%M %p} in India, {who}.".replace(" 0", " ")
    if DATE.fullmatch(low):
        return f"{now:%A, %d %B %Y}."
    if NAME.fullmatch(low):
        return (f"I'm {org.settings.pa_name}, {org.settings.org_name}'s assistant. I keep your records, drafts and "
                "reminders, run the departments, and ask you before anything goes out. 'help' lists what I can do.")
    if MOOD.fullmatch(low):
        n = len([r for r in org.desk.pending() if org.access.can(person, r.needs)])
        return f"All well here, {who}." + (f" {n} approval(s) are waiting for you when you're ready." if n else
                                           " Nothing needs you right now.")
    if AGENDA.fullmatch(low):
        ahead = 1 if re.search(r"\b(tomorrow|kal)\b", low) else 0
        if "this week" in low:
            days = [agenda(org, person, now.date() + timedelta(days=i)) for i in range(7)]
            return "\n".join(d for d in days if "nothing with a "
            r"date" not in d) or "Nothing with a date on it this week."
        return agenda(org, person, now.date() + timedelta(days=ahead))
    if REACHED.fullmatch(low) and re.search(r"\b(we|have|reached|taught|total|so far|this|did|number)\b", low):
        return _reached(org, REACHED.fullmatch(low).group("who"), low)
    if low not in ("session", "sessions", "event", "events") and SESSIONS.fullmatch(low):
        return _sessions(org)
    if LEADS.fullmatch(low):
        return _leads(org, person, low)
    if REPLIES.fullmatch(low):
        return _replies(org, person)
    if TEAM.fullmatch(low) and org.access.can(person, "people.view"):
        from app.wiring_team import _role_of
        people = sorted(set(org.dispatcher.team.values()))
        return "On the team: " + ", ".join(f"{p} ({org.team_roles.get(p, _role_of(org, p))})" for p in people) + "."
    if AWAY.fullmatch(low):
        mine = org.away.get(person)
        back = mine.get("back_on") if mine else None
        return ("Yes, away mode is on" + (f" until {date.fromisoformat(back):%a %d %b}" if back else "") + ". Say "
        "\"I'm back\" to end it."
                if mine else "No, away mode is off.")
    if NEWS.fullmatch(low):
        return _news(org, person)
    if CANT_LOOK.fullmatch(low) and re.match(r"(?:what|how|is|will|aaj|kal|tell|check)\b", low):
        return ("I can't look that up: I have no live source for it, and I'd rather not guess. I can check the "
                "weather, the air, headlines, exchange rates and Wikipedia.")
    m = SUM.fullmatch(low)
    if m:
        got = calculate(m.group("sum"))
        return f"{got}." if got else None
    return None
