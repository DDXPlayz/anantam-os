"""Acting on "Change": a new draft follows the person's note, keeps every fact check, and comes back as a card.

Posts: an exact change ("no hashtags", "change X to Y") is made at once by rules (app/plain/edits.py). Anything else is
rewritten by Claude (the lane) when Claude writes posts, otherwise by a free model. With no model free, the rules do
what they can ("shorter", "more formal", "rewrite it"), say what they couldn't, and the draft always comes back.
Campaign emails: Claude rewrites the campaign with the note; with no Claude set up, app/wiring_plain.py does.
"""
from __future__ import annotations

import re
from datetime import time, timedelta

from app.core.facts import Sensitivity
from app.departments.publisher import CARD_HEADERS, caption_of
from app.departments.social import LIMITS, grounded, numbers_in
from app.plain import edits, posts
from app.router.policy import CallResult, Priority
from app.workflows.approvals import NO_NOTE
from app.workflows.scheduler import Job

REVISE_PROMPT = """Rewrite this social media post following the reviewer's note. Keep every fact as it is; do
not add numbers, names, places or outcomes that aren't in the original. Never name or describe a child.
Reply with the new post only."""


def attach_revisions(org) -> None:
    waiting: list[dict] = []                    # revisions with no model free yet

    def header_of(draft: str) -> str:
        return draft.split("\n\n", 1)[0] + "\n\n" if draft.startswith(CARD_HEADERS) and "\n\n" in draft else ""

    def in_studio(r) -> dict | None:
        studio = getattr(org, "studio", None)
        return next((d for d in studio.studio.drafts() if d["media"] == r.media), None) if studio and r.media else None

    def resubmit(r, text: str, by: str) -> None:
        out = org.desk.submit(r.action, header_of(r.draft) + text, by, media=list(r.media))
        if out.request is not None:
            out.request.replaces = r.id
            planned = org.planner.schedule.pop(r.id, None)          # a planned post keeps its time through a rewrite
            if planned:
                org.planner.schedule[out.request.id] = planned
            if in_studio(r):                                        # its page shows the words being approved
                org.studio.studio.patch(in_studio(r)["id"], caption=text)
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

    def bring_back(r, why: str) -> None:
        """The draft as it was, on a card that can be approved: a note that can't be followed never loses the post."""
        org.tell_founders(why + " The draft is back as it was, so you can approve it or tap Change again.")
        resubmit(r, caption_of(r.draft), r.drafted_by)

    def fresh(r) -> str | None:
        """Another version by rules, about the same session or the same request."""
        for fid in r.action.fact_claims:
            try:
                f = org.facts.get(fid)
            except KeyError:
                continue
            if f.kind == "participant_count" and org.facts.is_current(fid):
                note = org.facts.current(f.subject, "founder_note")
                return org.social.template(f, r.action.channel, str(note.value) if note else "", f.subject)
        ids, at = {r.id}, r
        while at is not None and at.replaces and at.replaces not in ids:
            ids.add(at.replaces)
            at = org.desk.requests.get(at.replaces)
        asked = next((p for p in org.post_requests.values() if p.get("request") in ids), None)
        return org.social.topic_template(asked["topic"], r.action.channel) if asked else None

    def change_by_rules(r, note: str, *, ai_may_return: bool, again: bool = False) -> None:
        original, start = caption_of(r.draft), None
        e = edits.edit(original, note, more=posts.more_lines(original))
        if e.again:
            start = fresh(r)
            if start is None:
                e.left.append("a fresh version")
            else:
                e = edits.edit(start, note, more=posts.more_lines(start))
        new, limit = e.text, LIMITS.get(r.action.channel, 3000)
        if len(new) > limit:
            e.left.append(f"it would be over the {limit} characters {r.action.channel} allows")
        if new == original or len(new) > limit:
            if ai_may_return:
                waiting.append({"request": r.id, "note": note})
                if not again:                                            # say it once, not at every retry
                    org.tell_founders("No AI is free to rewrite that post right now; I'll try again within the hour. "
                                      f"Without AI I can do things like {edits.CAN_DO}.")
            elif note == NO_NOTE and in_studio(r):
                pass                                                     # they will change it there themselves
            else:
                bring_back(r, f"I couldn't do that without AI: {'; '.join(e.left) or note[:120]}. What I can do: "
                              f"{edits.CAN_DO}.")
        elif not accept(r, new, "ai:social (changed by rules)"):
            bring_back(r, "That would put a number in the post that isn't confirmed, so I didn't use it. If the count "
                          "itself is wrong, say 'actually it was 45 students'.")
        elif e.left:
            org.tell_founders(f"Done, except this part, which needs AI: {'; '.join(e.left)}.")
        org.save_state()
        org.deliver()

    def revise_post(r, note: str, *, again: bool = False) -> None:
        original = caption_of(r.draft)
        quick = edits.edit(original, note)
        if (in_studio(r) or {}).get("own") and not (quick.exact and quick.did and not quick.left):
            return                            # a person designed it, so the note goes to them (wiring_own_posts)
        if quick.exact and quick.did and not quick.left:
            change_by_rules(r, note, ai_may_return=False)
            return
        worker = org.lane_worker
        if org.social.lane is not None:
            rules_can = not quick.left and (quick.did or quick.again)
            if not (worker.nobody("social.revise") or (rules_can and not worker.enabled)):
                org.lane.submit("social.revise", REVISE_PROMPT,
                                f"REQUEST_ID: {r.id}\nReviewer's note: {note}\n\nOriginal post:\n{original}",
                                Sensitivity.INTERNAL)
                org.save_state()
                return
        if org.router is not None:
            res = org.router.call("draft", Sensitivity.INTERNAL, {"messages": [
                {"role": "system", "content": REVISE_PROMPT + (org.social.guidance() if org.social.guidance else "")},
                {"role": "user", "content": f"Reviewer's note: {note}\n\nOriginal post:\n{original}"}],
                "max_tokens": 500}, priority=Priority.INTERACTIVE)
            if isinstance(res, CallResult) and isinstance(res.output, str) and res.output.strip():
                if not accept(r, res.output, "ai:social (revised)"):
                    bring_back(r, "The rewrite added a number that isn't confirmed, so I didn't use it.")
                    org.deliver()
                return
        change_by_rules(r, note, ai_may_return=org.router is not None, again=again)

    def on_revised(job) -> None:
        m = re.search(r"REQUEST_ID: (\w+)", job.context)
        r = org.desk.requests.get(m.group(1)) if m else None
        if r is None:
            return
        if not accept(r, job.result or "", "ai:social (revised by Claude)"):
            bring_back(r, "The rewrite added a number that isn't confirmed, so I didn't use it.")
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
                        f"Previous version:\n{c.card()}\n\n{pitch_context(org, 'outreach')}", Sensitivity.INTERNAL)
        org.write_plain()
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
                revise_post(r, w["note"], again=True)

    org.scheduler.add(Job("revision_retry", time(0, 0), retry, every=timedelta(minutes=45)))
