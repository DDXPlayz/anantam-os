"""Personal reminders, the person's own to-do list, and small talk.

These are the person's own requests: the PA never invents tasks or plans anyone's sessions.
  remind me to <what> [tomorrow at 5pm | in 20 minutes | friday 10am | every monday at 9]     (app/pa/when.py)
  reminders                       -> what's coming up, numbered
  cancel reminder 2, cancel the reminder about Priya, move reminder 2 to 6pm
  add <what> to my list, todo, done 1
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, time, timedelta, timezone

from app.channels.senders import Button
from app.pa.reminders import parse_new_date
from app.pa.when import next_time, understand, words_for
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))
_ASK = r"^\s*(?:(?:please|pls|can you|could you|will you|also|and)[\s,]+)*"
REMIND = re.compile(
    _ASK + r"(?:remind me\b(?: to\b| about\b| that\b)?|(?:set|make|create|add|give me)(?: me)? (?:an? |another )?"
    r"(?:reminder|alarm)\b(?: to\b| for\b| about\b| that\b)?|reminder:|(?:don'?t let me forget|"
    r"remember)(?: to\b| about\b))\s*(?P<rest>.*)$", re.I | re.S)
TIMER = re.compile(_ASK + r"(?:set|start)(?: me)? (?:a |an )?(?P<rest>.*\btimer\b.*)$", re.I)
HINDI = re.compile(r"\b(?:mujhe\s+)?yaad\s+(?:dila\w*|kara\w*)(?:\s+(?:dena|do|dijiye|na))?\b", re.I)
LIST = re.compile(r"^(?:(?:show|list|what are|what's|whats)(?: me)?\s+)?(?:all )?(?:my )?reminders$|"
                  r"^what (?:have i|did i) asked? you to remind me(?: about| of)?$", re.I)
DROP = re.compile(r"^(?:cancel|delete|remove|stop|clear|forget)\s+(?:the |my |that )?"
                  r"(?:(?P<all>all)(?: (?:of )?(?:the |my )?)? reminders|"
                  r"reminders?(?:\s+(?:number |no\.? ?|#)?(?P<n>\d{1,2})|\s+(?:about|to|for|of)\s+(?P<about>.+))?|"
                  r"(?P<before>.+?) reminder)$", re.I)
MOVE = re.compile(r"^(?:move|change|shift|push|reschedule|snooze)\s+(?:the |my )?reminder\s+(?:number |no\.? ?|#)?"
                  r"(?:(?P<n>\d{1,2})|(?:about|to|for)\s+(?P<about>.+?))\s+(?:to|for|till|until)\s+(?P<when>.+)$", re.I)
MINE = r"(?:my |the )?(?:own )?(?:to[\s-]?dos?|to[\s-]?do list|task list|list|tasks)"
TODO_ADD = (re.compile(_ASK + rf"(?:add|put)\s+(?P<what>.+?)\s+(?:to|on|in)\s+{MINE}$", re.I),
            re.compile(r"^(?:to[\s-]?do|note to self|note|my list)\s*:\s*(?P<what>.+)$", re.I))
TODO_LIST = re.compile(r"^(?:(?:show|list|open|read)(?: me)?\s+|what(?:'s| is| are)(?: on)?\s+)?(?:my |the )?"
                       r"(?:to[\s-]?dos?|to[\s-]?do[\s-]lists?|task list|(?<=my )list)$", re.I)
TODO_DONE = re.compile(r"^(?:done|did|finished|tick(?: off)?|cross off|remove|delete)\s+(?:number |no\.? ?|#)?"
                       r"(?P<n>\d{1,2})(?: (?:from|off|on) .*)?$|^(?:mark|tick)\s+(?P<what>.+?)\s+(?:as )?"
                       r"(?:done|off|finished|complete)$", re.I)
THANKS = re.compile(r"^\s*(thanks|thank you|thx|ty|shukriya|dhanyavaad)\b[\s!.]*\w{0,10}[\s!.]*$", re.I)
ACK = re.compile(r"^\s*(ok|okay|okk+|cool|great|nice|perfect|got it|theek hai|thik hai|accha|achha)"
                 r"(?:[\s,]+(?:ok|cool|great|nice|thanks|thank you|good|perfect|then|got it))?[\s!.]*$", re.I)
ASK_WHEN = "When should I remind you? For example \"tomorrow at 5pm\", \"in 20 minutes\" or \"every monday at 9\"."


def parse_reminder(text: str, now: datetime) -> tuple[str, datetime] | None:
    """(what, when) of a reminder that comes once or first."""
    m = REMIND.match(text)
    got = understand(m.group("rest"), now) if m else None
    return ((got.what or m.group("rest").strip()), got.at) if got else None


def _overlap(want: str, text: str) -> int:
    skip = {"the", "to", "about", "a", "my", "for", "of", "at", "on"}
    return len((set(re.findall(r"\w+", want.lower())) - skip) & set(re.findall(r"\w+", text.lower())))


def attach_personal(org) -> None:
    items: dict[str, dict] = {}                 # id -> {"person", "what", "at", "done"}
    if org.journal is not None:
        for d in org.journal.records("personal_reminder"):
            items[d["id"]] = d
    org.savers.append(lambda journal: [journal.put_record("personal_reminder", i, r) for i, r in items.items()])
    org.personal_reminders = items

    todos: dict[str, dict] = {}                 # id -> {"person", "what", "done", "at"}
    if org.journal is not None:
        for d in org.journal.records("todo"):
            todos[d["id"]] = d
    org.savers.append(lambda journal: [journal.put_record("todo", i, t) for i, t in todos.items()])
    org.todos = todos
    asked: dict[str, str] = {}                  # person -> what to remind them of, once they say when

    def due(now: datetime) -> int:
        n = 0
        for rid, r in items.items():
            at = datetime.fromisoformat(r["at"])
            if r["done"] or at > now:
                continue
            late = now - at > timedelta(minutes=30)
            text = f"Reminder: {r['what']}" + (f" (it was due {at.astimezone(IST):%a %d %b, %H:%M}; I was off then)"
                                               if late else "")
            if r.get("every"):                                    # once for all it missed, then on to the next one
                r["at"] = next_time(r["every"], now, at.astimezone(IST).time()).isoformat()
                buttons = [Button(f"rstop:{rid}", "Stop repeating")]
            else:
                r["done"] = True
                buttons = [Button(f"rsnooze:{rid}", "In 1 hour"), Button(f"rdone:{rid}", "Done")]
            org.message(r["person"], text, buttons)
            n += 1
        if n:
            org.save_state()
            org.deliver()
        return n

    org.send_personal_reminders = due
    org.scheduler.add(Job("personal_reminders", time(0, 0), due, every=timedelta(seconds=50)))   # each minute's tick

    def did(person: str, words: str, store: str, before: dict[str, dict | None]) -> None:
        rows = items if store == "reminder" else todos
        org.undo.did(person, "rows", words, store=store, before=before, after={i: dict(rows[i]) for i in before})

    def reminders_of(person: str) -> list[dict]:
        return sorted((r for r in items.values() if r["person"] == person and not r["done"]), key=lambda r: r["at"])

    def todos_of(person: str) -> list[dict]:
        return sorted((t for t in todos.values() if t["person"] == person and not t["done"]), key=lambda t: t["at"])

    org.reminders_of, org.todos_of = reminders_of, todos_of

    def line(r: dict) -> str:
        return f"{words_for(r.get('every', ''), datetime.fromisoformat(r['at']))}: {r['what']}"

    def pick(mine: list[dict], n: str | None, about: str | None) -> dict | str:
        """One reminder by its number or its words, or what to say when that isn't clear."""
        if n:
            return mine[int(n) - 1] if 1 <= int(n) <= len(mine) else "I don't have that number. Say 'reminders'."
        scored = [(r, _overlap(about or "", r["what"])) for r in mine]
        best = max((x for _, x in scored), default=0)
        hits = [r for r, x in scored if x == best] if about else mine
        if about and not best:
            return "I have no reminder about that. Say 'reminders' for the list."
        if len(hits) == 1:
            return hits[0]
        if not hits:
            return "No reminders set."
        return "Which one? " + "; ".join(f"{mine.index(r) + 1}. {r['what'][:60]}" for r in hits[:6])

    def add_reminder(person: str, text: str) -> str:
        got = understand(text, datetime.now(timezone.utc))
        if got is None:
            asked[person] = text.strip(" .,")
            org.dispatcher.expect(person, "reminder_when")
            return ASK_WHEN
        what = got.what or "time's up"
        rid = secrets.token_hex(4)
        items[rid] = {"id": rid, "person": person, "what": what[:200], "at": got.at.isoformat(), "done": False,
                      "every": got.every}
        did(person, f"reminder set: {what[:100]}", "reminder", {rid: None})
        org.save_state()
        return f"I'll remind you {words_for(got.every, got.at)}: {what[:200]}"

    def reminder_words(person: str, text: str, clean: str) -> str | None:
        if LIST.match(clean):
            mine = reminders_of(person)
            if not mine:
                return "No reminders set. Say 'remind me to ... tomorrow at 5pm'."
            return ("\n".join(f"{i}. {line(r)}" for i, r in enumerate(mine[:20], 1))
                    + "\n\n'cancel reminder 1' drops one.")
        m = DROP.match(clean)
        if m:
            mine = reminders_of(person)
            if m.group("all"):
                before = {r["id"]: dict(r) for r in mine}
                for r in mine:
                    r["done"] = True
                if mine:
                    did(person, f"{len(mine)} reminder(s) cancelled", "reminder", before)
                org.save_state()
                return f"Cancelled {len(mine)} reminder(s): " + "; ".join(r["what"][:50] for r in mine[:10]) if mine \
                    else "No reminders set."
            r = pick(mine, m.group("n"), m.group("about") or m.group("before"))
            if isinstance(r, str):
                return r
            before = {r["id"]: dict(r)}
            r["done"] = True
            did(person, f"reminder cancelled: {r['what'][:100]}", "reminder", before)
            org.save_state()
            return f"Cancelled: {line(r)}"
        m = MOVE.match(clean)
        if m:
            r = pick(reminders_of(person), m.group("n"), m.group("about"))
            if isinstance(r, str):
                return r
            now = datetime.now(timezone.utc)
            old = datetime.fromisoformat(r["at"]).astimezone(IST)
            got = understand(m.group("when"), now)
            if got is None:
                return ASK_WHEN
            if not re.search(r"\d\s*(am|pm|baje)|:\d\d|\bat\b|hour|min|morning|noon|evening|"
            r"night", m.group("when"), re.I):
                got.at = datetime.combine(got.at.astimezone(IST).date(), old.time(), IST).astimezone(timezone.utc)
            before = {r["id"]: dict(r)}
            r["at"], r["every"] = got.at.isoformat(), got.every or r.get("every", "")
            did(person, f"reminder moved: {r['what'][:100]}", "reminder", before)
            org.save_state()
            return f"Moved: {line(r)}"
        m = REMIND.match(text) or TIMER.match(text)
        if m:
            rest = m.group("rest")
            if re.search(r"\btimer\b", rest, re.I) and TIMER.match(text):
                rest = "in " + re.sub(r"\b(?:timer|for|of|an?)\b|-", " ", rest, flags=re.I).strip()
            return add_reminder(person, rest) if rest.strip() else "What should I remind you about, and when?"
        if HINDI.search(text):
            rest = re.sub(r"\s+(?:ki|ke liye|ka|ko)\s*$", "", HINDI.sub(" ", text).strip(" .,"), flags=re.I)
            return add_reminder(person, rest) if rest.strip() else "What should I remind you about, and when?"
        return None

    def todo_words(person: str, text: str, clean: str) -> str | None:
        mine = todos_of(person)
        if TODO_LIST.match(clean):
            return ("Your list:\n" + "\n".join(f"{i}. {t['what']}" for i, t in enumerate(mine, 1))
                    + "\n\n'done 1' ticks one off.") if mine else "Your list is empty. Say 'add ... to my list'."
        for pattern in TODO_ADD:
            m = pattern.match(clean)
            if m:
                same = next((t for t in mine if t["what"].lower() == m.group("what").strip()[:300].lower()), None)
                if same:
                    return f"That's already on your list: {same['what']}."
                tid = secrets.token_hex(4)
                todos[tid] = {"id": tid, "person": person, "what": m.group("what").strip()[:300], "done": False,
                              "at": datetime.now(timezone.utc).isoformat()}
                did(person, f"added to your list: {todos[tid]['what'][:100]}", "todo", {tid: None})
                org.save_state()
                return f"Added to your list: {todos[tid]['what']} ({len(mine) + 1} on it)."
        m = TODO_DONE.match(clean)
        if m and mine:
            if m.group("n"):
                n = int(m.group("n"))
                hit = mine[n - 1] if 1 <= n <= len(mine) else None
            else:
                hit = max(mine, key=lambda t: _overlap(m.group("what"), t["what"]))
                hit = hit if _overlap(m.group("what"), hit["what"]) else None
            if hit is None:
                return "I don't see that on your list. Say 'to-do list'." if m.group("n") else None
            before = {hit["id"]: dict(hit)}
            hit["done"] = True
            did(person, f"ticked off: {hit['what'][:100]}", "todo", before)
            org.save_state()
            return f"Ticked off: {hit['what']}. " + (f"{len(mine) - 1} left." if len(mine) > 1 else "That's the lot.")
        return None

    def handler(person: str, msg, text: str) -> str | None:
        b = msg.button_reply or ""
        if b.startswith(("rsnooze:", "rdone:", "rstop:")):
            verb, _, rid = b.partition(":")
            r = items.get(rid)
            if r is None or r["person"] != person:
                return "That reminder is gone."
            if verb == "rdone":
                return "Done. Nice."
            before = {rid: dict(r)}
            if verb == "rstop":
                r["done"] = True
                did(person, f"repeating reminder stopped: {r['what'][:100]}", "reminder", before)
                org.save_state()
                return f"Stopped: {r['what']}"
            r["at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            r["done"] = False
            did(person, f"reminder put off an hour: {r['what'][:100]}", "reminder", before)
            org.save_state()
            return "Okay, I'll remind you again in an hour."
        if b:
            return None
        if person in asked and org.dispatcher.expecting(person, "reminder_when", hours=1):
            what = asked.pop(person)
            org.dispatcher.last_question.pop(person, None)
            if len(text) < 60 and not REMIND.match(text) and understand(text, datetime.now(timezone.utc)) is not None:
                return add_reminder(person, f"{text}, {what}")
        if THANKS.match(text):
            return "You're welcome!"
        if ACK.match(text) and not org.dispatcher.last_question.get(person):
            return "Great."
        clean = re.sub(r"\s+", " ", text).strip(" .!?/")
        reply = reminder_words(person, text, clean)
        return reply if reply is not None else todo_words(person, text, clean)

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
