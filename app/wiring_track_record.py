"""Wires the track record (app/departments/track_record.py): loads the private file, and the founder's say over it.

Chat (founder):
  track record                      -> every loaded fact, numbered
  confirm track record              -> departments may use them from now on
  drop from track record: 3b        -> that item is never used (3 = the whole line)
"""
from __future__ import annotations

import re

from app.departments.track_record import TrackRecord, TrackRecordError

PAGE = 3500              # chat messages are cut at 4,096 characters; a list to confirm must arrive whole
DROP = re.compile(r"^drop (?:from )?(?:the )?track record:?\s*(\S+)$", re.I)


def pages(lines: list[str]) -> list[str]:
    out = [""]
    for line in lines:
        if out[-1] and len(out[-1]) + len(line) + 1 > PAGE:
            out.append("")
        out[-1] += ("\n" if out[-1] else "") + line
    return out


def attach_track_record(org, env: dict[str, str]) -> None:
    record = org.track_record = TrackRecord(org.facts)
    org.track_record_shown = set()                # fact ids each founder has been shown since the server started
    path = (env.get("TRACK_RECORD_PATH") or "").strip()
    if path:
        try:
            got = record.load(path)
        except TrackRecordError as exc:
            org.tell_founders(f"I couldn't load the track record: {exc}. What was loaded before is unchanged.")
        else:
            if got.added:
                org.tell_founders(f"I've read {got.added} fact(s) about our past work and held back {len(got.held)} "
                                  "that are disputed, confidential or unchecked. Nothing is used until you confirm. "
                                  "Say 'track record' to see the list.")

    def show(person: str) -> str:
        rows = record.rows()
        if not rows:
            return "No track record is loaded. Set TRACK_RECORD_PATH in .env to the private file."
        waiting = record.waiting()
        out = pages(record.lines(rows, lettered=True))
        for page in out:
            org.message(person, page)
        org.track_record_shown.update((person, f.id) for f in rows)
        tail = (f"{len(record.confirmed())} confirmed, {len(waiting)} waiting for you, {len(record.held)} held back. "
                "* means for the team's own answers only, never public text.")
        if waiting:
            tail += (" Say 'drop from track record: 3b' to remove an item (3 for a whole line), then 'confirm track "
                     "record' and stories, pitches and applications can use the rest.")
        return tail

    def handler(person: str, msg, text: str) -> str | None:
        t = text.lower().strip(" ?/.!")
        dropping = DROP.match(text.strip())
        if t not in ("track record", "our track record", "confirm track record", "confirm the track record") \
                and dropping is None:
            return None
        if not org.access.can(person, "decisions.founder"):
            return "Only the founder can see and confirm the track record."
        if dropping:
            gone = record.drop(dropping.group(1), person)
            if not gone:
                return "I couldn't find that one. Say 'track record' for the numbers."
            return "Dropped: " + "; ".join(gone) + ". Texts you already approved aren't changed."
        if t.startswith("confirm"):
            waiting = record.waiting()
            if not waiting:
                return "Nothing in the track record is waiting for you."
            if any((person, f.id) not in org.track_record_shown for f in waiting):
                return "Here is the full list first. " + show(person)
            n = record.confirm(person)
            return (f"Confirmed {n} fact(s). Stories, pitches and applications can now use the ones marked for public "
                    "text; the others only inform my answers to the team.")
        return show(person)

    org.dispatcher.handlers.append(handler)
