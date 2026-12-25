"""What each person did last, so "undo" can put it back (ADR-0023).

Every action that can be taken back writes one step here, with what it needs to be put back. An action that can't be
taken back may write one too (`how`): then "undo" says so, instead of quietly undoing something older.

Rules: a person undoes only their own steps, for 24 hours. "undo" acts at once only on what they did in the message
just before; anything older is named first and needs a "yes". The reply always says what was undone.
"""
from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

KEEP = timedelta(hours=24)
MAX_STEPS = 40                       # per person


class CantUndo(Exception):
    """In plain words: why not, and what to do instead."""


class UndoBook:
    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.turn: dict[str, int] = {}                             # person -> messages so far
        self.undoers: dict[str, Callable[[str, dict], str]] = {}   # kind -> (person, data) -> what is true now
        self.clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def did(self, person: str, kind: str, words: str, *, how: str = "", **data) -> None:
        """`words` completes "Undone: ...": a short past-tense line, e.g. "reminder set: call Priya"."""
        if not person:
            return
        now = self.clock()
        self.steps.append({"id": secrets.token_hex(4), "person": person, "kind": kind, "words": words[:160],
                           "how": how, "data": data, "at": now.isoformat(), "turn": self.turn.get(person, 0)})
        mine = [s for s in self.steps if s["person"] == person]
        old = {s["id"] for s in mine[:-MAX_STEPS]}
        cut = (now - KEEP).isoformat()
        self.steps = [s for s in self.steps if s["id"] not in old and s["at"] >= cut]

    def heard(self, person: str) -> None:
        self.turn[person] = self.turn.get(person, 0) + 1

    def of(self, person: str) -> list[dict]:
        """Newest first."""
        cut = (self.clock() - KEEP).isoformat()
        return [s for s in reversed(self.steps) if s["person"] == person and s["at"] >= cut]

    def just_now(self, step: dict) -> bool:
        """Did it come from the message right before this one?"""
        return step["turn"] >= self.turn.get(step["person"], 0) - 1

    def get(self, sid: str) -> dict | None:
        return next((s for s in self.steps if s["id"] == sid), None)

    def drop(self, step: dict) -> None:
        self.steps = [s for s in self.steps if s["id"] != step["id"]]

    def undo(self, step: dict) -> str:
        """Put it back. The step is used up either way: the next "undo" goes one further back."""
        if not step["kind"]:
            self.drop(step)
            raise CantUndo(step["how"])
        reply = self.undoers[step["kind"]](step["person"], step["data"])     # NeedsConfirm keeps the step
        self.drop(step)
        return reply

    def dump(self) -> dict:
        return {"steps": self.steps, "turn": self.turn}

    def load(self, d: dict) -> None:
        self.steps, self.turn = list(d.get("steps", [])), dict(d.get("turn", {}))
