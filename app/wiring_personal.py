"""Personal reminders the person asks for ("remind me to call Priya tomorrow at 5pm"), and small talk.

These are the person's own requests: the PA never invents tasks or plans anyone's sessions.
  remind me to <what> [today|tomorrow|kal|on 5/12|on friday] [at 5pm|at 17:30]
  reminders                       -> what's coming up
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, time, timedelta, timezone

from app.channels.senders import Button
from app.pa.reminders import parse_new_date
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))
REMIND = re.compile(r"^\s*remind me( to| about)?\s+(?P<rest>.+)$", re.I)
AT = re.compile(r"\b(at\s+)?(?P<h>\d{1,2})(:(?P<m>\d{2}))?\s*(?P<ap>am|pm|baje)?\b", re.I)
THANKS = re.compile(r"^\s*(thanks|thank you|thx|ty|shukriya|dhanyavaad)\b[\s!.]*\w{0,10}[\s!.]*$", re.I)
ACK = re.compile(r"^\s*(ok|okay|okk+|cool|great|nice|perfect|got it|theek hai|thik hai|accha|achha)[\s!.]*$", re.I)
DAY_WORDS = (r"\b(today|tomorrow|kal|tonight|on \d{1,2}[/-]\d{1,2}([/-]\d{2,4})?|"
             r"on (mon|tues|wednes|thurs|fri|satur|sun)day)\b")


def parse_reminder(text: str, now: datetime) -> tuple[str, datetime] | None:
    m = REMIND.match(text)
    if not m:
        return None
    rest = m.group("rest").strip()
    local = now.astimezone(IST)
    low = rest.lower()
    day = parse_new_date(low, local.date()) if re.search(DAY_WORDS, low) else None
    if day is None and re.search(r"\b(today|tonight)\b", low):
        day = local.date()
    at = None
    for t in AT.finditer(low):
        if t.group(1) or t.group("ap") or t.group("m"):          # "at 5", "5pm", "17:30" - not a date
            h, mm = int(t.group("h")), int(t.group("m") or 0)
            ap = (t.group("ap") or "").lower()
            if ap == "pm" and h < 12:
                h += 12
            if ap == "am" and h == 12:
                h = 0
            if ap == "baje" and h < 8:
                h += 12                                          # "5 baje" usually means 5 pm
            if 0 <= h < 24 and 0 <= mm < 60:
                at = time(h, mm)
    day = day or local.date()
    when = datetime.combine(day, at or time(9, 0), IST)
    if when <= local:
        when += timedelta(days=1) if at is not None and day == local.date() else timedelta(0)
    if when <= local:
        return None
    what = re.sub(DAY_WORDS, "", rest, flags=re.I)
    what = AT.sub(lambda t: "" if (t.group(1) or t.group("ap") or t.group("m")) else t.group(0), what)
    what = re.sub(r"\s+", " ", what).strip(" ,.")
    return (what or rest), when.astimezone(timezone.utc)


def attach_personal(org) -> None:
    items: dict[str, dict] = {}                 # id -> {"person", "what", "at", "done"}
    if org.journal is not None:
        for d in org.journal.records("personal_reminder"):
            items[d["id"]] = d
    org.savers.append(lambda journal: [journal.put_record("personal_reminder", i, r) for i, r in items.items()])
    org.personal_reminders = items

    def due(now: datetime) -> int:
        n = 0
        for rid, r in items.items():
            if not r["done"] and datetime.fromisoformat(r["at"]) <= now:
                r["done"] = True
                org.message(r["person"], f"Reminder: {r['what']}",
                            [Button(f"rsnooze:{rid}", "In 1 hour"), Button(f"rdone:{rid}", "Done")])
                n += 1
        if n:
            org.save_state()
            org.deliver()
        return n

    org.send_personal_reminders = due
    org.scheduler.add(Job("personal_reminders", time(0, 0), due, every=timedelta(minutes=5)))

    def handler(person: str, msg, text: str) -> str | None:
        b = msg.button_reply or ""
        if b.startswith(("rsnooze:", "rdone:")):
            verb, _, rid = b.partition(":")
            r = items.get(rid)
            if r is None or r["person"] != person:
                return "That reminder is gone."
            if verb == "rdone":
                return "Done. Nice."
            r["at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            r["done"] = False
            org.save_state()
            return "Okay, I'll remind you again in an hour."
        if THANKS.match(text):
            return "You're welcome!"
        if ACK.match(text) and not org.dispatcher.last_question.get(person):
            return "Great."
        low = text.lower().strip()
        if low in ("reminders", "my reminders", "/reminders"):
            mine = sorted((r for r in items.values() if r["person"] == person and not r["done"]),
                          key=lambda r: r["at"])
            if not mine:
                return "No reminders set. Say 'remind me to ... tomorrow at 5pm'."
            return "\n".join(f"- {datetime.fromisoformat(r['at']).astimezone(IST):%a %d %b %H:%M}: {r['what']}"
                             for r in mine[:10])
        parsed = parse_reminder(text, datetime.now(timezone.utc))
        if parsed is None:
            if REMIND.match(text):
                return "When should I remind you? For example: 'remind me to call Priya tomorrow at 5pm'."
            return None
        what, when = parsed
        rid = secrets.token_hex(4)
        items[rid] = {"id": rid, "person": person, "what": what[:200], "at": when.isoformat(), "done": False}
        org.save_state()
        return f"I'll remind you {when.astimezone(IST):%a %d %b at %H:%M}: {what[:200]}"

    org.dispatcher.handlers.append(handler)

    # A promise to someone outside with a date gets a reminder the day before (09:00), so it isn't missed.
    def on_commitment(e) -> None:
        try:
            f = org.facts.get(e.payload.get("fact"))
        except KeyError:
            return
        person = f.writer
        local = datetime.now(IST)
        day = parse_new_date(str(f.value).lower(), local.date())
        if day is None or day <= local.date():
            return
        when = datetime.combine(day - timedelta(days=1), time(9, 0), IST)
        if when <= local:
            when = local + timedelta(minutes=5)
        rid = secrets.token_hex(4)
        items[rid] = {"id": rid, "person": person, "what": f"Commitment due {day:%a %d %b}: {str(f.value)[:160]}",
                      "at": when.astimezone(timezone.utc).isoformat(), "done": False}
        org.save_state()

    org.events.subscribe("commitment.recorded", on_commitment)
