"""The track record: past work, loaded from a private file into the fact ledger, for PR, outreach and pitches.

The file (TRACK_RECORD_PATH, never in this public repository) lists facts in the ledger's shape, plus "use":
  quote    may appear in posts, stories, pitches and applications once the founder confirms it
  record   Arthur may tell the team, but no public text gets it (past sponsors, paid adverts, ...)
  hold     not loaded: disputed, confidential, or still to be checked ("hold_reason" says why)
Without "use": public facts are quotable and internal ones are record. Disputed, confidential and participant facts
are always held, whatever "use" says.

A file can't verify anything. Facts enter as "sourced" and stay out of every department until the founder has seen
the list and confirmed it. Kinds are stored with a "past_" prefix, so an old attendance count is never added to the
sessions the founder reports now.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.core.facts import ClaimLevel, Fact, FactStore, Sensitivity, Status

SUBJECT = "history:"
KIND = "past_"
WRITER = "import:track-record"
MARK = "TRACK RECORD"
HELD_LEVELS = {"confidential", "participant"}
NUMBER = re.compile(r"(?<![#\w])\d[\d,]*")
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# Words too common to show that a sentence is about one particular past activity.
COMMON = set(re.findall(r"\w+", """
about after along also another anantam around attended been both building built children community count each
event events five four from fund given grade grades have held into joined kits last made many members more
most only other ours over part participants past people place programme programmes project projects raised
reached school schools season session sessions seven some student students submitted supporters team teams
than that their them then these they this three took through today total under with work worked world year
years young youth
"""))
WORDS = {"participant_count": "took part", "kits_given": "kits given", "projects_submitted": "projects made",
         "sponsor_tier": "sponsor level", "best_track_time": "best test time"}


class TrackRecordError(Exception):
    """The file can't be used; the message says why and never contains its contents."""


@dataclass
class Loaded:
    added: int = 0
    removed: int = 0
    held: list[str] = field(default_factory=list)       # "subject, kind: reason"


@dataclass
class Group:
    number: int
    key: str
    title: str
    items: list[tuple[str, Fact]]                        # ("a", fact), ...


def _numbers(text: str) -> set[int]:
    return {int(n.replace(",", "")) for n in NUMBER.findall(text)}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z-]{3,}", text.lower()) if w not in COMMON}


def held_reason(raw: dict) -> str | None:
    if str(raw.get("status", "sourced")).lower() in ("disputed", "retracted", "superseded"):
        return "disputed"
    if str(raw.get("sensitivity", "internal")).lower() in HELD_LEVELS:
        return str(raw["sensitivity"]).lower()
    if raw.get("use") == "hold":
        return str(raw.get("hold_reason") or "to be checked")
    return None


def read(path: str | Path) -> tuple[list[Fact], list[str]]:
    """The file's usable facts (status "sourced") and what was held back. Raises TrackRecordError."""
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))["facts"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise TrackRecordError(f"the track record file couldn't be read ({type(exc).__name__})") from exc
    facts, held = [], []
    for i, raw in enumerate(rows if isinstance(rows, list) else [], 1):
        try:
            subject, kind, value = str(raw["subject"]), str(raw["kind"]), raw["value"]
            if not subject.startswith(SUBJECT) or raw.get("use") not in (None, "quote", "record", "hold"):
                raise ValueError
            why = held_reason(raw)
            if why is not None:
                held.append(f"{subject}, {kind}: {why}")
                continue
            quote = raw["use"] == "quote" if raw.get("use") else raw.get("sensitivity") == "public"
            level = raw.get("claim_level")
            facts.append(Fact(subject=subject, kind=KIND + kind, value=value, source=str(raw["source"]), writer=WRITER,
                              status=Status.SOURCED, sensitivity=Sensitivity.PUBLIC if quote else Sensitivity.INTERNAL,
                              claim_level=ClaimLevel(level) if level is not None else None,
                              approximate=bool(raw.get("approximate"))))
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise TrackRecordError(f"entry {i} of the track record file isn't valid") from exc
    if not facts:
        raise TrackRecordError("the track record file has no usable facts")
    return facts, held


def _key(f: Fact) -> tuple:
    return f.subject, f.kind, str(f.value), f.sensitivity


def item_text(f: Fact) -> str:
    """One fact as a person reads it: "took part: about 80"."""
    kind = f.kind.removeprefix(KIND)
    label = WORDS.get(kind, kind.replace("_", " "))
    value = str(f.value)
    if f.approximate and not value.lower().startswith("about") and "+" not in value:
        value = f"about {value}"
    if f.subject.startswith(SUBJECT + "sponsor:"):
        return f"{f.subject.split(':', 2)[2]} ({value})"
    return value if kind in ("title", "name", "description") else f"{label}: {value}"


class TrackRecord:
    def __init__(self, facts: FactStore) -> None:
        self.facts = facts
        self.held: list[str] = []

    # -- loading ---------------------------------------------------------------------------------------------
    def load(self, path: str | Path) -> Loaded:
        """Bring the ledger in line with the file. Safe to run at every start: known facts are left alone, facts
        no longer in the file are retracted, and what the founder dropped stays dropped."""
        wanted, self.held = read(path)
        out = Loaded(held=self.held)
        latest = {_key(f): f for f in self.facts.all() if f.subject.startswith(SUBJECT)}
        keys = {_key(f) for f in wanted}
        for key, f in latest.items():
            if key not in keys and f.status is not Status.RETRACTED and self.facts.is_current(f.id):
                self.facts.retract(f.id, by=WRITER)
                out.removed += 1
        for f in wanted:
            old = latest.get(_key(f))
            if old is None or (old.status is Status.RETRACTED and old.writer == WRITER):
                latest[_key(f)] = self.facts.add(f)
                out.added += 1
        return out

    # -- reading ---------------------------------------------------------------------------------------------
    def rows(self) -> list[Fact]:
        return [f for f in self.facts.all() if f.subject.startswith(SUBJECT) and self.facts.is_current(f.id)
                and f.status in (Status.SOURCED, Status.VERIFIED)]

    def waiting(self) -> list[Fact]:
        return [f for f in self.rows() if f.status is Status.SOURCED]

    def confirmed(self) -> list[Fact]:
        return [f for f in self.rows() if f.status is Status.VERIFIED]

    def quotable(self, subject: str | None = None) -> list[Fact]:
        """Confirmed by the founder and meant for public text."""
        return [f for f in self.confirmed() if f.sensitivity is Sensitivity.PUBLIC
                and (subject is None or f.subject == subject)]

    @staticmethod
    def _group_key(f: Fact) -> str:
        return SUBJECT + "sponsor" if f.subject.startswith(SUBJECT + "sponsor:") else f.subject

    def groups(self, facts: list[Fact] | None = None) -> list[Group]:
        """Numbered from everything ever loaded, so a number keeps its meaning after something is dropped."""
        show = {f.id for f in (self.rows() if facts is None else facts)}
        current = {_key(f): f for f in self.rows()}
        slots: dict[str, list[tuple]] = {}
        for f in self.facts.all():
            if f.subject.startswith(SUBJECT):
                keys = slots.setdefault(self._group_key(f), [])
                if _key(f) not in keys:
                    keys.append(_key(f))
        out = []
        for n, (key, keys) in enumerate(slots.items(), 1):
            items = [(_letter(i), current[k]) for i, k in enumerate(keys) if k in current and current[k].id in show]
            name = next((str(k[2]) for k in keys if k[1] in (KIND + "title", KIND + "name") and k in current), "")
            title = name or ("Past sponsors" if key == SUBJECT + "sponsor" else
                             key.split(":")[-1].replace("-", " ").capitalize())
            if items:
                out.append(Group(n, key, title, items))
        return out

    def lines(self, facts: list[Fact], *, lettered: bool = False) -> list[str]:
        out = []
        for g in self.groups(facts):
            parts = [(f"{letter}) " if lettered else "") + item_text(f)
                     + ("*" if lettered and f.sensitivity is not Sensitivity.PUBLIC else "")
                     for letter, f in g.items if item_text(f) != g.title]
            head = f"{g.number}. {g.title}" if lettered else f"- {g.title}"
            out.append(head + (": " + "; ".join(parts) if parts else ""))
        return out

    # -- what departments get --------------------------------------------------------------------------------
    def context(self) -> str:
        """Added to the context of stories, pitches and applications. Empty until the founder confirms."""
        facts = self.quotable()
        if not facts:
            return ""
        return (f"{MARK} (past work, confirmed by the founder). Use at most one or two lines where they help. Say "
                "it is past work, never the programme now. Copy numbers exactly and keep \"about\". Attendance shows "
                "people came, not what they learnt.\n" + "\n".join(self.lines(facts)))

    def cite(self, text: str, allowed: set[int]) -> tuple[bool, dict[str, ClaimLevel]]:
        """Is every number in the text backed? A number outside `allowed` must be a confirmed, quotable fact about
        the past activity its own sentence names. Returns the facts used, for the gate to check again later."""
        groups = [(_words(g.title + " " + " ".join(item_text(f) for _, f in g.items)), g)
                  for g in self.groups(self.quotable())]
        claims: dict[str, ClaimLevel] = {}
        for sentence in SENTENCE.split(text):
            loose = {n for n in _numbers(sentence) if n not in allowed and not 2000 <= n <= 2099}
            if not loose:
                continue
            said, raw = _words(sentence), set(re.findall(r"[a-z]{4,}", sentence.lower()))
            best = max((len(words & said) for words, _ in groups), default=0)
            named = [g for words, g in groups if best and len(words & said) == best]
            for n in loose:
                f = next((f for g in named for _, f in g.items if n in _numbers(item_text(f))), None)
                if f is None and not best:
                    # No activity named: only a whole-organisation total, said in its own words, will do.
                    f = next((f for _, g in groups if ":activity:" not in g.key for _, f in g.items
                              if n in _numbers(item_text(f))
                              and len(raw & set(re.findall(r"[a-z]{4,}", item_text(f).lower()))) >= 2), None)
                if f is None:
                    return False, {}
                claims[f.id] = f.claim_level or ClaimLevel.E1
        return True, claims

    def about(self, text: str, *, internal: bool = False) -> list[str]:
        """Confirmed lines that bear on a question, for Arthur's answers."""
        facts = self.confirmed() if internal else self.quotable()
        if re.search(r"\b(track record|history|our past|past work|so far|before now|achievements?)\b", text, re.I):
            return self.lines(facts)
        asked = _words(text)
        hits = {g.number for g in self.groups(facts)
                if asked & _words(g.title + " " + g.key.replace(":", " ") + " "
                                  + " ".join(item_text(f) for _, f in g.items))}
        return self.lines([f for g in self.groups(facts) if g.number in hits for _, f in g.items])

    def find_activity(self, name: str) -> str | None:
        """The past activity a founder means by "blog: hackathon", or None when it isn't exactly one."""
        want = _words(name)
        hits = [g.key for g in self.groups(self.quotable()) if want and want <= _words(g.title + " " + g.key)]
        return hits[0] if len(hits) == 1 and " " not in hits[0] else None

    # -- the founder decides ---------------------------------------------------------------------------------
    def confirm(self, by: str) -> int:
        rows = self.waiting()
        for f in rows:
            self.facts.verify(f.id, by=by, human=True)
        return len(rows)

    def drop(self, ref: str, by: str) -> list[str]:
        """"3" drops a whole line, "3b" one item. Returns what was dropped."""
        m = re.fullmatch(r"(\d+)\s*([a-z]{1,2})?", ref.strip().lower())
        group = next((g for g in self.groups() if m and g.number == int(m.group(1))), None)
        if group is None:
            return []
        gone = [f for letter, f in group.items if m.group(2) in (None, letter)]
        for f in gone:
            self.facts.retract(f.id, by=by)
        return [f"{group.title}: {item_text(f)}" for f in gone]


def _letter(i: int) -> str:
    return (chr(96 + i // 26) if i >= 26 else "") + chr(97 + i % 26)
