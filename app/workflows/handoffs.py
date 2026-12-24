"""Hand-offs: the jobs a person must finish (send the final reply, submit a sign-up, open an account).

Each one is written so anyone with the right role can finish it without thinking:
a short title, why it matters, numbered steps, ready-to-copy text, the link, and a deadline.
Buttons: "I'll do it", "Done", "Can't". The pipeline that asked for it continues on "Done".
These are never programme tasks: the AOS does not plan or assign the founder's sessions.
"""
from __future__ import annotations

import enum
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from app.access.permissions import AccessControl
from app.channels.senders import Button
from app.core.events import AuditLog, Event, EventLog

MAX_NUDGES = 2


class HandoffStatus(str, enum.Enum):
    OPEN = "open"
    CLAIMED = "claimed"
    DONE = "done"
    CANT = "cant"


@dataclass
class Handoff:
    title: str                          # imperative, e.g. "Reply to Priya at Acme CSR"
    why: str                            # one line
    steps: list[str]
    needs: str                          # permission required to do it
    source: str                         # "lead:<id>", "opportunity:<id>", "pipeline:<id>"
    copy: list[list[str]] = field(default_factory=list)     # [label, text] pairs to copy-paste
    link: str | None = None
    due: date | None = None
    status: HandoffStatus = HandoffStatus.OPEN
    owner: str | None = None
    done_by: str | None = None
    note: str = ""
    nudges: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    @property
    def active(self) -> bool:
        return self.status in (HandoffStatus.OPEN, HandoffStatus.CLAIMED)


def card_text(h: Handoff) -> str:
    lines = [f"Your part: {h.title}", h.why]
    if h.due:
        lines.append(f"By {h.due:%a %d %b}")
    lines.append("")
    lines += [f"{i}. {s}" for i, s in enumerate(h.steps, 1)]
    if h.link:
        lines += ["", f"Link: {h.link}"]
    if h.copy:
        lines += ["", "The text to copy comes in the next message(s)."]
    return "\n".join(lines)


def card_buttons(h: Handoff) -> list[Button]:
    if h.status is HandoffStatus.CLAIMED:
        return [Button(f"hdone:{h.id}", "Done"), Button(f"hcant:{h.id}", "Can't")]
    return [Button(f"hclaim:{h.id}", "I'll do it"), Button(f"hdone:{h.id}", "Done"),
            Button(f"hcant:{h.id}", "Can't")]


class HandoffDesk:
    def __init__(self, access: AccessControl, audit: AuditLog, events: EventLog) -> None:
        self.access, self.audit, self.events = access, audit, events
        self.items: dict[str, Handoff] = {}
        self.awaiting_reason: dict[str, str] = {}        # person -> handoff id after "Can't"

    def create(self, h: Handoff) -> tuple[Handoff, list[str]]:
        """Returns the hand-off and the people who can do it (to send the card to)."""
        self.items[h.id] = h
        self.events.publish(Event(type="handoff.created", source="handoffs",
                                  payload={"id": h.id, "source": h.source}))
        return h, self.access.holders(h.needs) if h.needs else [h.owner] if h.owner else []

    def active(self) -> list[Handoff]:
        return [h for h in self.items.values() if h.active]

    def for_person(self, person: str) -> list[Handoff]:
        mine = [h for h in self.active() if (h.owner == person if not h.needs else self.access.can(person, h.needs)
                                                   and h.owner in (None, person))]
        return sorted(mine, key=lambda h: (h.due or date.max, h.created_at))

    def handle_button(self, person: str, button: str) -> str | None:
        verb, _, hid = button.partition(":")
        if verb not in ("hclaim", "hdone", "hcant") or not hid:
            return None
        h = self.items.get(hid)
        if h is None:
            return "That job no longer exists."
        if not h.active:
            return f"Already {h.status.value} ({h.done_by or h.owner})."
        if h.needs and not self.access.can(person, h.needs):
            return "This one is for someone else's role. It's been left for them."
        if h.owner and h.owner != person:
            return f"{h.owner} has already taken this one."
        if verb == "hclaim":
            h.status, h.owner = HandoffStatus.CLAIMED, person
            self._log(h, person, "claimed")
            return "It's yours. Tap Done when finished."
        if verb == "hdone":
            return self.done(h.id, person)
        self.awaiting_reason[person] = h.id
        return "What's in the way? One line is enough, and I'll sort it out."

    def done(self, hid: str, person: str, note: str = "") -> str:
        h = self.items[hid]
        if not h.active:
            return f"Already {h.status.value}."
        h.status, h.done_by, h.owner, h.note = HandoffStatus.DONE, person, h.owner or person, note
        self._log(h, person, "done")
        return "Thanks, marked done. I'll take it from here."

    def handle_note(self, person: str, text: str) -> str | None:
        hid = self.awaiting_reason.pop(person, None)
        if hid is None:
            return None
        h = self.items[hid]
        h.status, h.note, h.done_by = HandoffStatus.CANT, text, person
        self._log(h, person, "cant")
        return "Noted. I'll find another way or bring it to the founder."

    def due_nudges(self, now: datetime) -> list[Handoff]:
        """Open jobs older than a day (or due within 2 days), nudged at most twice."""
        today = now.date()
        out = []
        for h in self.active():
            if h.nudges >= MAX_NUDGES:
                continue
            old = now - h.created_at > timedelta(days=1 + 2 * h.nudges)
            soon = h.due is not None and (h.due - today).days <= 2
            if old or soon:
                out.append(h)
        return out

    def _log(self, h: Handoff, person: str, what: str) -> None:
        self.audit.record(person, f"handoff.{what}", h.id, what, h.note)
        self.events.publish(Event(type=f"handoff.{what}", source="handoffs",
                                  payload={"id": h.id, "source": h.source, "by": person, "note": h.note}))
