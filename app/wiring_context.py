"""Shared context: the programme description every department uses, meeting notes, department backlogs.

Chat:
  programme: <how the programme works now>     -> read back, then recorded and shared with every department
  notes: <meeting notes>                       -> summary, decisions to confirm, items per department
  backlog [department]                         -> open items
"""
from __future__ import annotations

from app.core.events import Event
from app.core.facts import Fact, Sensitivity
from app.departments.notes import BacklogItem, summarise
from app.channels.senders import Button

PROGRAMME_SUBJECT = "org:anantam"


def backlog_from(d: dict) -> BacklogItem:
    return BacklogItem(department=d["department"], text=d["text"], source=d["source"], status=d["status"],
                       created_at=d["created_at"], id=d["id"])


def attach_context(org) -> None:
    org.backlog = {}                       # id -> BacklogItem
    pending_programme: dict[str, str] = {}
    pending_decisions: dict[str, list[str]] = {}

    if org.journal is not None:
        for d in org.journal.records("backlog"):
            b = backlog_from(d)
            org.backlog[b.id] = b

    def save(journal) -> None:
        for b in org.backlog.values():
            journal.put_record("backlog", b.id, b)

    org.savers.append(save)

    def open_items(department: str | None = None) -> list[BacklogItem]:
        return [b for b in org.backlog.values() if b.status == "open"
                and (department is None or b.department == department)]

    org.open_backlog = open_items

    def record_decision(person: str, text: str, source: str) -> None:
        f = org.facts.add(Fact(subject=f"person:{person}", kind="decision", value=text, source=source,
                               writer=person, sensitivity=Sensitivity.INTERNAL))
        org.facts.verify(f.id, by=person, human=True)
        org.events.publish(Event(type="decision.recorded", source="notes", payload={"fact": f.id}))

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower()
        # Answers to a pending programme read-back or meeting decisions.
        if (person in pending_programme and low in ("yes", "y", "haan", "ok", "confirm", "no", "nahi")
                and org.dispatcher.expecting(person, "programme")):
            desc = pending_programme.pop(person)
            if low in ("no", "nahi"):
                return "Okay, the programme description stays as it was."
            f = org.facts.add(Fact(subject=PROGRAMME_SUBJECT, kind="programme", value=desc, source="chat",
                                   writer=person, sensitivity=Sensitivity.INTERNAL))
            org.facts.verify(f.id, by=person, human=True)
            org.events.publish(Event(type="programme.updated", source="notes", payload={"by": person}))
            return ("Recorded. Every department now uses this description: posts, pitches, applications and "
                    "the strategist.")
        if msg.button_reply and msg.button_reply.startswith(("dec_yes:", "dec_no:")):
            verb, _, idx = msg.button_reply.partition(":")
            items = pending_decisions.get(person, [])
            try:
                d = items[int(idx)]
            except (ValueError, IndexError):
                return "That decision was already handled."
            if not d:
                return "That decision was already handled."
            items[int(idx)] = ""
            if verb == "dec_yes" and d:
                record_decision(person, d, "meeting notes")
                return f"Recorded as a decision: {d}"
            return "Okay, not recorded."
        if low.startswith("programme:") or low.startswith("program:"):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can change the programme description."
            desc = text.split(":", 1)[1].strip()
            if len(desc) < 20:
                return "Tell me a bit more: what the programme is, for whom, and what makes it different."
            pending_programme[person] = desc
            org.dispatcher.expect(person, "programme")
            return f'I\'ll share this with every department as how the programme works now:\n"{desc[:600]}"\n' \
                   "Reply yes to confirm."
        lead_meeting = low.startswith("meeting:") and "|" in text          # "meeting: Org | when" is a lead's
        if low.startswith(("notes:", "meeting notes:", "meeting:")) and not lead_meeting:
            notes = text.split(":", 1)[1].strip()
            if len(notes) < 15:
                return "Paste or say the notes after 'notes:'."
            r = summarise(org.router, notes, source=f"notes:{person}")
            for b in r.items:
                org.backlog[b.id] = b
            if "without AI" not in r.summary:
                old = org.facts.current("org:meetings", "meeting_note")
                org.facts.verify(org.facts.add(Fact(
                    subject="org:meetings", kind="meeting_note", value=r.summary, source=f"notes:{person}",
                    writer=person,
                    sensitivity=Sensitivity.INTERNAL, supersedes=old.id if old else None)).id, by=person, human=True)
            org.events.publish(Event(type="notes.recorded", source="notes",
                                     payload={"items": len(r.items), "decisions": len(r.decisions)}))
            pending_decisions[person] = list(r.decisions)
            for i, d in enumerate(r.decisions):
                org.message(person, f"Decision in the notes: {d}\nRecord it as decided?",
                            [Button(f"dec_yes:{i}", "Yes, decided"), Button(f"dec_no:{i}", "No")])
            org.offer_items(person, r.items)
            by_dept: dict[str, int] = {}
            for b in r.items:
                by_dept[b.department] = by_dept.get(b.department, 0) + 1
            parts = ", ".join(f"{k} {v}" for k, v in sorted(by_dept.items())) or "none"
            return (f"{r.summary}\n\nItems sent to departments: {parts}."
                    + (f" {len(r.decisions)} decision(s) to confirm below." if r.decisions else ""))
        if low.startswith("backlog"):
            dept = low.split(maxsplit=1)[1].strip() if " " in low else None
            items = open_items(dept)
            if not items:
                return "Nothing open."
            return "\n".join(f"- [{b.department}] {b.text}" for b in items[:15])
        return None

    org.dispatcher.handlers.append(handler)
