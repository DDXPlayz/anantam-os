"""Emails that only Claude may write, when no Claude is set up at all: drafted by rules instead of waiting forever.

Claude still writes every pitch when Claude is there, even if it is resting or the computer was off for a while
(CLAUDE.md). Only when the lane worker runs with no Claude to call does a plain draft (app/plain/pitch.py) go to the
approval desk, marked as written without AI. A change asked for on it is made by rules too, as far as they go.
"""
from __future__ import annotations

import re
from datetime import time, timedelta

from app.core.facts import Status
from app.departments import plans
from app.plain import edits, pitch
from app.workflows.scheduler import Job

SUBJECT_TO = re.compile(r"\b(?:change |make |set )?(?:the )?subject(?: line)?\s*(?:to|should be|:|as)\s*"
                        r"[\"“']?(?P<s>[^\"”\n;]{3,90})[\"”']?", re.I)


def attach_plain(org) -> None:
    def results() -> tuple[int, int]:
        counts = [int(f.value) for f in org.facts.all() if f.kind == "participant_count"
                  and f.status is Status.VERIFIED and org.facts.is_current(f.id)]
        return len(counts), sum(counts)

    def changed(subject: str, body: str, note: str, what: str) -> tuple[str, str, bool]:
        """(subject, body, was it a swap of words) after a person's note; they are told what could not be done."""
        m = SUBJECT_TO.search(note)
        if m:
            subject, note = m.group("s").strip(" ."), note.replace(m.group(0), " ")
        e = edits.edit(body, note, email=True)
        ok = not re.search(r"[{}]", re.sub(r"\{(?:first_name|org|why_line)\}", "", e.text))
        left = e.left + (["a fresh version"] if e.again else []) + ([] if ok else ["the { } marks"])
        if left:
            org.tell_founders(f"Without AI I couldn't do this part for {what}: {'; '.join(left)}. The rest is on the "
                              f"new card. I can do things like {edits.CAN_DO}.")
        return subject, e.text if ok else body, any(d.startswith("changed ") for d in e.did)

    def campaign(job) -> str | None:
        m = re.search(r"CAMPAIGN_ID: (\w+)", job.context)
        c = org.outreach.campaigns.get(m.group(1)) if m else None
        if c is None:
            return None
        s = org.settings
        asked = re.search(r"asked for changes to the previous version: (.*?)\nPrevious version:", job.context, re.S)
        if asked and c.body:
            note = asked.group(1)
            subject, body, swap = changed(c.subject, c.body, note, f"the email \"{c.name[:50]}\"")
            later = [edits.edit(t, note, email=True).text if swap else t for t in (c.follow_up_1, c.follow_up_2)]
            return f"SUBJECT: {subject}\nBODY:\n{body}\nFOLLOWUP1:\n{later[0]}\nFOLLOWUP2:\n{later[1]}"
        sessions, students = results()
        return pitch.campaign(c.audience, c.goal, org=s.org_name, about=s.about, signoff=s.signoff,
                              sessions=sessions, students=students, partnership=c.department == "partnerships")

    def letter(job) -> str | None:
        m = re.search(r"^TO: (?P<to>.*)\nPURPOSE: (?P<why>.*)$", job.context, re.M)
        if m is None:
            return None
        s = org.settings
        asked = re.search(r"\nThe founder asked for changes: (.*?)\nThe version before:\n(.*)", job.context, re.S)
        w = next((w for w in org.work.items.values() if w.refs.get("lane") == job.id), None)
        text = pitch.letter(m.group("to"), m.group("why"), org=s.org_name, about=s.about, signoff=s.signoff)
        if not asked or w is None or not w.result.get("body"):
            return text
        subject, body, _ = changed(w.result.get("subject") or (plans.parse_letter(text) or {}).get("subject", ""),
                                   w.result["body"], asked.group(1), f"the email to {m.group('to')}")
        return f"SUBJECT: {subject}\nBODY:\n{body}"

    writers = {"outreach.campaign": campaign, "outreach.letter": letter}

    def write_plain() -> int:
        """Draft every waiting email that no Claude will ever come for. Returns how many."""
        n = 0
        for job in org.lane.queued():
            if job.kind in writers and org.lane_worker.nobody(job.kind):
                text = writers[job.kind](job)
                if text:
                    org.lane.complete(job.id, text, written_by=pitch.BY)
                    n += 1
        if n:
            org.save_state()
        return n

    org.write_plain = write_plain

    def tick(now) -> None:
        if write_plain():
            org.deliver()

    org.scheduler.add(Job("plain_emails", time(0, 0), tick, every=timedelta(minutes=2)))
