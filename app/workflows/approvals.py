"""One-tap approvals (Final Architecture, sections 7.3 and 9).

A draft (post, email campaign, pitch, application) goes to the gate before anyone is asked:
  - DENY  -> nobody is bothered; the reasons go back to whoever drafted it;
  - ALLOW -> nothing to approve (for example, a Tier 1 post on an autonomous template);
  - HOLD with a permission needed -> an approval card goes to everyone holding that permission.
On "approve", the gate runs again with that person as approver, because facts, consent or caps
may have changed since the draft was made. Only then is the action ready to publish.
"""
from __future__ import annotations

import enum
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone

from app.access.permissions import AccessControl
from app.channels.senders import Button
from app.core.events import AuditLog, Event, EventLog
from app.gate.outbound import Decision, Gate, OutboundAction, Result
from app.identity.assurance import need_strong


NO_NOTE = "Changes requested from the command center."      # "Change" tapped with nothing said


class ApprovalStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"            # gate passed with this approver: ready to publish
    REJECTED = "rejected"
    CHANGES = "changes_requested"
    BLOCKED = "blocked"              # approved, but the gate now refuses (facts or consent changed)


@dataclass
class ApprovalRequest:
    action: OutboundAction
    draft: str
    drafted_by: str                  # person id or "ai:<department>"
    needs: str                       # permission required to approve
    status: ApprovalStatus = ApprovalStatus.PENDING
    decided_by: str | None = None
    note: str = ""
    media: list[str] = field(default_factory=list)   # media asset ids shown with the card and posted
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    replaces: str = ""               # the request this is a rewrite of (after "Change")
    id: str = field(default_factory=lambda: secrets.token_hex(4))


@dataclass
class SubmitOutcome:
    decision: Decision
    request: ApprovalRequest | None = None
    notify: list[str] = field(default_factory=list)     # people to send the card to


TIER_LABEL = {1: "Routine", 2: "Important", 3: "Founder only"}

APPROVED_REPLY = {
    "post": "Approved. It's queued to publish.",
    "email": "Approved. Emails go out one to one, within the daily cap.",
    "application": "Approved. I'll prepare every answer and send someone the sign-up job.",
    "campaign": "Approved and recorded. It shapes the next round of drafts.",
    "pipeline": "Approved. Your Claude Code builds it on its next run; nothing goes live until you deploy it.",
    "mandate": "Approved. I'll start now: leads first, then the pitch for your one-time check, then sending. "
               "Numbers come every week; say 'growth' any time.",
    "autonomy": "Approved. From now on these come to you as a heads-up with a Stop button instead of a "
                "question. Say 'autonomy' to see what runs on its own, 'manual' to take it all back.",
    "lesson": "Approved. It's a standing rule now: every department it applies to follows it, Claude and the free "
              "models alike. Say 'learned rules' to see them, 'drop rule 1' to take one back.",
}
REJECTED_REPLY = {"lesson": "Rejected. I won't suggest it again for these decisions."}


def action_label(action) -> str:
    """'Post for instagram', or just 'Email' when the kind and the channel are the same word."""
    kind = action.kind.replace("_", " ")
    return kind.capitalize() if action.kind == action.channel else f"{kind.capitalize()} for {action.channel}"


def card_text(r: ApprovalRequest) -> str:
    return (f"{action_label(r.action)} ({TIER_LABEL.get(r.action.tier, 'Tier ' + str(r.action.tier))})"
            f"\n\n{r.draft}\n\nDrafted by {r.drafted_by}.")


FACES_NOTE = ("Face check: look at every photo before approving. If no face shows that isn't covered by a "
              "signed consent, tap 'Faces checked, approve'. If any face shows, tap Change or Reject.")
FACES_FIRST = ("These photos haven't been checked for faces yet, and a face-finder can miss side-on, small or "
               "covered faces. Look at each one; if none shows a face without consent, tap 'Faces checked, "
               "approve'. Otherwise tap Change or Reject. Nothing was approved.")


def card_buttons(r: ApprovalRequest, *, check_faces: bool = False) -> list[Button]:
    first = (Button(f"facesok:{r.id}", "Faces checked, approve") if check_faces
             else Button(f"approve:{r.id}", "Approve"))
    return [first, Button(f"changes:{r.id}", "Change"), Button(f"reject:{r.id}", "Reject")]


class ApprovalDesk:
    def __init__(self, gate: Gate, access: AccessControl, audit: AuditLog, events: EventLog) -> None:
        self.gate, self.access, self.audit, self.events = gate, access, audit, events
        self.requests: dict[str, ApprovalRequest] = {}
        self.awaiting_note: dict[str, str] = {}          # person -> request id after "Change"
        # Graduated autonomy: given a held request, returns the person whose standing approval covers it
        # (it may also schedule the request), or None to ask as usual.
        self.autopilot: Callable[[ApprovalRequest], str | None] | None = None
        # Face checks (ADR-0026): the request's media still waiting for a person's look, and how to record that look.
        self.unchecked_faces: Callable[[ApprovalRequest], list[str]] = lambda r: []
        self.mark_faces_checked: Callable[[ApprovalRequest, str], None] = lambda r, person: None

    def submit(self, action: OutboundAction, draft: str, drafted_by: str,
               today: date | None = None, media: list[str] | None = None) -> SubmitOutcome:
        d = self.gate.check(replace(action, approver=None), today, ignore_switches=True)
        if d.result is not Result.HOLD or d.needs is None:
            return SubmitOutcome(d)                       # DENY (fix first) or ALLOW (no approval needed)
        r = ApprovalRequest(action, draft, drafted_by, d.needs, media=list(media or []))
        self.requests[r.id] = r
        if self.autopilot is not None and not self.unchecked_faces(r) and self._standing(r, today):
            return SubmitOutcome(Decision(Result.ALLOW, ["standing approval"]), r, [])
        self.events.publish(Event(type="approval.requested", source="approvals",
                                  payload={"request": r.id, "needs": d.needs}))
        return SubmitOutcome(d, r, self.access.holders(d.needs))

    def _standing(self, r: ApprovalRequest, today: date | None) -> bool:
        """Approve under a standing approval if one covers it and the gate agrees with that person as approver."""
        person = self.autopilot(r) if self.autopilot else None
        if not person or not self.access.can(person, r.needs):
            return False
        d = self.gate.check(replace(r.action, approver=person), today, ignore_switches=True)
        if not d.allowed:
            return False
        r.status, r.decided_by = ApprovalStatus.APPROVED, person
        r.action = replace(r.action, approver=person)
        r.note = "standing approval"
        self.audit.record(person, "approval.standing", r.id, "approved", "graduated autonomy")
        self.events.publish(Event(type="approval.auto", source="approvals", payload={"request": r.id}))
        self.events.publish(Event(type="approval.approved", source="approvals",
                                  payload={"request": r.id, "by": person, "note": r.note, "auto": True}))
        return True

    def veto(self, person: str, rid: str) -> str:
        """Stop something approved under a standing approval before it goes out."""
        r = self.requests.get(rid)
        if r is None:
            return "That item no longer exists."
        if r.note != "standing approval" or r.status is not ApprovalStatus.APPROVED:
            return "That one wasn't sent on a standing approval, so there's nothing to stop."
        if not self.access.can(person, r.needs):
            return "You can't stop this one."
        r.status, r.decided_by, r.note = ApprovalStatus.REJECTED, person, "vetoed"
        self.audit.record(person, "approval.vetoed", r.id, "rejected", "stopped a standing approval")
        self.events.publish(Event(type="approval.vetoed", source="approvals", payload={"request": r.id, "by": person}))
        return "Stopped. It won't go out, and I'll be more careful with the next ones."

    def pending(self) -> list[ApprovalRequest]:
        return [r for r in self.requests.values() if r.status is ApprovalStatus.PENDING]

    def handle_button(self, person: str, button: str, today: date | None = None) -> str | None:
        """Returns a reply for the person, or None if the button isn't an approval button."""
        verb, _, rid = button.partition(":")
        if verb not in ("approve", "facesok", "reject", "changes") or not rid:
            return None
        r = self.requests.get(rid)
        if r is None:
            return "That request no longer exists."
        if r.status is not ApprovalStatus.PENDING:
            return f"Already {r.status.value.replace('_', ' ')} by {r.decided_by}."
        if not self.access.can(person, r.needs):
            self.audit.record(person, f"approval.{verb}", r.id, "refused", f"lacks {r.needs}")
            return "You can't approve this one. It's been left for someone who can."

        if verb == "reject":
            r.status, r.decided_by = ApprovalStatus.REJECTED, person
            self._log(r, "rejected")
            return REJECTED_REPLY.get(r.action.kind, "Rejected. It won't be published.")
        if verb == "changes":
            self.awaiting_note[person] = r.id
            return "What should change? Reply with your note."

        need_strong("approving")                          # only "yes" lets something out; nothing has changed yet
        unchecked = self.unchecked_faces(r)
        if unchecked and verb != "facesok":
            self.audit.record(person, "approval.approve", r.id, "refused", "photos not checked for faces")
            return FACES_FIRST
        if unchecked:
            self.mark_faces_checked(r, person)
            self.audit.record(person, "media.faces_checked", r.id, "confirmed",
                              f"{len(unchecked)} photo(s) looked at on the approval card")
        d = self.gate.check(replace(r.action, approver=person), today, ignore_switches=True)
        r.decided_by = person
        if d.allowed:
            r.status = ApprovalStatus.APPROVED
            r.action = replace(r.action, approver=person)
            self._log(r, "approved")
            return APPROVED_REPLY.get(r.action.kind, "Approved.")
        r.status = ApprovalStatus.BLOCKED
        self._log(r, "blocked", "; ".join(d.reasons))
        return "Approved, but it can't go out yet: " + "; ".join(d.reasons)

    # Named actions for the command center's router (the kit's names); the same checks as the chat buttons.
    def approve(self, rid: str, person: str, *, faces_checked: bool = False) -> str | None:
        return self.handle_button(person, f"{'facesok' if faces_checked else 'approve'}:{rid}")

    def reject(self, rid: str, person: str, reason: str = "") -> str | None:
        reply = self.handle_button(person, f"reject:{rid}")
        r = self.requests.get(rid)
        if reason and r is not None and r.status is ApprovalStatus.REJECTED and r.decided_by == person:
            r.note = reason[:1000]
        return reply

    def request_changes(self, rid: str, person: str, note: str = "") -> str | None:
        reply = self.handle_button(person, f"changes:{rid}")
        if self.awaiting_note.get(person) == rid:
            return self.handle_note(person, note.strip() or NO_NOTE)
        return reply

    def handle_note(self, person: str, text: str) -> str | None:
        rid = self.awaiting_note.pop(person, None)
        if rid is None:
            return None
        r = self.requests[rid]
        r.status, r.decided_by, r.note = ApprovalStatus.CHANGES, person, text
        self._log(r, "changes_requested", text)
        return "Got it. A new draft will come back to you for approval."

    def _log(self, r: ApprovalRequest, outcome: str, reason: str = "") -> None:
        self.audit.record(r.decided_by or "?", f"approval.{outcome}", r.id, outcome, reason)
        self.events.publish(Event(type=f"approval.{outcome}", source="approvals",
                                  payload={"request": r.id, "by": r.decided_by, "note": r.note}))
