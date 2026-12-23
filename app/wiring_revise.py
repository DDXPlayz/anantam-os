"""Acting on "Change": a new draft follows the person's note, keeps every fact check, and comes back as a card.

Posts: rewritten by Claude (the lane) when Claude writes posts, otherwise by a free model. If no model is free,
the request waits and is retried. Campaign emails: Claude rewrites the campaign with the note.
"""
from __future__ import annotations

import re
from datetime import time, timedelta

from app.core.facts import Sensitivity
from app.departments.publisher import CARD_HEADERS, caption_of
from app.departments.social import grounded, numbers_in
from app.router.policy import CallResult, Priority
from app.workflows.scheduler import Job

REVISE_PROMPT = """Rewrite this social media post following the reviewer's note. Keep every fact as it is; do
not add numbers, names, places or outcomes that aren't in the original. Never name or describe a child.
Reply with the new post only."""


def attach_revisions(org) -> None:
    waiting: list[dict] = []                    # revisions with no model free yet

    def header_of(draft: str) -> str:
        return draft.split("\n\n", 1)[0] + "\n\n" if draft.startswith(CARD_HEADERS) and "\n\n" in draft else ""

    def resubmit(r, text: str, by: str) -> None:
        out = org.desk.submit(r.action, header_of(r.draft) + text, by, media=list(r.media))
        if out.request is not None:
            out.request.replaces = r.id
            planned = org.planner.schedule.pop(r.id, None)          # a planned post keeps its time through a rewrite
            if planned:
                org.planner.schedule[out.request.id] = planned
            org.notify_card(out.request, out.notify)
        org.deliver()

    def allowed_numbers(r) -> set[int]:
        """Numbers already in the approved-for-review draft, plus the confirmed facts the post claims."""
        allowed = numbers_in(caption_of(r.draft))
        for fid in r.action.fact_claims:
            try:
                f = org.facts.get(fid)
            except KeyError:
                continue
            if org.facts.is_current(fid) and f.status.value == "verified" and str(f.value).isdigit():
                allowed.add(int(f.value))
        return allowed

    def accept(r, text: str, by: str) -> bool:
        text = text.strip().strip('"')
        allowed = allowed_numbers(r)
        if not text or not grounded(text, allowed):
            return False
        resubmit(r, text, by)
        return True

    def revise_post(r, note: str) -> None:
        original = caption_of(r.draft)
        if org.social.lane is not None:
            org.lane.submit("social.revise", REVISE_PROMPT,
                            f"REQUEST_ID: {r.id}\nReviewer's note: {note}\n\nOriginal post:\n{original}",
                            Sensitivity.INTERNAL)
            org.save_state()
            return
        if org.router is not None:
            res = org.router.call("draft", Sensitivity.INTERNAL, {"messages": [
                {"role": "system", "content": REVISE_PROMPT},
                {"role": "user", "content": f"Reviewer's note: {note}\n\nOriginal post:\n{original}"}],
                "max_tokens": 500}, priority=Priority.INTERACTIVE)
            if isinstance(res, CallResult) and isinstance(res.output, str) and res.output.strip():
                if not accept(r, res.output, "ai:social (revised)"):
                    org.tell_founders("The rewrite added a number that isn't confirmed, so I didn't use it. "
                                      "Tap Change again with a different note, or approve the original.")
                    org.deliver()
                return
        waiting.append({"request": r.id, "note": note})
        org.tell_founders("No AI is free to rewrite that post right now; I'll try again within the hour.")
        org.deliver()

    def on_revised(job) -> None:
        m = re.search(r"REQUEST_ID: (\w+)", job.context)
        r = org.desk.requests.get(m.group(1)) if m else None
        if r is None:
            return
        if not accept(r, job.result or "", "ai:social (revised by Claude)"):
            org.tell_founders("The rewrite added a number that isn't confirmed, so I didn't use it. The original "
                              "draft is unchanged; tap Change again with a note if needed.")
            org.deliver()

    org.lane.on_result("social.revise", on_revised)

    def revise_campaign(r, note: str) -> None:
        c = next((c for c in org.outreach.campaigns.values() if c.request_id == r.id), None)
        if c is None:
            return
        from app.departments.outreach import CampaignStatus
        from app.wiring_growth import pitch_context
        c.status = CampaignStatus.WRITING
        org.lane.submit("outreach.campaign", org.outreach.instructions_for(c),
                        f"CAMPAIGN_ID: {c.id}\nThe founder asked for changes to the previous version: {note}\n"
                        f"Previous version:\n{c.card()}\n\n{pitch_context(org)}", Sensitivity.INTERNAL)
        org.save_state()

    org.revise_campaign = revise_campaign

    def on_changes(e) -> None:
        r = org.desk.requests.get(e.payload.get("request"))
        note = str(e.payload.get("note") or "").strip()
        if r is None or not note:
            return
        if r.action.kind == "post":
            revise_post(r, note)
        elif r.action.kind == "email":
            revise_campaign(r, note)

    org.events.subscribe("approval.changes_requested", on_changes)

    def retry(now) -> None:
        pending, waiting[:] = list(waiting), []
        for w in pending:
            r = org.desk.requests.get(w["request"])
            if r is not None:
                revise_post(r, w["note"])

    org.scheduler.add(Job("revision_retry", time(0, 0), retry, every=timedelta(minutes=45)))
