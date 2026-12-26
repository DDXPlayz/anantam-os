"""A.R.T.H.U.R.'s conversation memory, per person, kept in the server's own database (ADR-0029).

Every exchange is kept in short form: what the person said and what Arthur replied, whether a model wrote the reply
or a command did. A conversational model call then sees:
  - the most recent turns (at most HISTORY_TURNS messages, and no more than HISTORY_TOKENS),
  - a rolling summary of older turns (folded FOLD at a time, kept under SUMMARY_CHARS),
  - the last thing the conversation referred to (a draft, a work item), so "it" can be resolved.

Turns about sessions, photos, consent, guardians or the founder's pages are marked sensitive (by the flow that
handled them, or by their words). They stay in the server's database and are
never sent to a model as words: a cloud-bound history shows a placeholder in their place, and the summary leaves
them out. Participant (children's) data never leaves the server.
"""
from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

HISTORY_TURNS = 12          # messages (not exchanges) of recent conversation a model sees
HISTORY_TOKENS = 1200       # and never more than this many tokens of them
KEEP = 40                   # messages kept word for word per person; older ones fold into the summary
FOLD = 12                   # how many fold at once (one summary call per FOLD messages at most)
SUMMARY_CHARS = 900
SAID_CHARS = 500            # what is stored of one message
REPLY_CHARS = 600
CALL_TOKENS = 3000          # hard cap on one conversational call's input (system + context + history + message)
SENSITIVE_USER = "(a message about a session, photos or participants: the details stay on the server)"
SENSITIVE_REPLY = "(my reply about it: the details stay on the server)"
# Participants, photos and the founder's own pages (read on the server only) never go to a model as chat history.
SENSITIVE_WORDS = re.compile(r"\b(consent|guardians?|parents?|photos?|pictures?|faces?|kids'? names?|"
                             r"students'? names?|child(ren)?'?s? names?|bachch\w* (ke|ka) naam|pages?|pdf|"
                             r"read this|letter)\b", re.I)


def tokens(text: str) -> int:
    """A cheap estimate (about four characters a token), good enough to keep under a budget."""
    return (len(text) + 3) // 4


@dataclass
class Turn:
    role: str                    # "user" or "assistant"
    text: str
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    kind: str = "command"        # "ai" when a model wrote the reply
    sensitive: bool = False


Summariser = Callable[[str, list[Turn]], "str | None"]


class Conversations:
    def __init__(self, summariser: Summariser | None = None) -> None:
        self.turns: dict[str, list[Turn]] = {}
        self.summaries: dict[str, str] = {}
        self.refs: dict[str, dict] = {}          # person -> {"kind", "id", "label"}: what "it" means
        self.summariser = summariser
        self._lock = threading.RLock()

    # -- writing ---------------------------------------------------------------------------------------------
    def add(self, person: str, said: str, reply: str, *, kind: str = "command", sensitive: bool = False) -> None:
        said, reply = " ".join((said or "").split()), " ".join((reply or "").split())
        if not reply:
            return
        sensitive = sensitive or bool(SENSITIVE_WORDS.search(said) or SENSITIVE_WORDS.search(reply))
        with self._lock:
            turns = self.turns.setdefault(person, [])
            turns.append(Turn("user", said[:SAID_CHARS] or "(a button or a file)", kind=kind, sensitive=sensitive))
            turns.append(Turn("assistant", reply[:REPLY_CHARS], kind=kind, sensitive=sensitive))
            if len(turns) > KEEP:
                self._fold(person)

    def refer(self, person: str, kind: str, rid: str, label: str = "") -> None:
        with self._lock:
            self.refs[person] = {"kind": kind, "id": rid, "label": " ".join(label.split())[:120]}

    def last_ref(self, person: str, kind: str | None = None) -> dict | None:
        ref = self.refs.get(person)
        return ref if ref is not None and (kind is None or ref["kind"] == kind) else None

    def _fold(self, person: str) -> None:
        turns = self.turns[person]
        old, self.turns[person] = turns[:FOLD], turns[FOLD:]
        before = self.summaries.get(person, "")
        shown = [t for t in old if not t.sensitive]
        new = None
        if self.summariser is not None and shown:
            try:
                new = self.summariser(before, shown)
            except Exception:              # a summary is a nicety: the plain lines below are the fallback
                new = None
        if not new:
            new = (before + "\n" if before else "") + extract(old)
        self.summaries[person] = trim_front(new.strip(), SUMMARY_CHARS)

    # -- reading ---------------------------------------------------------------------------------------------
    def summary(self, person: str) -> str:
        return self.summaries.get(person, "")

    def history(self, person: str, *, limit: int = HISTORY_TURNS, budget: int = HISTORY_TOKENS) -> list[dict]:
        """The recent turns as chat messages, oldest first, within the limit and the token budget. Sensitive turns
        become placeholders, and the list always starts with something the person said."""
        with self._lock:
            turns = list(self.turns.get(person, ()))[-limit:]
        out: list[dict] = []
        used = 0
        for t in reversed(turns):
            text = (SENSITIVE_USER if t.role == "user" else SENSITIVE_REPLY) if t.sensitive else t.text
            cost = tokens(text) + 4
            if used + cost > budget:
                break
            out.append({"role": t.role, "content": text})
            used += cost
        out.reverse()
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def redact(self, clean: Callable[[object], object]) -> None:
        """Run `clean` over everything held (stored turns, rolling summaries, what "it" refers to): an erasure
        (ADR-0027) takes a participant's name out of the conversation memory too. `clean` may change lists, dicts and
        turns in place and returns the cleaned value."""
        with self._lock:
            for store in (self.turns, self.summaries, self.refs):
                cleaned = clean(store)
                if cleaned is not store:
                    store.clear()
                    store.update(cleaned)

    def people(self) -> list[str]:
        return sorted(set(self.turns) | set(self.summaries) | set(self.refs))

    # -- saving ----------------------------------------------------------------------------------------------
    def dump(self, person: str) -> dict:
        with self._lock:
            return {"person": person, "turns": [asdict(t) for t in self.turns.get(person, ())],
                    "summary": self.summaries.get(person, ""), "ref": self.refs.get(person)}

    def load(self, record: dict) -> None:
        person = record.get("person")
        if not person:
            return
        with self._lock:
            self.turns[person] = [Turn(**t) for t in record.get("turns", [])][-KEEP:]
            if record.get("summary"):
                self.summaries[person] = record["summary"]
            if record.get("ref"):
                self.refs[person] = record["ref"]


def extract(turns: list[Turn]) -> str:
    """A summary without a model: one short line per exchange, sensitive ones only as a mention."""
    lines = []
    for said, reply in zip(turns[::2], turns[1::2], strict=False):
        if said.sensitive:
            lines.append("- (a session or participant matter, kept on the server)")
        else:
            lines.append(f"- They said: {said.text[:140]}; I replied: {reply.text[:100]}")
    return "\n".join(lines)


def trim_front(text: str, chars: int) -> str:
    """Keep the newest part of a summary: drop whole lines from the front until it fits."""
    if len(text) <= chars:
        return text
    lines = text.splitlines()
    while lines and len("\n".join(lines)) > chars:
        lines.pop(0)
    return "\n".join(lines) if lines else text[-chars:]


def fit(system: str, history: list[dict], status: str, message: str,
        budget: int = CALL_TOKENS) -> tuple[list[dict], str, str]:
    """Keep one call under its token budget: drop the oldest history first, then the context's last lines, then
    shorten the message. The system prompt (the rules) is never cut."""
    history, message = list(history), message[:4000]

    def size() -> int:
        return (tokens(system) + sum(tokens(m["content"]) + 4 for m in history) + tokens(status) + tokens(message)
                + 12)
    while size() > budget and history:
        history.pop(0)
        while history and history[0]["role"] != "user":
            history.pop(0)
    lines = status.splitlines()
    while size() > budget and lines:
        lines.pop()
        status = "\n".join(lines)
    if size() > budget:
        room = max(200, (budget - tokens(system) - 12) * 4)
        message = message[:room]
    return history, status, message
