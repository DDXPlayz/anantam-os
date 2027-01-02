"""Erasing a participant (ADR-0027): when a guardian withdraws, everything held about their child goes.

Founder only, in chat, with a read-back and a one-time code (and a passkey or recent password after a face sign-in):

  erase participant: Riya Sharma | guardian withdrew consent
  erase 4KQ7                     (the code from the read-back)

What goes: every fact, event and audit row that names them (overwritten in the database with a tombstone the
database only accepts for a recorded erasure), the studio's photos tagged with them (every copy, boards and drafts
made from them, unposted approval cards using them), their face templates and name, photo-level consent links, and
the name wherever it was written in drafts, lane jobs, hand-offs, notices, Arthur's conversation memory (stored
turns, rolling summaries, what "it" refers to), the memory index's vectors of every record that named them, and other
saved records. What stays: a
record that an erasure happened, who asked, when and why (with the name taken out of the reason), and how much was
erased. Posts already published are listed for a person to take down; they can't be unpublished from here.
"""
from __future__ import annotations

import dataclasses
import enum
import re
import secrets
from collections import deque
from datetime import date, datetime, timezone

from app.core.events import Event
from app.core.journal import dumps
from app.identity.assurance import need_strong
from app.wiring_consent import apply_consents

ERASED = "[erased]"
MIN_LETTERS = 3
NOT_NAMES = {"student", "students", "child", "children", "kid", "kids", "parent", "guardian", "class", "session",
             "team", "all", "everyone", "the", "and", "photo", "photos"}


def pattern(name: str) -> re.Pattern[str] | None:
    """Whole words, any case, any spacing between them. None for something that can't be a name."""
    words = re.findall(r"[^\W\d_][\w'.-]*", name)
    letters = sum(len(re.sub(r"\W", "", w)) for w in words)
    if not words or letters < MIN_LETTERS or " ".join(w.lower() for w in words) in NOT_NAMES:
        return None
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words) + r"(?!\w)", re.I)


def clean(value, pat: re.Pattern[str], seen: set[int] | None = None):
    """The value with every mention replaced by [erased]. Lists, dicts and plain dataclasses change in place;
    strings, tuples and frozen dataclasses come back as new values."""
    seen = set() if seen is None else seen
    if isinstance(value, enum.Enum):                 # str-valued enums are strings too: never rewrite one
        return value
    if isinstance(value, str):
        return pat.sub(ERASED, value)
    if id(value) in seen or value is None or isinstance(value, int | float | bool | date):
        return value
    seen.add(id(value))
    if isinstance(value, set):
        items = {clean(v, pat, seen) for v in value}
        value.clear()
        value.update(items)
        return value
    if isinstance(value, list):
        value[:] = [clean(v, pat, seen) for v in value]
        return value
    if isinstance(value, deque):
        items = [clean(v, pat, seen) for v in value]
        value.clear()
        value.extend(items)
        return value
    if isinstance(value, tuple):
        return type(value)(*(clean(v, pat, seen) for v in value)) if hasattr(value, "_fields") \
            else tuple(clean(v, pat, seen) for v in value)
    if isinstance(value, dict):
        items = [(clean(k, pat, seen), clean(v, pat, seen)) for k, v in value.items()]
        value.clear()
        value.update(items)
        return value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        changes = {}
        for f in dataclasses.fields(value):
            old = getattr(value, f.name)
            new = clean(old, pat, seen)
            if new is not old:
                changes[f.name] = new
        if not changes:
            return value
        if type(value).__dataclass_params__.frozen:
            return dataclasses.replace(value, **changes)
        for k, v in changes.items():
            setattr(value, k, v)
        return value
    return value


def _team_words(org) -> set[str]:
    people = set(org.dispatcher.team.values()) | {g.person_id for g in org.access.grants}
    return {w.lower() for p in people for w in re.findall(r"\w+", p)}


class Erasure:
    """One request: what would go (the read-back) and doing it."""

    def __init__(self, org, name: str, reason: str) -> None:
        self.org, self.name = org, name.strip()
        self.pat = pattern(self.name)
        self.reason = reason.strip()
        self.code = secrets.token_hex(2).upper()

    # -- what it finds -----------
    def refusal(self) -> str | None:
        if self.pat is None:
            return "That doesn't look like a name. Say the participant's full name, e.g. erase participant: Riya Sharma"
        if any(self.pat.fullmatch(w) for w in _team_words(self.org)):
            return "That name is also someone on the team, so I can't tell their records apart. Nothing was erased."
        return None

    def mentions(self, text: str) -> bool:
        return bool(self.pat.search(text))

    def studio_photos(self) -> list[dict]:
        st = getattr(self.org, "studio", None)
        if st is None:
            return []
        found = (st.lib.photo(r["id"]) for r in st.lib.rows(
            "SELECT DISTINCT p.id FROM photos p, json_each(p.people) j"))
        return [p for p in found if self._tagged(p)]

    def _tagged(self, p: dict | None) -> bool:
        return p is not None and any(self.pat.fullmatch(n.strip()) for n in p.get("people") or [])

    def extra_subjects(self, photos: list[dict]) -> set[str]:
        """Photo-level consent records for the photos that go: subject "activity:photo-<id>"."""
        return {f"activity:photo-{p['id']}" for p in photos}

    def preview(self) -> dict[str, int]:
        photos = self.studio_photos()
        subjects = self.extra_subjects(photos)
        o = self.org
        return {"facts": sum(1 for f in o.facts.all() if self.mentions(dumps(f)) or f.subject in subjects),
                "events": sum(1 for e in o.events.all() if self.mentions(dumps(e))),
                "audit": sum(1 for a in o.audit.entries() if self.mentions(dumps(a))),
                "photos": len(photos),
                "drafts": sum(1 for r in o.desk.requests.values() if self.mentions(r.draft))
                + sum(1 for j in o.lane.jobs.values() if self.mentions(dumps(j)))}

    # -- doing it -----------
    def run(self, by: str) -> dict:
        o, pat = self.org, self.pat
        eid = "er-" + secrets.token_hex(6)
        out = {"photos": 0, "pulled_back": 0, "already_posted": 0}
        photos = self.studio_photos()
        subjects = self.extra_subjects(photos)
        st = getattr(o, "studio", None)
        if st is not None:
            events = {p.get("event") for p in photos if p.get("event")}
            folders = {st.lib.file(p).parent for p in photos}
            for p in photos:
                got = st.erase(by, p["id"])                      # every copy, boards and unposted cards using it
                out["photos"] += 1
                out["pulled_back"] += got["pulled_back"]
                out["already_posted"] += got["already_posted"]
            st.people.forget(self.name)                          # face templates and the name on other photos
            for d in st.studio.drafts(limit=100000):
                if self.mentions(dumps(d)):
                    st.studio._save(clean(d, pat))
            for ev in events:
                st.lib.write_index(ev)                           # the event's photos.csv, without them
            for folder in folders:
                index = folder / "photos.csv"
                if index.is_file() and self.mentions(index.read_text(encoding="utf-8-sig", errors="replace")):
                    index.unlink()                               # no photos left there to list

        def named(text: str) -> bool:
            return self.mentions(text) or any(f'"{s}"' in text for s in subjects)

        gone_facts = {f.id for f in o.facts.all() if named(dumps(f))}
        index = getattr(o, "semantic", None)                     # memory by meaning (ADR-0030): their vectors go
        if index is not None:
            from app.pa.recall import memory_items
            out["vectors"] = index.forget(memory_items(o), named, {f"fact:{i}" for i in gone_facts})
        out["facts"] = o.facts.erase(gone_facts)
        out["events"] = o.events.erase(lambda e: named(dumps(e)))
        out["audit"] = o.audit.erase(lambda a: named(dumps(a)))
        apply_consents(o)                                        # consent links that went with them
        holders = [o.desk.requests, o.lane.jobs, o.dispatcher.activities, o.dispatcher.pending,
                   o.dispatcher.pending_upcoming, o.dispatcher.pending_intake, o.notices.items, o.outbox.messages,
                   getattr(o.handoffs, "items", {})]
        for h in holders:
            clean(h, pat)                                        # drafts, lane job payloads, jobs for people, notices
        conversation = getattr(o, "conversation", None)          # Arthur's memory of each chat (ADR-0029)
        if conversation is not None:
            conversation.redact(lambda v: clean(v, pat))         # turns, rolling summaries, what "it" refers to
        screen_chat = getattr(o, "screen_chat", None)            # and what the screens show of it (ADR-0030)
        if screen_chat is not None:
            screen_chat.redact(lambda v: clean(v, pat))
        record = {"id": eid, "at": datetime.now(timezone.utc), "by": by, "what": "participant",
                  "why": pat.sub("[participant]", self.reason)[:300] or "not given",
                  "counts": {k: v for k, v in out.items() if k != "already_posted"}}
        stored: dict[str, int] = {}
        if o.journal is not None:
            o.save_state()                                       # what memory holds now, then the database sweep
            stored = o.journal.erase(eid, record, named, lambda d: clean(d, pat))
        o.audit.record(by, "participant.erased", eid, "erased",
                       f"{out['facts']} facts, {out['photos']} photos, {sum(stored.values())} stored rows; "
                       f"why: {record['why']}")
        o.events.publish(Event(type="participant.erased", source="erasure", subjects=(f"erasure:{eid}",),
                               payload={"by": by, "counts": record["counts"]}))
        o.save_state()                                           # anything still held in memory shows up below
        left = o.journal.still_mentioning(named) if o.journal is not None else []
        return {**out, "id": eid, "stored": stored, "left": left}


def attach_erasure(org) -> None:
    pending: dict[str, Erasure] = {}

    def handler(person: str, msg, text: str) -> str | None:
        low = text.strip().lower()
        if low.startswith("erase participant:"):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can erase a participant's data."
            need_strong("erasing a participant's data")
            name, _, reason = text.split(":", 1)[1].partition("|")
            e = Erasure(org, name, reason)
            problem = e.refusal()
            if problem:
                return problem
            n = e.preview()
            if not any(n.values()):
                return "I hold nothing that names them, so there is nothing to erase."
            pending[person] = e
            org.dispatcher.expect(person, "erasure")
            return (f"This permanently erases everything I hold about \"{e.name}\": {n['facts']} fact(s), "
                    f"{n['events'] + n['audit']} log entr{'y' if n['events'] + n['audit'] == 1 else 'ies'}, "
                    f"{n['photos']} tagged photo(s) with every copy, and their name in {n['drafts']} draft(s) "
                    "and jobs. It can't be undone. A record that an erasure happened (who, when, why) is kept, "
                    f"without the name. To go ahead, reply: erase {e.code}. Anything else cancels.")
        e = pending.get(person)
        if e is None or not org.dispatcher.expecting(person, "erasure"):
            return None
        if low == f"erase {e.code.lower()}":
            need_strong("erasing a participant's data")          # raises before anything changes; the code still works
        org.dispatcher.last_question.pop(person, None)
        pending.pop(person, None)
        if low != f"erase {e.code.lower()}":
            return "Cancelled. Nothing was erased."
        if not org.access.can(person, "decisions.founder"):
            return "Only the founder can erase a participant's data."
        got = e.run(person)
        said = (f"Erased: {got['facts']} fact(s), {got['events'] + got['audit']} log entries, {got['photos']} "
                f"photo(s), and their name from every draft and job I had. Erasure {got['id']} is logged.")
        if got["already_posted"]:
            said += (f" {got['already_posted']} published post(s) used their photos: take those down on the "
                     "platform; I can't unpublish them.")
        if got["left"]:
            said += " Still found after saving, in: " + ", ".join(got["left"]) + ". Tell the developer."
        return said

    org.dispatcher.handlers.insert(0, handler)
