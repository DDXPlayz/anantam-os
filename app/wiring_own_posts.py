"""One schedule for every post, whoever made it, and what happens around a person's own design (ADR-0034).

Arthur's posts and the designers' go over the same approval desk and out through the same publisher. This adds what
people need around that: seeing everything that is coming, moving a post to another time without sending it round
again, permission for the faces in an uploaded design, and telling its maker what was decided.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.core.events import Event
from app.core.facts import Fact, Sensitivity
from app.departments.publisher import CARD_HEADERS, caption_of
from app.identity.assurance import need_strong
from app.studio.own import consent_id
from app.studio.service import StudioError, _when
from app.wiring_consent import apply_consents
from app.workflows.approvals import NO_NOTE, ApprovalStatus

IN_FLIGHT = (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)
PLANNED = re.compile(r"^Planned for (?:\w{3} \d{2} \w{3}, \d{2}:\d{2}(?: [A-Z]{2,5}| [+-]\d{2,4})?"
                     r"|\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC|as soon as it is approved)")


class PostPlan:
    """Every method runs on the organisation's thread."""

    def __init__(self, org) -> None:
        self.org, self.desk = org, org.studio

    def _out(self, rid: str) -> bool:
        pub = self.org.publisher
        return rid in pub.published or rid in pub.going or bool(pub.may_be_up(rid))

    def coming(self, person: str) -> list[dict]:
        """Every post that is waiting or planned, and finished drafts with a time, soonest first."""
        org, out, sent = self.org, [], set()
        mine = {tuple(d["media"]): d for d in reversed(self.desk.studio.drafts()) if d["media"]}
        for r in org.desk.requests.values():
            if r.action.kind != "post" or r.action.channel == "blog" or r.status not in IN_FLIGHT or self._out(r.id):
                continue
            d = mine.get(tuple(r.media)) if r.media else None
            if d is not None:
                sent.add(d["id"])
            head, allowed = r.draft.split("\n\n", 1)[0], org.access.can(person, r.needs)
            title = d["headline"] if d else PLANNED.sub("", head).strip(" :()") if r.draft.startswith(CARD_HEADERS) \
                else caption_of(r.draft)
            out.append({"request": r.id, "draft": d["id"] if d else "", "title": title[:90] or "Post",
                        "caption": caption_of(r.draft)[:300], "channel": r.action.channel,
                        "by": d["by"] if d and d["own"] else "arthur", "media": list(r.media)[:1],
                        "at": org.planner.schedule.get(r.id, ""), "can_move": allowed,
                        "stage": "waiting" if r.status is ApprovalStatus.PENDING else "planned"})
        for d in self.desk.studio.drafts():
            if d["post_at"] and d["id"] not in sent and d["status"] == "ready" and self.desk.stage(d)["can_edit"]:
                out.append({"request": "", "draft": d["id"], "title": d["headline"], "caption": d["caption"][:300],
                            "channel": d["channel"], "by": d["by"] if d["own"] else "arthur", "media": [],
                            "at": d["post_at"], "can_move": False, "stage": "ready"})
        return sorted(out, key=lambda x: x["at"] or "9")

    def move(self, person: str, rid: str, at: str) -> str:
        """Another time for a post that is waiting or approved. An empty time means as soon as it is approved."""
        org, r = self.org, self.org.desk.requests.get(rid)
        if r is None or r.action.kind != "post" or r.status not in IN_FLIGHT:
            raise StudioError("That post isn't waiting to go out any more.")
        if not org.access.can(person, r.needs):
            raise StudioError("Only someone who can approve this post can move it.")
        if self._out(rid):
            raise StudioError("It has already gone out.")
        when = _when(at)
        approved = r.status is ApprovalStatus.APPROVED
        if approved:
            need_strong("moving an approved post")
        time = datetime.fromisoformat(when) if when else None
        d = self.desk._draft_for(rid)
        if d is not None:
            head = self.desk._header(d, time)
            self.desk.studio.patch(d["id"], post_at=when)
        else:
            old = r.draft.split("\n\n", 1)[0] if r.draft.startswith(CARD_HEADERS) and "\n\n" in r.draft else ""
            rest = PLANNED.sub("", old).strip(" :")
            head = f"Planned for {self.desk.said_time(time) if time else 'as soon as it is approved'}"
            head += f": {rest}" if rest else ""
        r.draft = f"{head}\n\n{caption_of(r.draft)}"
        if time is None and approved:
            time = datetime.now(timezone.utc)                # the next round of planned posts takes it
        if time is None:
            org.planner.schedule.pop(rid, None)
        else:
            org.planner.schedule[rid] = time.isoformat()
        org.publisher.waiting.pop(rid, None)                 # the new time holds, not an earlier try
        if rid in org.publisher.held:
            org.publisher.held.remove(rid)
        org.audit.record(person, "post.moved", rid, "moved", when or "as soon as possible")
        said = self.desk.said_time(datetime.fromisoformat(when)) if when else ""
        self._tell(d, person, f"{person.title()} moved \"{d['headline']}\" to {said or 'as soon as possible'}."
                   if d else "")
        org.save_state()
        if said:
            return f"Moved. It goes out {said}" + ("." if approved else ", once it is approved.")
        return "It goes out within ten minutes." if approved else "It goes out as soon as it is approved."

    # -- faces in an uploaded design ----------
    def faces(self, person: str, did: str, say: str) -> None:
        d = self.desk.studio.draft(did)
        if d is None or not d["own"]:
            raise StudioError("That design is gone.")
        subject = f"activity:{consent_id(d)}"
        if say == "hide":
            f = self.org.facts.current(subject, "consent")
            if f is not None:
                self.desk.studio.patch(did, not_faces="")
                self.org.facts.retract(f.id, person)
                self.desk._consent_changed(person)          # pulls it back from the desk, and makes it again
                return
        if not self.desk.stage(d)["can_edit"]:
            raise StudioError("Take it back from approval first.")
        if say == "allowed":
            f = self.org.facts.add(Fact(subject=subject, kind="consent", source=f"studio:{person}", writer=person,
                                        value={"scopes": ["social"], "basis": "signed guardian forms (or the adult's "
                                                                            "own permission) held by the team"}, sensitivity=Sensitivity.PARTICIPANT))
            self.org.facts.verify(f.id, by=person, human=True)
            apply_consents(self.org)
            self.org.events.publish(Event(type="consent.recorded", source="studio", subjects=(subject,),
                                          payload={"scopes": ["social"]}))
        elif say in ("not_faces", "hide"):
            self.desk.studio.patch(did, not_faces=person if say == "not_faces" else "")
            self.org.audit.record(person, "design.faces", did, say, "said there is no real face in it"
                                  if say == "not_faces" else "")
        else:
            raise StudioError("Say whether there is permission, or no real face in it.")
        if d["request"]:                                     # sent back or rejected: the next one is a new request
            self.desk.take_back(person, did)
        self.desk.studio.redraw(did)
        self.org.save_state()

    # -- telling the maker ----------
    def _tell(self, d: dict | None, by: str, text: str) -> None:
        if d is not None and d["own"] and d["by"] != by and text:
            self.org.message(d["by"], text)

    def decided(self, e: Event) -> None:
        d = self.desk._draft_for(e.payload.get("request"))
        if d is None or not d["own"]:
            return
        by, note, verb = e.payload.get("by") or "", str(e.payload.get("note") or ""), e.type.partition(".")[2]
        who, name = by.title() or "Someone", f"\"{d['headline']}\""
        if verb == "approved":
            at = self.org.planner.schedule.get(e.payload.get("request"))
            later = at and datetime.fromisoformat(at) > datetime.now(timezone.utc)
            text = f"{who} approved {name}. " + (
                f"It goes out {self.desk.said_time(datetime.fromisoformat(at))}." if later else "It goes out now.")
        elif verb == "changes_requested":
            text = f"{who} asked for changes to {name}" + (f": {note}" if note and note != NO_NOTE else ".") + \
                "\nOpen it in the Social Studio, add the new version, and send it again."
        else:
            text = f"{who} didn't approve {name}. It is still in the Social Studio."
        self._tell(d, by, text)

    def finished_video(self, r) -> bool:
        d = self.desk._draft_for(r.id)
        return bool(d and d["own"] and d["video"])


def attach_own_posts(org) -> None:
    org.post_plan = None
    if org.studio is None:
        return
    org.post_plan = plan = PostPlan(org)
    org.publisher.finished_video = plan.finished_video
    for what in ("approved", "changes_requested", "rejected"):
        org.events.subscribe(f"approval.{what}", plan.decided)
