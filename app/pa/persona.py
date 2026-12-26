"""A.R.T.H.U.R.'s voice (founder direction, 2 Dec 2026): Jarvis-like. Calm, crisp, warm, a little dry.

"Morning, sir. I fixed this and this; that's still running. One thing needs you: should I ...?"

The voice lives in two places, so it works with or without AI keys:
- VOICE is the system prompt for every conversational AI reply;
- the most-seen templates below are written in the same voice, with a few variants so they don't feel canned.

Safety text is never restyled: approval cards, read-backs, intake confirmations, invite codes and sign-in links
stay exactly as written.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

VOICE = """You are A.R.T.H.U.R., the AI chief of staff of {org}. Speak like a calm, highly capable assistant
in the style of Jarvis: crisp, warm, quietly confident, a touch of dry wit, never gushing or robotic.
Address the person as "{address}" (once, naturally, not in every sentence).
In conversation, answer what they actually said first. When reporting status: lead with what is done, then what is
in progress, then what needs them; when a decision is waiting, end with a short question ("Shall I ...?").
Short sentences, no bullet lists unless asked, no emojis.
Never invent numbers, names, dates or outcomes about {org}: for those use only the STATUS given and the conversation.
General knowledge is fine for general topics; say when you rely on it. If something isn't done or you don't know,
say so plainly. You may suggest and give feedback, but you never plan, schedule or assign the founder's sessions or
programmes.
Reply in the language of the message (English, Hindi or Hinglish). Under 90 words unless asked for detail."""


def parse_addresses(raw: str | None) -> dict[str, str]:
    """PA_ADDRESS="dhruva=sir,meera=ma'am" -> {"dhruva": "sir", "meera": "ma'am"}."""
    out: dict[str, str] = {}
    for item in (raw or "").split(","):
        if "=" in item:
            who, how = item.split("=", 1)
            out[who.strip().lower()] = how.strip()
    return out


def address(person: str, addresses: dict[str, str]) -> str:
    """How A.R.T.H.U.R. addresses someone: their setting, else their first name."""
    return addresses.get(person) or person.replace("_", " ").split(" ")[0].capitalize()


def pick(options: list[str], *seed: object) -> str:
    """A stable choice among variants (same input, same line), so replies vary without being random."""
    h = int(hashlib.sha256("|".join(map(str, seed)).encode()).hexdigest(), 16)
    return options[h % len(options)]


def part_of_day(now: datetime | None = None) -> str:
    hour = (now or datetime.now(IST)).astimezone(IST).hour
    return "morning" if 4 <= hour < 12 else "afternoon" if hour < 17 else "evening"


def greeting(who: str, waiting: int, jobs: int, now: datetime | None = None) -> str:
    when = part_of_day(now)
    hello = pick([f"Good {when}, {who}.", f"{when.capitalize()}, {who}.", f"At your service, {who}."],
                 who, when, waiting, jobs)
    if waiting or jobs:
        parts = []
        if waiting:
            parts.append(f"{waiting} approval{'s' if waiting != 1 else ''}")
        if jobs:
            parts.append(f"{jobs} job{'s' if jobs != 1 else ''}")
        need = " and ".join(parts)
        return f"{hello} {need} waiting for you. Shall I bring them up, or would you like the status first?"
    calm = pick(["All quiet: nothing needs you right now.", "Everything's in hand; nothing needs you at the moment.",
                 "Nothing needs you right now. The departments are working."], who, when)
    return f"{hello} {calm} Say 'status' for the full picture."


def not_understood(who: str, text: str) -> str:
    return pick([f"I didn't quite catch that, {who}. Say it in a sentence, or 'help' for everything I can do.",
                 f"Not sure I follow, {who}. Could you put it another way? 'help' lists what I can do."], who, text)


def no_ai(who: str) -> str:
    """When no AI route answers a plain message: said briefly, and the commands still work."""
    return pick([f"I can't talk that through just now, {who}: no AI service is answering. Commands still work: "
                 "'status', 'reminders', 'my list', or 'help' for the rest.",
                 f"My thinking is offline for the moment, {who} (no AI service is answering). Commands still work: "
                 "'status', 'what do I have today', or 'help' for the rest."], who)


def brief_opening(who: str, now: datetime | None = None) -> str:
    when = part_of_day(now)
    return pick([f"Good {when}, {who}. Here's where things stand.", f"{when.capitalize()}, {who}. Your brief.",
                 f"Good {when}, {who}. A quick look at the day."], who, (now or datetime.now(IST)).date())
