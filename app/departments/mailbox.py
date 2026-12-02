"""The outreach mailbox, sorted the way the founder asked (D13).

Every lead lands in one place: possible leads (by department), needs follow-up, replied, ignored, bounced.
The emails stay in the real mailboxes. This is the sorted view on top, for the dashboard and for chat.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

SECTIONS = [
    ("possible", "Possible leads", "They replied with interest: a person takes it from here."),
    ("follow_up", "Needs following up", "A follow-up is due, or a reply is waiting for a person to answer."),
    ("replied", "Replied", "Everyone who wrote back, including the polite no's."),
    ("ignored", "Ignored", "No reply after the first email and two follow-ups. Closed."),
    ("bounced", "Bounced", "The address didn't work. Never emailed again."),
]


@dataclass
class MailboxView:
    sections: dict[str, list[dict]] = field(default_factory=lambda: {k: [] for k, _, _ in SECTIONS})
    waiting: int = 0                     # contacted, follow-up not due yet

    def counts(self) -> dict[str, int]:
        return {k: len(v) for k, v in self.sections.items()}


def last_note(lead) -> str:
    replies = [t for t in lead.touches if t["kind"] == "reply"]
    t = replies[-1] if replies else (lead.touches[-1] if lead.touches else None)
    if t is None:
        return ""
    return f"{t.get('on', '')}: {str(t.get('note', ''))[:100]}"


def sort_mailbox(leads, today: date, department_of: Callable, department: str | None = None) -> MailboxView:
    v = MailboxView()
    for lead in leads:
        dept = department_of(lead) or "other"
        if department and dept != department:
            continue
        stage = lead.stage.value
        replied = any(t["kind"] == "reply" for t in lead.touches)
        row = {"org": lead.org, "email": lead.email, "department": dept, "stage": stage,
               "owner": getattr(lead, "owner", None) or "", "note": last_note(lead)}
        if stage in ("replied", "with_human", "meeting"):
            v.sections["possible"].append(row)
        if stage == "with_human" or (stage == "contacted" and lead.next_on
                                     and lead.next_on <= today + timedelta(days=1)):
            v.sections["follow_up"].append(row)
        elif stage == "contacted":
            v.waiting += 1
        if replied:
            v.sections["replied"].append(row)
        if stage == "lost" and not replied and any(t.get("note") == "no reply" for t in lead.touches):
            v.sections["ignored"].append(row)
        if stage == "bad_email":
            v.sections["bounced"].append(row)
    v.sections["possible"].sort(key=lambda r: (r["department"], r["org"]))
    return v


def chat_summary(v: MailboxView, department: str | None = None) -> str:
    c = v.counts()
    head = f"Mailbox{' (' + department + ')' if department else ''}: " + ", ".join(
        f"{c[k]} {title.lower()}" for k, title, _ in SECTIONS) + f"; {v.waiting} waiting for a reply."
    lines = [head]
    if v.sections["possible"]:
        lines.append("Possible leads:")
        lines += [f"- [{r['department']}] {r['org']}{' · ' + r['owner'] if r['owner'] else ''}: {r['note']}"
                  for r in v.sections["possible"][:12]]
    due = [r for r in v.sections["follow_up"] if r["stage"] == "with_human"]
    if due:
        lines.append("Waiting for a person to reply:")
        lines += [f"- {r['org']} ({r['department']})" for r in due[:8]]
    lines.append("Every list in full: send 'dashboard'. One department: 'mailbox sponsorship'.")
    return "\n".join(lines)
