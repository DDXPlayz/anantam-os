"""Founder decision D4: every email is reviewed at first, as one batch a day, until trust is earned.

Every evening, tomorrow's emails (first emails and follow-ups, within the caps) become one approval card:
- Approve: exactly those emails, word for word as on the card, are cleared to send the next morning. Nothing is
  re-written at send time; an email with no approved words waits for the next batch.
- Change: the note goes to Claude, who rewrites the campaigns in the batch. The rewritten campaign comes back
  for approval, and the next batch uses it.
- Reject: nothing in the batch is sent; those leads come up again in the next batch.

After 10 clean batches, graduated autonomy (ADR-0005) asks whether batches can send on their own. They then
arrive as a heads-up with a Stop button. EMAIL_REVIEW=campaign switches back to approving campaigns only.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.core.events import Event
from app.departments.mailbox import chat_summary, sort_mailbox
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalStatus, card_buttons
from app.workflows.scheduler import Job

SAMPLES = 2


def batch_text(items: list[dict], day: str) -> str:
    first = sum(1 for i in items if i["kind"] == "email")
    follow = len(items) - first
    orgs = sorted({i["org"] for i in items})
    head = (f"Email batch for {day}: {len(items)} emails ({first} first emails, {follow} follow-ups) to "
            f"{len(orgs)} organisations. Approve to send them all tomorrow morning; Change to tell Claude what to "
            f"fix in the campaign; Reject to send none of them.")
    blocks = [head]
    for i in items:
        blocks.append(f"--- To {i['org']} <{i['to']}> ({'follow-up' if i['kind'] == 'follow_up' else 'first email'})"
                      f"\nSubject: {i['subject']}\n\n{i['body']}")
    return "\n\n".join(blocks)


def chat_card(items: list[dict], day: str) -> str:
    """The chat version: short, with two samples; every email in full is on the dashboard."""
    first = sum(1 for i in items if i["kind"] == "email")
    orgs = sorted({i["org"] for i in items})
    lines = [f"Email batch for {day}: {len(items)} emails ({first} first emails, {len(items) - first} "
             f"follow-ups) to {len(orgs)} organisations.",
             "Two samples below. Every email in full: send 'dashboard'."]
    for i in items[:SAMPLES]:
        lines.append(f"--- To {i['org']}\nSubject: {i['subject']}\n\n{i['body'][:900]}")
    rest = orgs[:25]
    lines.append("All recipients: " + ", ".join(rest) + (f" and {len(orgs) - 25} more" if len(orgs) > 25 else ""))
    return "\n\n".join(lines)


def attach_email_review(org, env: dict[str, str]) -> None:
    out = org.outreach
    out.review_batches = (env.get("EMAIL_REVIEW") or "batch").lower() != "campaign"
    batches: dict[str, list[dict]] = {}
    org.email_batches = batches
    if org.journal is not None:
        for d in org.journal.records("email_review"):
            batches.update(d.get("batches", {}))
            saved = d.get("cleared") or {}
            if isinstance(saved, dict):            # an older save kept only keys, without the approved words:
                out.cleared.update(saved)          # those emails wait for the next batch instead
    org.savers.append(lambda journal: journal.put_record(
        "email_review", "state", {"batches": batches, "cleared": dict(sorted(out.cleared.items()))}))

    def pending_batch() -> bool:
        return any(r.action.kind == "email_batch" and r.status is ApprovalStatus.PENDING
                   for r in org.desk.requests.values())

    def build(now: datetime) -> str | None:
        """Tomorrow's emails as one card. Returns the request id, or None if nothing needs review."""
        if not out.review_batches or not out.smtp.configured or pending_batch():
            return None
        from app.pa.dispatcher import IST
        tomorrow = now.astimezone(IST).date() + timedelta(days=1)
        items = out.preview_due(tomorrow)
        if not items:
            return None
        day = f"{tomorrow:%a %d %b}"
        res = org.desk.submit(OutboundAction("email_batch", "email", tier=2), batch_text(items, day),
                              "ai:outreach")
        r = res.request
        if r is None:
            return None
        batches[r.id] = items
        if r.status is ApprovalStatus.APPROVED:            # a standing approval approved it inside submit
            out.clear_batch(items)
        if r.status is ApprovalStatus.PENDING:
            for person in res.notify:
                org.message(person, chat_card(items, day), card_buttons(r))
        org.save_state()
        org.deliver()
        return r.id

    org.build_email_batch = build

    def items_of(e: Event) -> list[dict]:
        r = org.desk.requests.get(e.payload.get("request"))
        if r is None or r.action.kind != "email_batch":
            return []
        return batches.get(r.id, [])

    def on_approved(e: Event) -> None:
        out.clear_batch(items_of(e))           # the exact words on the card are what will be sent
        org.save_state()

    def on_vetoed(e: Event) -> None:
        out.unclear(i["key"] for i in items_of(e))
        org.save_state()

    def on_changes(e: Event) -> None:
        r = org.desk.requests.get(e.payload.get("request"))
        note = str(e.payload.get("note") or "").strip()
        if r is None or r.action.kind != "email_batch" or not note:
            return
        for cid in sorted({i["campaign"] for i in batches.get(r.id, [])}):
            c = out.campaigns.get(cid)
            req = org.desk.requests.get(c.request_id) if c is not None and c.request_id else None
            if req is not None and hasattr(org, "revise_campaign"):
                org.revise_campaign(req, note)

    org.events.subscribe("approval.approved", on_approved)
    org.events.subscribe("approval.vetoed", on_vetoed)
    org.events.subscribe("approval.changes_requested", on_changes)

    def handler(person: str, msg, text: str) -> str | None:
        if text.lower().strip(" ?/") not in ("email batch", "batch", "emails tomorrow"):
            return None
        rid = build(datetime.now().astimezone())
        if rid is None:
            return ("No email batch to review: either one is already waiting for you, nothing is due tomorrow, "
                    "or batches are off (EMAIL_REVIEW=campaign).")
        return "Tomorrow's email batch is ready above."

    org.dispatcher.handlers.append(handler)

    # -- the sorted mailbox (D13) ---------------------------------------------------------------
    def mailbox_view(department: str | None = None):
        from app.pa.dispatcher import IST
        return sort_mailbox(out.leads.values(), datetime.now(IST).date(), out.department_of, department)

    org.mailbox_view = mailbox_view

    def mailbox_handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip(" ?/")
        if low not in ("mailbox", "inbox", "mails") and not low.startswith("mailbox "):
            return None
        if not (org.access.can(person, "outreach.view") or org.access.can(person, "leads.view")
                or org.access.can(person, "decisions.founder")):
            return "The outreach mailbox is only for the founder and the outreach team."
        dept = low.split(" ", 1)[1].strip() if low.startswith("mailbox ") else None
        return chat_summary(mailbox_view(dept), dept)

    org.dispatcher.handlers.append(mailbox_handler)
    # Evening, after the day's replies are in; the batch sends with the morning outreach run (wiring_engine).
    org.scheduler.add(Job("email_batch", time(19, 23), lambda now: build(now)))
