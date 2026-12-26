"""Append-only fact ledger with provenance (Blueprint V2.2, section 19).

Every claim is a Fact row. Rows are never edited: verification, correction and
retraction append new rows that point at the row they replace.
"""
from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any


class Status(str, enum.Enum):
    ASSERTED = "asserted"
    SOURCED = "sourced"
    VERIFIED = "verified"
    SUPERSEDED = "superseded"
    DISPUTED = "disputed"
    RETRACTED = "retracted"


class Sensitivity(str, enum.Enum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    PARTICIPANT = "participant"

    @property
    def rank(self) -> int:
        return ["public", "internal", "confidential", "participant"].index(self.value)


class ClaimLevel(enum.IntEnum):
    """The claim ladder: what the evidence can support."""
    E1 = 1  # activity happened (attendance)
    E2 = 2  # reaction (feedback)
    E3 = 3  # learning measured
    E4 = 4  # behaviour / persistence
    E5 = 5  # comparison


# Facts of these kinds become verified only through a human confirmation.
PROTECTED_KINDS = {
    "participant_count", "outcome", "money", "legal_status", "consent",
    "quote", "decision", "learning", "strategy",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Fact:
    subject: str            # what the fact is about, e.g. "activity:abc"
    kind: str               # e.g. "participant_count"
    value: Any
    source: str             # where it came from, e.g. "submission:123" or a URL
    writer: str             # person id, role name, or "model:<route>"
    status: Status = Status.ASSERTED
    sensitivity: Sensitivity = Sensitivity.INTERNAL
    claim_level: ClaimLevel | None = None
    approximate: bool = False
    route: str | None = None          # model route that produced it, if any
    model_version: str | None = None
    supersedes: str | None = None
    valid_from: datetime = field(default_factory=_now)
    recorded_at: datetime = field(default_factory=_now)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


class VerificationError(Exception):
    pass


class FactStore:
    """In-memory implementation of the ledger. The PostgreSQL version follows the same contract."""

    def __init__(self) -> None:
        self._rows: list[Fact] = []
        self._by_id: dict[str, Fact] = {}
        self._replaced: set[str] = set()
        self.listeners: list = []        # called with each new Fact (e.g. the journal)

    # --- writes (append-only) ---
    def add(self, fact: Fact) -> Fact:
        if fact.id in self._by_id:
            raise ValueError("fact ids are unique; rows are never edited")
        for listener in self.listeners:  # persist first: if storage fails, memory stays unchanged
            listener(fact)
        self._insert(fact)
        return fact

    def _insert(self, fact: Fact) -> None:
        self._rows.append(fact)
        self._by_id[fact.id] = fact
        if fact.supersedes:
            self._replaced.add(fact.supersedes)

    def erase(self, ids: set[str]) -> int:
        """Erasure only (ADR-0027): drop rows from memory. Chains stay intact: what they replaced stays replaced."""
        gone = [f for f in self._rows if f.id in ids]
        self._rows = [f for f in self._rows if f.id not in ids]
        for f in gone:
            self._by_id.pop(f.id, None)
        return len(gone)

    def load(self, facts: list[Fact]) -> None:
        """Restore rows from storage at start-up (no listeners)."""
        for f in facts:
            self._insert(f)

    def verify(self, fact_id: str, by: str, *, human: bool, claim_level: ClaimLevel | None = None) -> Fact:
        old = self._by_id[fact_id]
        if old.id in self._replaced:
            raise VerificationError("only the current row can be verified")
        if old.kind.removeprefix("past_") in PROTECTED_KINDS and not human:
            raise VerificationError(f"'{old.kind}' needs a human confirmation")
        new = replace(old, id=uuid.uuid4().hex, status=Status.VERIFIED, writer=by,
                      claim_level=claim_level or old.claim_level, supersedes=old.id,
                      recorded_at=_now())
        return self.add(new)

    def correct(self, fact_id: str, value: Any, by: str, *, human: bool = True) -> Fact:
        """A correction confirmed by a human; replaces the value and verifies it."""
        old = self._by_id[fact_id]
        new = replace(old, id=uuid.uuid4().hex, value=value, approximate=False,
                      status=Status.VERIFIED if human else Status.ASSERTED,
                      writer=by, supersedes=old.id, recorded_at=_now())
        return self.add(new)

    def retract(self, fact_id: str, by: str) -> Fact:
        old = self._by_id[fact_id]
        return self.add(replace(old, id=uuid.uuid4().hex, status=Status.RETRACTED,
                                writer=by, supersedes=old.id, recorded_at=_now()))

    # --- reads ---
    def get(self, fact_id: str) -> Fact:
        return self._by_id[fact_id]

    def is_current(self, fact_id: str) -> bool:
        return fact_id in self._by_id and fact_id not in self._replaced

    def current(self, subject: str, kind: str) -> Fact | None:
        for f in reversed(self._rows):
            if f.subject == subject and f.kind == kind and f.id not in self._replaced:
                return f
        return None

    def history(self, subject: str, kind: str | None = None) -> list[Fact]:
        return [f for f in self._rows if f.subject == subject and (kind is None or f.kind == kind)]

    def all(self) -> list[Fact]:
        return list(self._rows)
